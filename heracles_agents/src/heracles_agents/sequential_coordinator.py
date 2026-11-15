import ast
import json
import logging
import threading
import time
from typing import Any, Dict, List, Optional, Union

import rclpy
from rclpy.node import Node
from rclpy.qos import QoSProfile, QoSReliabilityPolicy
from omniplanner_msgs.msg import PddlGoalMsg, PddlGoalMsgList
from ros_system_monitor_msgs.msg import NodeInfoMsg

from dsg_pddl.pddl_utils import ast_to_string, lisp_string_to_ast
from heracles.query_interface import Neo4jWrapper
from heracles_agents import robot_profile
from heracles_agents.tools.robot_location_tool import (
    _get_live_tf_pose,
    get_robot_semantic_location,
)

logger = logging.getLogger(__name__)

# Khoảng cách tối đa (m) giữa robot và tâm vật thể để coi là đã tiếp cận vật thể.
OBJECT_REACH_TOLERANCE_M = 1.5


def decompose_goal_sequence(pddl_goal_input: Union[str, List[str]]) -> List[str]:
    """
    Phân rã một câu PDDL Goal phức hợp (chứa and) hoặc danh sách goal thành chuỗi các chặng đơn lẻ.
    Ví dụ: "(and (visited-region r3) (in-region r5))" -> ["(visited-region r3)", "(in-region r5)"]
    """
    if isinstance(pddl_goal_input, list):
        return [str(g).strip() for g in pddl_goal_input if str(g).strip()]

    goal_str = str(pddl_goal_input).strip()
    if not goal_str:
        return []

    try:
        parsed_ast = lisp_string_to_ast(goal_str)
        if isinstance(parsed_ast, tuple) and len(parsed_ast) > 1 and parsed_ast[0] == "and":
            sub_goals = [ast_to_string(child) for child in parsed_ast[1:]]
            return sub_goals
    except Exception as ex:
        logger.warning(f"Error parsing AST from goal string '{goal_str}': {ex}")

    return [goal_str]


class SequentialPddlCoordinator:
    """
    Bộ điều phối thực thi PDDL tuần tự theo vòng lặp (Agent Sequential Loop).
    Đảm bảo tuyệt đối thứ tự thực hiện bằng cách:
    1. Chia nhỏ mục tiêu thành từng sub-goal đơn lẻ.
    2. Đọc vị trí thực tế của robot qua TF trước mỗi chặng.
    3. Gửi sub-goal xuống OmniPlanner -> Fast Downward giải chặng đó mà không bị tối ưu đảo lộn thứ tự.
    4. Giám sát trạng thái Executor (Processing -> Idle) hoặc ổn định TF cho tới khi hoàn tất chặng.
    5. Cập nhật vị trí mới và lặp lại cho chặng kế tiếp.
    """

    def __init__(
        self,
        robot_name: str = robot_profile.ROBOT_NAME,
        planner_topic: str = robot_profile.PLANNER_TOPIC,
        dsgdb_conf: Any = None,
    ):
        self.robot_name = robot_profile.resolve_robot_name(robot_name)
        self.planner_topic = planner_topic
        if dsgdb_conf is None:
            try:
                import os
                from heracles_agents.dsg_interfaces import HeraclesDsgInterface
                dsgdb_conf = HeraclesDsgInterface(
                    uri=os.getenv("HERACLES_NEO4J_URI", "neo4j://127.0.0.1:7687"),
                    dsg_interface_type="heracles",
                    HERACLES_NEO4J_USERNAME=os.getenv("HERACLES_NEO4J_USERNAME", "neo4j"),
                    HERACLES_NEO4J_PASSWORD=os.getenv("HERACLES_NEO4J_PASSWORD", "neo4j_pw"),
                )
            except Exception as ex:
                logger.debug(f"Could not initialize default dsgdb_conf: {ex}")
        self.dsgdb_conf = dsgdb_conf

        self._ensure_ros_node()

    def _ensure_ros_node(self):
        if not rclpy.ok():
            rclpy.init()

        self.node = rclpy.create_node(f"sequential_coordinator_{int(time.time()*1000)%100000}")
        
        # Publisher cho PDDL Goal List
        self.goal_pub = self.node.create_publisher(PddlGoalMsgList, self.planner_topic, 10)
        
        # Giám sát trạng thái bộ thực thi: spot_executor_node (Spot/FakeSpot) hoặc
        # omniplanner_nav2_bridge (RISBot2); cả hai phát notes "Processing"/"Idle".
        self.latest_executor_status = "Unknown"
        self.executor_received_time = 0.0
        self.status_lock = threading.Lock()

        status_topic = robot_profile.EXECUTOR_STATUS_TOPIC
        self.status_sub = self.node.create_subscription(
            NodeInfoMsg,
            status_topic,
            self._status_callback,
            QoSProfile(depth=10, reliability=QoSReliabilityPolicy.RELIABLE),
        )

        # Chạy thread spin ngầm cho node
        self.spin_thread = threading.Thread(target=rclpy.spin, args=(self.node,), daemon=True)
        self.spin_thread.start()

    def _status_callback(self, msg: NodeInfoMsg):
        with self.status_lock:
            self.latest_executor_status = str(msg.notes).strip()
            self.executor_received_time = time.time()

    def get_current_location(self) -> Dict[str, Any]:
        """Đọc vị trí và phòng ngữ nghĩa thực tế của robot"""
        try:
            if self.dsgdb_conf is not None:
                loc_json = get_robot_semantic_location(self.robot_name, self.dsgdb_conf)
                return json.loads(loc_json)
        except Exception as ex:
            logger.warning(f"Error querying semantic location: {ex}")

        # Fallback đọc trực tiếp TF
        tf_pose = _get_live_tf_pose(self.robot_name, timeout_sec=0.5, max_retries=3)
        if tf_pose:
            return {
                "robot": self.robot_name,
                "coordinates": {"x": round(tf_pose[0], 2), "y": round(tf_pose[1], 2), "z": round(tf_pose[2], 2)},
                "current_room_id": "unknown",
                "pose_source": "live_tf",
            }

        return {
            "robot": self.robot_name,
            "coordinates": None,
            "current_room_id": "r1" if robot_profile.LOCATION_FALLBACK == "r1" else "unknown",
            "pose_source": "fallback",
        }

    def _object_center(self, object_id: str) -> Optional[tuple]:
        if self.dsgdb_conf is None:
            return None
        query = f"""
        MATCH (o:Object) WHERE toLower(o.nodeSymbol) = '{object_id.lower()}'
        RETURN o.center.x AS x, o.center.y AS y
        """
        try:
            with Neo4jWrapper(
                self.dsgdb_conf.uri,
                (
                    self.dsgdb_conf.username.get_secret_value(),
                    self.dsgdb_conf.password.get_secret_value(),
                ),
                atomic_queries=True,
                print_profiles=False,
            ) as db:
                res = db.query(query)
        except Exception as ex:
            logger.warning(f"Could not look up object {object_id}: {ex}")
            return None
        if not res:
            return None
        return float(res[0]["x"]), float(res[0]["y"])

    def verify_step(self, sub_goal: str, end_loc: Dict[str, Any]) -> Dict[str, Any]:
        """
        Kiểm tra vị trí cuối chặng có thỏa mục tiêu hay không.
        - (visited-region rX) / (in-region rX): phòng hiện tại phải là rX.
        - (visited-object oN): robot phải cách tâm oN không quá OBJECT_REACH_TOLERANCE_M.
        Các vị từ khác trả về reached=None (không kiểm tra được).
        """
        try:
            atom = lisp_string_to_ast(sub_goal)
        except Exception:
            atom = None
        if not (isinstance(atom, tuple) and len(atom) == 2):
            return {"reached": None, "reason": "unsupported goal form"}

        predicate, target = atom[0], str(atom[1]).lower()
        if end_loc.get("pose_source") != "live_tf":
            return {"reached": None, "reason": f"pose source is {end_loc.get('pose_source')}"}

        if predicate in ("visited-region", "in-region"):
            end_room = str(end_loc.get("current_room_id", "")).lower()
            if end_room == target:
                return {"reached": True, "expected_room": target, "end_room": end_room}
            if end_loc.get("room_count") == 1 and end_room not in ("", "unknown", "single_room"):
                # Bản đồ chỉ có đúng 1 Room nhưng end_loc có thể chưa nối CONTAINS tới place đích
                return {"reached": end_room == target, "expected_room": target, "end_room": end_room}
            return {"reached": False, "expected_room": target, "end_room": end_room}

        if predicate in ("visited-object", "at-object"):
            center = self._object_center(target)
            coords = end_loc.get("coordinates") or {}
            if center is None or "x" not in coords:
                return {"reached": None, "reason": f"unknown position for {target}"}
            dist = ((coords["x"] - center[0]) ** 2 + (coords["y"] - center[1]) ** 2) ** 0.5
            return {
                "reached": dist <= OBJECT_REACH_TOLERANCE_M,
                "distance_to_object_m": round(dist, 2),
                "tolerance_m": OBJECT_REACH_TOLERANCE_M,
            }

        return {"reached": None, "reason": f"predicate {predicate} not checked"}

    def dispatch_single_goal(self, pddl_goal: str):
        """Phát một PDDL goal đơn chặng xuống OmniPlanner qua ROS 2"""
        msg = PddlGoalMsgList()
        single = PddlGoalMsg()
        single.robot_id = self.robot_name
        single.pddl_goal = pddl_goal
        msg.single_robot_goals = [single]

        logger.info(f"Dispatching single goal to {self.planner_topic}: {pddl_goal}")
        self.goal_pub.publish(msg)

    def wait_for_completion(self, timeout_sec: float = 65.0) -> bool:
        """
        Đợi robot hoàn thành chặng:
        1. Tín hiệu chính: executor chuyển Processing -> Idle.
        2. Nếu không nhận được node_status của executor: robot đã rời điểm xuất phát
           hơn MIN_MOTION_M rồi đứng yên khoảng 2 s.
        3. Nếu sau NO_PLAN_GRACE_S không thấy executor xử lý và robot không chạy
           (ví dụ kế hoạch rỗng vì đã ở đích), trả về True để verify_step quyết định.
        Không dùng "TF đứng yên" khi executor đang Processing, vì robot có thể dừng
        tạm giữa các waypoint hoặc chưa bắt đầu chạy.
        """
        MIN_MOTION_M = 0.3
        NO_PLAN_GRACE_S = 15.0

        start_time = time.time()
        executor_processing = False
        initial_pose = _get_live_tf_pose(self.robot_name, timeout_sec=0.2, max_retries=1)
        last_pose = initial_pose
        moved = False
        still_count = 0

        time.sleep(0.5)  # Chờ message được OmniPlanner nhận và bắt đầu giải

        while time.time() - start_time < timeout_sec:
            with self.status_lock:
                status = self.latest_executor_status
                has_fresh_status = (time.time() - self.executor_received_time) < 3.0

            if has_fresh_status:
                if "Processing" in status:
                    executor_processing = True
                elif executor_processing and "Idle" in status:
                    logger.info("Executor transitioned back to Idle. Step completed.")
                    return True

            current_pose = _get_live_tf_pose(self.robot_name, timeout_sec=0.2, max_retries=1)
            if current_pose is not None and last_pose is not None:
                step = ((current_pose[0] - last_pose[0]) ** 2 + (current_pose[1] - last_pose[1]) ** 2) ** 0.5
                still_count = still_count + 1 if step < 0.05 else 0
                last_pose = current_pose
            if current_pose is not None and initial_pose is not None:
                travelled = ((current_pose[0] - initial_pose[0]) ** 2 + (current_pose[1] - initial_pose[1]) ** 2) ** 0.5
                moved = moved or travelled > MIN_MOTION_M

            if not has_fresh_status and moved and still_count >= 4:
                logger.info("No executor status; robot moved and settled (TF stabilized).")
                return True

            if not executor_processing and not moved and time.time() - start_time > NO_PLAN_GRACE_S:
                logger.info("Executor never started and robot did not move; treating as empty plan.")
                return True

            time.sleep(0.5)

        logger.warning(f"Step wait timed out after {timeout_sec}s.")
        return False

    def execute_sequence(
        self,
        pddl_goal_input: Union[str, List[str]],
        timeout_per_step: float = 65.0,
    ) -> Dict[str, Any]:
        """
        Thực thi tuần tự toàn bộ chuỗi sub-goals qua vòng lặp Agent Loop.
        """
        sub_goals = decompose_goal_sequence(pddl_goal_input)
        total_steps = len(sub_goals)

        logger.info(f"=== Starting Sequential Execution ({total_steps} steps) ===")
        for idx, g in enumerate(sub_goals):
            logger.info(f"  Step {idx + 1}: {g}")

        history = []
        overall_start = time.time()

        for idx, sub_goal in enumerate(sub_goals):
            step_num = idx + 1
            step_start = time.time()

            # 1. Đo vị trí bắt đầu của chặng
            start_loc = self.get_current_location()
            start_room = start_loc.get("current_room_id", "unknown")
            start_coords = start_loc.get("coordinates", {})
            logger.info(f"--> [Step {step_num}/{total_steps}] Starting at room '{start_room}' coords {start_coords}")

            # 2. Bắn PDDL goal đơn chặng
            self.dispatch_single_goal(sub_goal)

            # 3. Đợi hoàn thành chặng
            completed = self.wait_for_completion(timeout_sec=timeout_per_step)

            # 4. Đo vị trí kết thúc của chặng
            end_loc = self.get_current_location()
            end_room = end_loc.get("current_room_id", "unknown")
            end_coords = end_loc.get("coordinates", {})
            duration = round(time.time() - step_start, 2)

            logger.info(f"<-- [Step {step_num}/{total_steps}] Finished in {duration}s. Robot now at room '{end_room}' coords {end_coords}")

            # 5. Kiểm tra vị trí cuối chặng so với mục tiêu
            verification = self.verify_step(sub_goal, end_loc)
            if not completed:
                status = "timed_out"
            elif verification.get("reached") is False:
                status = "wrong_location"
            else:
                status = "completed"

            step_record = {
                "step": step_num,
                "goal": sub_goal,
                "start_room": start_room,
                "start_coordinates": start_coords,
                "end_room": end_room,
                "end_coordinates": end_coords,
                "pose_source": end_loc.get("pose_source"),
                "duration_seconds": duration,
                "status": status,
                "verification": verification,
            }
            history.append(step_record)

            # 6. Không gửi chặng kế tiếp khi chặng hiện tại chưa đạt
            if status != "completed":
                logger.warning(f"Step {step_num} ended with status '{status}'. Aborting remaining steps.")
                for skipped_idx, skipped_goal in enumerate(sub_goals[idx + 1:], start=step_num + 1):
                    history.append({"step": skipped_idx, "goal": skipped_goal, "status": "skipped"})
                break

        total_duration = round(time.time() - overall_start, 2)
        summary = {
            "success": all(s["status"] == "completed" for s in history),
            "total_steps": total_steps,
            "total_duration_seconds": total_duration,
            "steps": history,
            "final_location": self.get_current_location(),
        }

        return summary
