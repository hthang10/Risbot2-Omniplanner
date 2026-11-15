import json
import logging
import math
import time
from typing import Optional, Tuple

from heracles.query_interface import Neo4jWrapper
from heracles_agents import robot_profile
from heracles_agents.dsg_interfaces import HeraclesDsgInterface
from heracles_agents.tool_interface import FunctionParameter, ToolDescription
from heracles_agents.tool_registry import ToolRegistry, register_tool

logger = logging.getLogger(__name__)


_TF_BUFFER = None
_TF_LISTENER = None
_TF_NODE = None


def _get_persistent_tf_buffer():
    global _TF_BUFFER, _TF_LISTENER, _TF_NODE
    if _TF_BUFFER is not None:
        return _TF_BUFFER
    try:
        import rclpy
        from tf2_ros import Buffer, TransformListener

        if not rclpy.ok():
            rclpy.init()
        _TF_NODE = rclpy.create_node("chatdsg_persistent_tf_listener")
        _TF_BUFFER = Buffer()
        _TF_LISTENER = TransformListener(_TF_BUFFER, _TF_NODE, spin_thread=True)
        # Cho phép background spin thread có 0.1s warm up
        time.sleep(0.1)
        return _TF_BUFFER
    except Exception as ex:
        logger.debug(f"Failed to create persistent TF listener: {ex}")
        return None


def _get_live_tf_pose(
    robot_name: str = robot_profile.ROBOT_NAME, timeout_sec: float = 0.4, max_retries: int = 3
) -> Optional[Tuple[float, float, float]]:
    """
    Look up real-time TF pose of the robot relative to 'map' or 'world' in ROS 2.
    Sử dụng cơ chế Retry tích cực để tránh race condition khi buffer vừa nhận gói tin.
    """
    buffer = _get_persistent_tf_buffer()
    if buffer is None:
        return None

    try:
        import rclpy
        from rclpy.time import Time

        # RISBot2: thân robot là base_link (URDF), tham chiếu là map (AMCL); không thử các khung
        # của Spot/FakeSpot vì mỗi khung sai tốn một lần chờ timeout.
        candidate_frames = [robot_profile.ROBOT_BASE_FRAME]
        ref_frames = robot_profile.TF_REF_FRAMES

        for attempt in range(max_retries):
            for ref in ref_frames:
                for frame in candidate_frames:
                    try:
                        if buffer.can_transform(
                            ref,
                            frame,
                            Time(),
                            timeout=rclpy.duration.Duration(seconds=timeout_sec),
                        ):
                            t = buffer.lookup_transform(ref, frame, Time())
                            x = float(t.transform.translation.x)
                            y = float(t.transform.translation.y)
                            z = float(t.transform.translation.z)
                            logger.info(
                                f"[Attempt {attempt+1}] Live TF detected: frame '{frame}' in '{ref}' -> ({x:.2f}, {y:.2f}, {z:.2f})"
                            )
                            return (x, y, z)
                    except Exception:
                        pass
            # Nếu chưa có gói tin TF trong buffer, chờ 0.15s cho thread lắng nghe cập nhật
            if attempt < max_retries - 1:
                time.sleep(0.15)

    except Exception as ex:
        logger.debug(f"Live TF lookup error: {ex}")

    return None


def get_robot_semantic_location(
    robot_name: str = robot_profile.ROBOT_NAME,
    dsgdb_conf: HeraclesDsgInterface = None,
) -> str:
    """
    Tra cứu tọa độ, Place gần nhất, Room hiện tại và đồ vật xung quanh robot trong 3D DSG.
    Ưu tiên: 1. Đọc trực tiếp từ ROS 2 TF -> 2. Tra cứu từ Neo4j Robot node -> 3. Mặc định R1.
    """
    robot_name = robot_profile.resolve_robot_name(robot_name)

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

    pose = None
    source = "live_tf"

    # 1. Thử lấy vị trí trực tiếp từ ROS 2 TF với 3 lần retry
    pose = _get_live_tf_pose(robot_name=robot_name, timeout_sec=0.4, max_retries=3)

    with Neo4jWrapper(
        dsgdb_conf.uri,
        (
            dsgdb_conf.username.get_secret_value(),
            dsgdb_conf.password.get_secret_value(),
        ),
        atomic_queries=True,
        print_profiles=False,
    ) as db:
        # 2. Nếu không có TF live, tra cứu từ Neo4j Robot node (do state updater nạp)
        if pose is None:
            robot_query = f"""
            MATCH (r:Robot {{name: '{robot_name}'}})
            WHERE r.position IS NOT NULL
            RETURN r.position.x AS x, r.position.y AS y, r.position.z AS z
            """
            try:
                res = db.query(robot_query)
                if res and len(res) > 0:
                    pose = (float(res[0]["x"]), float(res[0]["y"]), float(res[0]["z"]))
                    source = "neo4j_robot_node"
            except Exception as ex:
                logger.debug(f"Robot DB query exception: {ex}")

        # 3. Nếu vẫn không có tọa độ: robot thật báo không rõ vị trí thay vì đoán
        if pose is None and robot_profile.LOCATION_FALLBACK != "r1":
            return json.dumps(
                {
                    "robot": robot_name,
                    "pose_source": "unavailable",
                    "status": "Robot position is unknown: no TF from the map frame to the robot "
                    "and no Robot node in the database. Do not assume a starting room; tell the "
                    "user that localization is not available.",
                    "current_room_id": "unknown",
                },
                ensure_ascii=False,
                indent=2,
            )

        # Bản mô phỏng: fallback về phòng xuất phát R1
        if pose is None:
            return json.dumps(
                {
                    "robot": robot_name,
                    "pose_source": "fallback_default",
                    "status": "Vị trí robot chưa nhận được từ TF hoặc DB. Mặc định ở phòng xuất phát r1 (Main Lounge).",
                    "current_room_id": "r1",
                    "current_room_class": "lounge",
                    "objects_in_current_room": [
                        "o30 (trash bin)",
                        "o8 (food)",
                        "o275 (bed)",
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )

        x, y, z = pose

        # 4. Tìm Place gần nhất và tất cả Room trong 3D Scene Graph (hỗ trợ cả 0, 1 hoặc nhiều Room)
        geo_query = f"""
        MATCH (p)
        WHERE (p:MeshPlace OR p:Place) AND p.center IS NOT NULL
        WITH p, point.distance(p.center, point({{x: {x}, y: {y}, z: {z}}})) AS place_dist
        ORDER BY place_dist ASC LIMIT 1
        OPTIONAL MATCH (r:Room)-[:CONTAINS*1..3]->(p)
        RETURN p.nodeSymbol AS nearest_place,
               place_dist AS distance_to_place,
               r.nodeSymbol AS room_id,
               r.class AS room_class,
               r.semantic_aliases AS room_aliases
        """
        try:
            place_res = db.query(geo_query)
        except Exception:
            place_res = []

        rooms_query = """
        MATCH (r:Room)
        RETURN r.nodeSymbol AS id, r.class AS room_class, r.semantic_aliases AS aliases,
               r.center.x AS rx, r.center.y AS ry, r.center.z AS rz
        """
        try:
            all_rooms = db.query(rooms_query) or []
        except Exception:
            all_rooms = []
        total_rooms = len(all_rooms)

        nearest_place = place_res[0].get("nearest_place") if place_res else None
        distance_to_place = (
            round(float(place_res[0].get("distance_to_place", 0.0)), 2)
            if place_res and place_res[0].get("distance_to_place") is not None
            else None
        )
        # Mặc định R1/lounge chỉ đúng với Building 45 mô phỏng; robot thật hỗ trợ cả 0 Room và 1+ Room
        sim_fallback = robot_profile.LOCATION_FALLBACK == "r1"
        room_id = place_res[0].get("room_id") if place_res else None
        room_class = place_res[0].get("room_class") if place_res else None
        room_aliases = (place_res[0].get("room_aliases") or []) if place_res else []

        if room_id is None:
            if total_rooms == 1:
                only_room = all_rooms[0]
                room_id = only_room.get("id")
                room_class = only_room.get("room_class")
                room_aliases = only_room.get("aliases") or []
            elif total_rooms > 1:
                rooms_with_center = [
                    r for r in all_rooms if r.get("rx") is not None and r.get("ry") is not None
                ]
                if rooms_with_center:
                    nearest_r = min(
                        rooms_with_center,
                        key=lambda r: math.hypot(float(r["rx"]) - x, float(r["ry"]) - y),
                    )
                    room_id = nearest_r.get("id")
                    room_class = nearest_r.get("room_class")
                    room_aliases = nearest_r.get("aliases") or []
            elif sim_fallback:
                room_id = "R1"
                room_class = "lounge"

        # 5. Lấy danh sách đồ vật trong phòng hoặc gần robot nhất
        objects_in_room = []
        if room_id:
            obj_query = f"""
            MATCH (r:Room {{nodeSymbol: '{room_id}'}})-[:CONTAINS*1..3]->(o:Object)
            RETURN DISTINCT o.nodeSymbol AS id, o.class AS class, o.semantic_aliases AS aliases, o.material AS material
            LIMIT 15
            """
            try:
                obj_res = db.query(obj_query) or []
                objects_in_room = [
                    f"{o['id']} ({o['class']}{', ' + o['material'] if o.get('material') else ''})"
                    for o in obj_res
                    if "id" in o
                ]
            except Exception:
                pass

        if not objects_in_room:
            nearby_obj_query = f"""
            MATCH (o:Object)
            WHERE o.center IS NOT NULL
            WITH o, point.distance(o.center, point({{x: {x}, y: {y}, z: {z}}})) AS dist
            ORDER BY dist ASC
            LIMIT 30
            RETURN o.nodeSymbol AS id, o.class AS class, o.semantic_aliases AS aliases,
                   o.material AS material, round(dist * 100.0) / 100.0 AS distance_m
            """
            try:
                nearby_res = db.query(nearby_obj_query) or []
                objects_in_room = [
                    f"{o['id']} ({o['class']}{', ' + o['material'] if o.get('material') else ''}, {o.get('distance_m')}m)"
                    for o in nearby_res
                    if "id" in o
                ]
            except Exception:
                pass

        result = {
            "robot": robot_name,
            "pose_source": source,
            "coordinates": {"x": round(x, 2), "y": round(y, 2), "z": round(z, 2)},
            "nearest_place": nearest_place,
            "distance_to_nearest_place_meters": distance_to_place,
            "room_count": total_rooms,
            "current_room_id": (
                "single_room"
                if total_rooms == 0
                else (room_id.lower() if room_id else ("r1" if sim_fallback else "unknown"))
            ),
            "current_room_class": "single_room" if total_rooms == 0 else room_class,
            "room_aliases": room_aliases,
            "objects_in_current_room": objects_in_room,
        }
        if total_rooms == 0:
            result["status"] = (
                "Single-room environment (no Room layer in scene graph). "
                "Use Place (p...) or Object (o...) symbols directly."
            )

        return json.dumps(result, ensure_ascii=False, indent=2)


robot_location_tool = ToolDescription(
    name="get_robot_location",
    description=f"Retrieve current coordinates, nearest Place ID, containing Room ID, and nearby objects for the robot (e.g. '{robot_profile.ROBOT_NAME}'). Uses real-time ROS 2 TF or DSG database. Use this tool when the user asks where the robot is, or asks for actions relative to the robot's current location/room.",
    parameters=[
        FunctionParameter(
            "robot_name",
            str,
            f"The name of the robot to look up (default: '{robot_profile.ROBOT_NAME}').",
        ),
    ],
    function=get_robot_semantic_location,
)

register_tool(robot_location_tool)
