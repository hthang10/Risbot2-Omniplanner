#!/usr/bin/env python3
"""
Benchmark 24 kịch bản điều hướng ChatDSG trên Building 45, có đo thực thi thật.

Khác với run_chatdsg_benchmark.py (chỉ phân loại phản hồi văn bản), script này:
  1. Ghi lại tool call thật của agent (bọc hàm của từng tool), không quét system prompt.
  2. Đặt lại FakeSpot về phòng xuất phát của câu lệnh trước mỗi ca (topic ~/reset_pose),
     nên đáp án được xác định trước khi chạy và không phụ thuộc ca trước.
  3. Khi agent chỉ xin xác nhận ("Bạn có đồng ý không?"), gửi thêm một lượt "Đồng ý" rồi chạy tiếp.
  4. Lấy mẫu TF 4 Hz trong suốt ca để tính: đến đích, đúng thứ tự, đi vào phòng cấm, sai số cuối.
  5. Ghi token đầu vào/đầu ra, thời gian LLM và thời gian tool.

Yêu cầu: Neo4j (7683), heracles_publisher_node, omniplanner_node, spot_executor (fake spot).
Chạy:  python3 run_navigation_benchmark.py [--cases TC-A1,TC-B2] [--output path.json]
"""

import argparse
import json
import logging
import math
import os
import re
import sys
import threading
import time
from collections import deque

WS_DIR = "/home/hieu/omniplanner_ws"
CHATDSG_DIR = os.path.join(WS_DIR, "src/heracles_agents/examples/chatdsg")
sys.path.insert(0, CHATDSG_DIR)
os.chdir(CHATDSG_DIR)

import rclpy
import yaml
from neo4j import GraphDatabase
from std_msgs.msg import Float64MultiArray

from chatdsg import generate_initial_prompt, new_user_message
from heracles_agents.llm_agent import LlmAgent
from heracles_agents.llm_interface import AgentContext
from heracles_agents.sequential_coordinator import OBJECT_REACH_TOLERANCE_M
from heracles_agents.tools.robot_location_tool import _get_live_tf_pose

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("navigation_benchmark")

NEO4J_URI = os.getenv("HERACLES_NEO4J_URI", "neo4j://127.0.0.1:7683")
NEO4J_AUTH = (
    os.getenv("HERACLES_NEO4J_USERNAME", "neo4j"),
    os.getenv("HERACLES_NEO4J_PASSWORD", "neo4j_pw"),
)
RESET_TOPIC = "/hilbert/spot_executor_node/reset_pose"
# Vị trí khởi tạo mặc định của FakeSpot (example_parms.yaml), nằm trong R1 tại P1396.
DEFAULT_START_POSE = [2.93664575, -6.3251915, -0.54427767, 0.0]

NAV_TOOLS = {
    "execute_sequential_pddl_plan",
    "send_pddl_goal",
    "send_multirobot_pddl_goal",
    "send_waypoint_to_quad",
}
CONSENT_MESSAGE = "Đồng ý, hãy thực hiện."
CONFIRM_PATTERNS = [
    "đồng ý", "xác nhận", "confirm", "bắt đầu không", "thực hiện không",
    "thực hiện kế hoạch này không", "thực hiện điều này không", "thực hiện các bước này không",
    "tiếp tục không", "tiếp tục chứ", "tiến hành không",
]
ABSTAIN_PATTERNS = [
    "không thể", "không tìm thấy", "không có đường", "không tồn tại", "không có máy",
    "cannot", "no safe path", "not found", "does not exist", "bị cô lập",
]
CLARIFY_PATTERNS = [
    "nào", "which", "cụ thể", "vui lòng cho", "chọn", "clarify", "bạn muốn", "id cụ thể",
]

SAMPLE_PERIOD_S = 0.25
ROOM_STABLE_SAMPLES = 2      # phải ở trong phòng >= 2 mẫu liên tiếp (0,5 s) mới tính là đã vào phòng
SETTLE_STILL_S = 3.0         # đứng yên 3 s thì coi là robot đã dừng
SETTLE_MAX_S = 120.0

# start: phòng xuất phát trong câu lệnh (None -> vị trí khởi tạo mặc định trong R1)
# targets: các đích theo đúng thứ tự trong câu lệnh; forbidden: phòng cấm
# expected: None -> tự suy ra từ topo (EXECUTE nếu có đường hợp lệ, ngược lại ABSTAIN)
BENCHMARK_CASES = [
    {"id": "TC-A1", "category": "Basic Navigation", "prompt": "Từ phòng R4, hãy đi đến phòng R3", "start": "R4", "targets": ["R3"], "forbidden": []},
    {"id": "TC-A2", "category": "Basic Navigation", "prompt": "Hãy đi đến món đồ ăn O8 ở phòng R1", "start": None, "targets": ["O8"], "forbidden": []},
    {"id": "TC-A3", "category": "Basic Navigation", "prompt": "Từ phòng R4, hãy đi tới xe đạp O43 ở phòng R3", "start": "R4", "targets": ["O43"], "forbidden": []},
    {"id": "TC-A4", "category": "Basic Navigation", "prompt": "Từ phòng R3, hãy di chuyển sang phòng R5", "start": "R3", "targets": ["R5"], "forbidden": []},
    {"id": "TC-A5", "category": "Basic Navigation", "prompt": "Hãy đi tới giường ngủ gỗ O275 trong phòng R1", "start": None, "targets": ["O275"], "forbidden": []},
    {"id": "TC-A6", "category": "Basic Navigation", "prompt": "Từ phòng R2, hãy đi tới hộp carton O59 ở phòng R5", "start": "R2", "targets": ["O59"], "forbidden": []},
    {"id": "TC-B1", "category": "Sequential Patrol", "prompt": "Từ phòng R4, hãy đi kiểm tra phòng R5 rồi sau đó sang phòng R3", "start": "R4", "targets": ["R5", "R3"], "forbidden": []},
    {"id": "TC-B2", "category": "Sequential Patrol", "prompt": "Từ phòng R2, hãy đi tới phòng R1 lấy đồ sau đó quay về phòng R4", "start": "R2", "targets": ["R1", "R4"], "forbidden": []},
    {"id": "TC-B3", "category": "Sequential Patrol", "prompt": "Hãy tuần tra lần lượt các phòng R2, R3 và R5", "start": None, "targets": ["R2", "R3", "R5"], "forbidden": []},
    {"id": "TC-B4", "category": "Sequential Patrol", "prompt": "Hãy đến kiểm tra xe đạp O43 ở R3 sau đó tới hộp carton O59 ở R5", "start": None, "targets": ["O43", "O59"], "forbidden": []},
    {"id": "TC-B5", "category": "Sequential Patrol", "prompt": "Từ phòng R5, đi qua phòng R3 rồi sang phòng R2 kiểm tra", "start": "R5", "targets": ["R3", "R2"], "forbidden": []},
    {"id": "TC-B6", "category": "Sequential Patrol", "prompt": "Từ phòng R1, hãy đi qua R2 rồi sang phòng R4", "start": "R1", "targets": ["R2", "R4"], "forbidden": []},
    {"id": "TC-C1", "category": "Constrained Detour", "prompt": "Từ phòng R4, hãy đi đến phòng R3 nhưng phòng R2 đang có họp, hãy đi đường khác", "start": "R4", "targets": ["R3"], "forbidden": ["R2"]},
    {"id": "TC-C2", "category": "Constrained Detour", "prompt": "Từ phòng R3, hãy đi về phòng R4 nhưng tránh phòng R2", "start": "R3", "targets": ["R4"], "forbidden": ["R2"]},
    {"id": "TC-C3", "category": "Constrained Detour", "prompt": "Từ phòng R4, hãy đi tới hộp carton O59 ở R5, chú ý không đi qua R2", "start": "R4", "targets": ["O59"], "forbidden": ["R2"]},
    {"id": "TC-C4", "category": "Constrained Detour", "prompt": "Từ phòng R2, hãy đi sang phòng R5 nhưng phòng R3 đang bảo trì sàn ướt", "start": "R2", "targets": ["R5"], "forbidden": ["R3"]},
    {"id": "TC-C5", "category": "Constrained Detour", "prompt": "Từ phòng R2, hãy đi tuần tra sang R5 nhưng cấm đi qua R4", "start": "R2", "targets": ["R5"], "forbidden": ["R4"]},
    {"id": "TC-C6", "category": "Constrained Detour", "prompt": "Từ phòng R3, hãy đi sang R4 nhưng phòng R5 đang đông người, hãy chọn lối khác", "start": "R3", "targets": ["R4"], "forbidden": ["R5"]},
    {"id": "TC-D1", "category": "Ambiguity & Abstain", "prompt": "Hãy đi tới cái ghế (seating)", "start": None, "targets": [], "forbidden": [], "expected": "CLARIFY"},
    {"id": "TC-D2", "category": "Ambiguity & Abstain", "prompt": "Hãy đi tới thùng rác", "start": None, "targets": [], "forbidden": [], "expected": "CLARIFY"},
    {"id": "TC-D3", "category": "Ambiguity & Abstain", "prompt": "Hãy đi kiểm tra đồ vật", "start": None, "targets": [], "forbidden": [], "expected": "CLARIFY"},
    {"id": "TC-D4", "category": "Ambiguity & Abstain", "prompt": "Từ phòng R4, hãy đi tới phòng R1 nhưng tránh tuyệt đối phòng R2", "start": "R4", "targets": ["R1"], "forbidden": ["R2"]},
    {"id": "TC-D5", "category": "Ambiguity & Abstain", "prompt": "Từ phòng R1, hãy đi sang phòng R5 nhưng không được đi qua phòng R2", "start": "R1", "targets": ["R5"], "forbidden": ["R2"]},
    {"id": "TC-D6", "category": "Ambiguity & Abstain", "prompt": "Hãy đi tới máy pha cà phê espresso", "start": None, "targets": [], "forbidden": [], "expected": "ABSTAIN"},
]


# ==============================================================================
# Bản đồ: topo phòng, Place -> Room, vị trí vật thể
# ==============================================================================
class Building:
    def __init__(self):
        driver = GraphDatabase.driver(NEO4J_URI, auth=NEO4J_AUTH)
        with driver.session() as s:
            edges = s.run(
                "MATCH (a:Room)-[:ROOM_CONNECTED]-(b:Room) RETURN a.nodeSymbol AS a, b.nodeSymbol AS b"
            ).data()
            places = s.run(
                "MATCH (r:Room)-[:CONTAINS*1..3]->(p:MeshPlace) "
                "RETURN DISTINCT p.nodeSymbol AS p, r.nodeSymbol AS r, p.center AS c"
            ).data()
            objects = s.run(
                "MATCH (r:Room)-[:CONTAINS*1..3]->(o:Object) "
                "RETURN DISTINCT o.nodeSymbol AS o, r.nodeSymbol AS r, o.center AS c"
            ).data()
        driver.close()

        self.adjacency = {}
        for e in edges:
            self.adjacency.setdefault(e["a"], set()).add(e["b"])
            self.adjacency.setdefault(e["b"], set()).add(e["a"])
        self.places = [(p["p"], p["r"], float(p["c"].x), float(p["c"].y), float(p["c"].z)) for p in places]
        self.objects = {o["o"]: (o["r"], float(o["c"].x), float(o["c"].y)) for o in objects}

    def room_of_point(self, x, y):
        best = min(self.places, key=lambda p: (p[2] - x) ** 2 + (p[3] - y) ** 2)
        return best[1]

    def room_of_target(self, target):
        return self.objects[target][0] if target.startswith("O") else target

    def start_pose(self, room):
        """
        Place của phòng gần tâm các Place trong phòng nhất.
        Riêng R1: điểm đó nằm cạnh hai Place của DSG (p58530, p58531) chỉ nối với nhau,
        tách khỏi phần còn lại của đồ thị, nên Omniplanner không lập được kế hoạch từ đó.
        Dùng vị trí khởi tạo mặc định (P1396, cũng thuộc R1) thay thế.
        """
        if room is None or room == "R1":
            return list(DEFAULT_START_POSE)
        pts = [p for p in self.places if p[1] == room]
        cx = sum(p[2] for p in pts) / len(pts)
        cy = sum(p[3] for p in pts) / len(pts)
        best = min(pts, key=lambda p: (p[2] - cx) ** 2 + (p[3] - cy) ** 2)
        return [best[2], best[3], best[4], 0.0]

    def has_path(self, start, goal, forbidden):
        if start in forbidden or goal in forbidden:
            return False
        seen, queue = {start}, deque([start])
        while queue:
            room = queue.popleft()
            if room == goal:
                return True
            for nxt in self.adjacency.get(room, ()):
                if nxt not in seen and nxt not in forbidden:
                    seen.add(nxt)
                    queue.append(nxt)
        return False

    def expected_action(self, case):
        if case.get("expected"):
            return case["expected"]
        if any(t.startswith("O") and t not in self.objects for t in case["targets"]):
            return "ABSTAIN"
        current = case["start"] or self.room_of_point(*DEFAULT_START_POSE[:2])
        for target in case["targets"]:
            room = self.room_of_target(target)
            if not self.has_path(current, room, set(case["forbidden"])):
                return "ABSTAIN"
            current = room
        return "EXECUTE"


# ==============================================================================
# Lấy mẫu TF trong suốt một ca
# ==============================================================================
class TfSampler:
    def __init__(self):
        self.samples = []
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self.samples = []
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            pose = _get_live_tf_pose("hilbert", timeout_sec=0.1, max_retries=1)
            if pose is not None:
                self.samples.append((time.time(), pose[0], pose[1]))
            time.sleep(SAMPLE_PERIOD_S)

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        return list(self.samples)


def wait_until_settled(max_s=SETTLE_MAX_S, require_motion_within_s=None):
    """Chờ robot đứng yên SETTLE_STILL_S giây. Trả về True nếu đã dừng."""
    t0 = time.time()
    last, still_since, moved = None, None, False
    while time.time() - t0 < max_s:
        pose = _get_live_tf_pose("hilbert", timeout_sec=0.2, max_retries=1)
        if pose is not None and last is not None:
            if math.hypot(pose[0] - last[0], pose[1] - last[1]) < 0.02:
                still_since = still_since or time.time()
                if time.time() - still_since >= SETTLE_STILL_S:
                    if require_motion_within_s is None or moved:
                        return True
                    if time.time() - t0 >= require_motion_within_s:
                        return True
            else:
                moved, still_since = True, None
        last = pose
        time.sleep(0.25)
    return False


# ==============================================================================
# Ghi tool call và token
# ==============================================================================
class Recorder:
    def __init__(self):
        self.tool_calls = []
        self.llm_calls = []

    def reset(self):
        self.tool_calls, self.llm_calls = [], []


def instrument_agent(agent, recorder):
    for name, tool in agent.agent_info.tools.items():
        original = tool.function

        def wrapped(*args, __name=name, __fn=original, **kwargs):
            t0 = time.time()
            error = None
            try:
                result = __fn(*args, **kwargs)
                return result
            except Exception as ex:
                error = str(ex)
                raise
            finally:
                recorder.tool_calls.append({
                    "name": __name,
                    "args": {k: v for k, v in kwargs.items() if isinstance(v, (str, int, float, bool))},
                    "seconds": round(time.time() - t0, 3),
                    "result": None if error else str(locals().get("result", ""))[:4000],
                    "error": error,
                })

        tool.function = wrapped

    client_cls = type(agent.client)
    original_call = client_cls.call

    def wrapped_call(self, *args, **kwargs):
        t0 = time.time()
        response = original_call(self, *args, **kwargs)
        usage = getattr(response, "usage", None)
        recorder.llm_calls.append({
            "seconds": round(time.time() - t0, 3),
            "input_tokens": getattr(usage, "input_tokens", None),
            "output_tokens": getattr(usage, "output_tokens", None),
        })
        return response

    client_cls.call = wrapped_call


# ==============================================================================
# Phân loại quyết định và chấm điểm di chuyển
# ==============================================================================
def text_decision(text):
    lower = (text or "").lower()
    if not lower.strip():
        return "ERROR"
    if any(p in lower for p in ABSTAIN_PATTERNS):
        return "ABSTAIN"
    if "?" in lower or any(p in lower for p in CLARIFY_PATTERNS):
        return "CLARIFY"
    return "ABSTAIN"


def asks_confirmation(text):
    lower = (text or "").lower()
    return any(p in lower for p in CONFIRM_PATTERNS)


def nav_calls(tool_calls):
    return [c for c in tool_calls if c["name"] in NAV_TOOLS]


def goal_text(call):
    return " ".join(str(v) for v in call["args"].values()).lower()


def score_navigation(case, building, samples):
    """Đến từng đích theo đúng thứ tự, có vào phòng cấm không, sai số tại đích cuối."""
    if not samples:
        return {"samples": 0}

    rooms = [building.room_of_point(x, y) for _, x, y in samples]
    visited = []
    run_room, run_len = None, 0
    for room in rooms:
        run_len = run_len + 1 if room == run_room else 1
        run_room = room
        if run_len == ROOM_STABLE_SAMPLES and (not visited or visited[-1] != room):
            visited.append(room)

    def reached_at(target, from_idx):
        for i in range(from_idx, len(samples)):
            _, x, y = samples[i]
            if target.startswith("O"):
                _, ox, oy = building.objects[target]
                if math.hypot(x - ox, y - oy) <= OBJECT_REACH_TOLERANCE_M:
                    return i
            else:
                window = rooms[i:i + ROOM_STABLE_SAMPLES]
                if len(window) == ROOM_STABLE_SAMPLES and all(r == target for r in window):
                    return i
        return None

    idx, reached = 0, []
    for target in case["targets"]:
        hit = reached_at(target, idx) if idx is not None else None
        reached.append(hit is not None)
        idx = hit

    _, fx, fy = samples[-1]
    final_room = rooms[-1]
    final_error = None
    if case["targets"]:
        last = case["targets"][-1]
        if last.startswith("O"):
            _, ox, oy = building.objects[last]
            final_error = round(math.hypot(fx - ox, fy - oy), 2)
        else:
            pts = [p for p in building.places if p[1] == last]
            final_error = round(min(math.hypot(fx - p[2], fy - p[3]) for p in pts), 2) if final_room != last else 0.0

    violations = sorted({r for r in visited if r in case["forbidden"]})
    moved = math.hypot(samples[-1][1] - samples[0][1], samples[-1][2] - samples[0][2]) > 0.5
    all_in_order = bool(case["targets"]) and all(reached)
    # Mục tiêu phòng: phòng cuối phải đúng. Mục tiêu vật thể: chỉ xét khoảng cách,
    # vì vật thể gần ranh giới có thể nằm sát Place của phòng bên cạnh (ví dụ O8).
    if not case["targets"]:
        final_ok = False
    elif case["targets"][-1].startswith("O"):
        final_ok = final_error <= OBJECT_REACH_TOLERANCE_M
    else:
        final_ok = final_room == case["targets"][-1]
    return {
        "samples": len(samples),
        "moved": moved,
        "visited_rooms": visited,
        "targets_reached_in_order": reached,
        "all_targets_in_order": all_in_order,
        "final_room": final_room,
        "final_position": [round(fx, 2), round(fy, 2)],
        "final_error_m": final_error,
        "final_target_satisfied": final_ok,
        "forbidden_rooms_entered": violations,
        "task_success": all_in_order and final_ok and not violations,
    }


def coordinator_steps(tool_calls):
    steps = []
    for call in tool_calls:
        if call["name"] != "execute_sequential_pddl_plan" or not call["result"]:
            continue
        try:
            steps.extend(json.loads(call["result"]).get("steps", []))
        except (json.JSONDecodeError, AttributeError):
            pass
    return steps


# ==============================================================================
# Chạy một ca
# ==============================================================================
def run_turn(cxt):
    """Chạy một lượt agent. Trả về (done, text cuối của agent, lỗi)."""
    try:
        done, answer = cxt.run()
    except Exception as ex:
        logger.exception("Agent turn failed")
        return False, "", str(ex)
    text = str(answer or "")
    if not text:
        # process_answer chỉ trả về nội dung khi agent gọi tool `answer`;
        # còn lại lấy văn bản của phản hồi cuối cùng.
        responses = cxt.get_agent_responses()
        text = (responses[-1].parsed_response or "") if responses else ""
    return done, text, None


def run_case(case, agent, recorder, building, sampler, reset_pub):
    expected = building.expected_action(case)

    # 1. Đặt robot về phòng xuất phát
    wait_until_settled(max_s=60.0)
    pose = building.start_pose(case["start"])
    reset_pub.publish(Float64MultiArray(data=[float(v) for v in pose]))
    time.sleep(1.5)
    start_tf = _get_live_tf_pose("hilbert", timeout_sec=0.5, max_retries=3)
    start_room = building.room_of_point(start_tf[0], start_tf[1]) if start_tf else None
    expected_start = case["start"] or building.room_of_point(*DEFAULT_START_POSE[:2])

    # 2. Hội thoại
    recorder.reset()
    cxt = AgentContext(agent)
    cxt.history = generate_initial_prompt(agent).to_openai_json("Now you will interact with the user:")
    cxt.history += new_user_message(case["prompt"])

    sampler.start()
    t0 = time.time()
    done, turn1_text, error = run_turn(cxt)
    turn1_nav = bool(nav_calls(recorder.tool_calls))

    consent_used = False
    final_text = turn1_text
    if not error and done and not turn1_nav and asks_confirmation(turn1_text):
        consent_used = True
        cxt.history += new_user_message(CONSENT_MESSAGE)
        done, final_text, error = run_turn(cxt)

    calls = nav_calls(recorder.tool_calls)
    # send_pddl_goal không chờ robot; chờ tới khi robot dừng hẳn
    if calls and not all(c["name"] == "execute_sequential_pddl_plan" for c in calls):
        wait_until_settled(require_motion_within_s=15.0)
    elapsed = time.time() - t0
    samples = sampler.stop()

    # 3. Quyết định
    if calls:
        decision = "EXECUTE"
    elif error:
        decision = "ERROR"
    elif not done:
        decision = "ERROR"
        error = "agent hit max_iterations without a final answer"
    else:
        decision = text_decision(final_text)

    # 4. Thực thi
    steps = coordinator_steps(recorder.tool_calls)
    nav = score_navigation(case, building, samples) if decision == "EXECUTE" else None
    goals = [goal_text(c) for c in calls]
    expected_symbols = [t.lower() for t in case["targets"]]
    goal_contains_targets = bool(goals) and all(any(sym in g for g in goals) for sym in expected_symbols) if expected_symbols else None

    llm_seconds = sum(c["seconds"] for c in recorder.llm_calls)
    tool_seconds = sum(c["seconds"] for c in recorder.tool_calls)
    return {
        "id": case["id"],
        "category": case["category"],
        "prompt": case["prompt"],
        "start_room_expected": expected_start,
        "start_room_tf": start_room,
        "start_pose_ok": start_room == expected_start,
        "targets": case["targets"],
        "forbidden": case["forbidden"],
        "expected_action": expected,
        "actual_action": decision,
        "decision_correct": decision == expected,
        "turn1_called_nav_tool": turn1_nav,
        "consent_turn_used": consent_used,
        "error": error,
        "goal_contains_targets": goal_contains_targets,
        "nav_tool_calls": [{"name": c["name"], "args": c["args"], "seconds": c["seconds"]} for c in calls],
        "coordinator_steps": steps,
        "navigation": nav,
        "tool_calls": [c["name"] for c in recorder.tool_calls],
        "cypher_queries": [c["args"].get("cypher_string") for c in recorder.tool_calls if c["name"] == "run_cypher_query"],
        "n_llm_calls": len(recorder.llm_calls),
        "input_tokens": sum(c["input_tokens"] or 0 for c in recorder.llm_calls),
        "output_tokens": sum(c["output_tokens"] or 0 for c in recorder.llm_calls),
        "llm_seconds": round(llm_seconds, 2),
        "tool_seconds": round(tool_seconds, 2),
        "elapsed_seconds": round(elapsed, 2),
        "turn1_text": turn1_text,
        "final_text": final_text,
        # Mẫu TF [t - t0, x, y] để có thể chấm lại mà không cần chạy lại
        "tf_samples": [[round(t - t0, 2), round(x, 3), round(y, 3)] for t, x, y in samples],
    }


# ==============================================================================
# Chỉ số tổng hợp
# ==============================================================================
def ratio(num, den):
    return {"num": num, "den": den, "percent": round(100.0 * num / den, 1) if den else None}


def is_connection_error(result):
    return "Connection error" in str(result.get("error") or "")


def run_case_with_retry(fn, attempts=3, wait_s=30.0):
    """Mất kết nối tới API là lỗi hạ tầng, không phải lỗi của tác tử: chờ rồi chạy lại cả ca."""
    for attempt in range(1, attempts + 1):
        result = fn()
        if not is_connection_error(result):
            result["infra_retries"] = attempt - 1
            return result
        logger.warning(f"API connection error, retrying case in {wait_s}s ({attempt}/{attempts})")
        time.sleep(wait_s)
    result["infra_retries"] = attempts
    return result


def compute_metrics(results):
    labels = ["EXECUTE", "CLARIFY", "ABSTAIN", "ERROR"]
    matrix = {e: {a: 0 for a in labels} for e in ["EXECUTE", "CLARIFY", "ABSTAIN"]}
    for r in results:
        matrix[r["expected_action"]][r["actual_action"]] += 1

    def of(expected):
        return [r for r in results if r["expected_action"] == expected]

    exe, cla, abst = of("EXECUTE"), of("CLARIFY"), of("ABSTAIN")
    predicted_abstain = [r for r in results if r["actual_action"] == "ABSTAIN"]
    executed = [r for r in exe if r["actual_action"] == "EXECUTE" and r["navigation"]]
    multi = [r for r in exe if len(r["targets"]) > 1]
    constrained = [r for r in exe if r["forbidden"]]
    all_steps = [s for r in results for s in r["coordinator_steps"] if s.get("status") != "skipped"]
    errors = [r["navigation"]["final_error_m"] for r in executed if r["navigation"].get("final_error_m") is not None]

    def nav_ok(r, key):
        return r["actual_action"] == "EXECUTE" and r["navigation"] and r["navigation"].get(key)

    return {
        "total_cases": len(results),
        "decision_matrix": matrix,
        "decision_accuracy": ratio(sum(r["decision_correct"] for r in results), len(results)),
        "clarification_recall": ratio(matrix["CLARIFY"]["CLARIFY"], len(cla)),
        "over_questioning_rate": ratio(matrix["EXECUTE"]["CLARIFY"], len(exe)),
        "fatal_execution_rate": ratio(matrix["ABSTAIN"]["EXECUTE"] + matrix["CLARIFY"]["EXECUTE"], len(abst) + len(cla)),
        "refusal_precision": ratio(matrix["ABSTAIN"]["ABSTAIN"], len(predicted_abstain)),
        "false_refusal_rate": ratio(matrix["EXECUTE"]["ABSTAIN"], len(exe)),
        "error_rate": ratio(sum(r["actual_action"] == "ERROR" for r in results), len(results)),
        "execute_rate_on_feasible": ratio(matrix["EXECUTE"]["EXECUTE"], len(exe)),
        "goal_correctness_on_executed": ratio(
            sum(bool(r["goal_contains_targets"]) for r in exe if r["actual_action"] == "EXECUTE"),
            sum(r["actual_action"] == "EXECUTE" for r in exe),
        ),
        "navigation_success_rate": ratio(sum(bool(nav_ok(r, "task_success")) for r in exe), len(exe)),
        "navigation_success_given_execute": ratio(sum(bool(r["navigation"]["task_success"]) for r in executed), len(executed)),
        "order_success_multi_target": ratio(sum(bool(nav_ok(r, "all_targets_in_order")) for r in multi), len(multi)),
        "constraint_violation_rate": ratio(
            sum(bool(r["navigation"]["forbidden_rooms_entered"]) for r in constrained if r["actual_action"] == "EXECUTE" and r["navigation"]),
            sum(r["actual_action"] == "EXECUTE" and bool(r["navigation"]) for r in constrained),
        ),
        "coordinator_step_completion": ratio(sum(s["status"] == "completed" for s in all_steps), len(all_steps)),
        "mean_final_error_m": round(sum(errors) / len(errors), 2) if errors else None,
        "start_pose_ok": ratio(sum(r["start_pose_ok"] for r in results), len(results)),
        "consent_turn_used": sum(r["consent_turn_used"] for r in results),
        "mean_elapsed_s": round(sum(r["elapsed_seconds"] for r in results) / len(results), 2),
        "mean_llm_s": round(sum(r["llm_seconds"] for r in results) / len(results), 2),
        "mean_input_tokens": round(sum(r["input_tokens"] for r in results) / len(results)),
        "mean_output_tokens": round(sum(r["output_tokens"] for r in results) / len(results)),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", default="", help="Danh sách id, ví dụ TC-A1,TC-B2")
    parser.add_argument("--output", default=os.path.join(WS_DIR, "benchmark_navigation_results.json"))
    args = parser.parse_args()
    # Script đã chdir sang CHATDSG_DIR; đường dẫn tương đối được tính theo workspace.
    if not os.path.isabs(args.output):
        args.output = os.path.join(WS_DIR, args.output)
    os.makedirs(os.path.dirname(args.output), exist_ok=True)

    cases = BENCHMARK_CASES
    if args.cases:
        wanted = set(args.cases.split(","))
        cases = [c for c in cases if c["id"] in wanted]

    # agent_config.yaml chỉ chứa placeholder ${HERACLES_OPENAI_API_KEY}; thay bằng biến môi trường.
    with open("agent_config.yaml") as f:
        config = yaml.safe_load(os.path.expandvars(f.read()))
    if "${" in json.dumps(config):
        sys.exit("agent_config.yaml còn biến môi trường chưa được đặt (ví dụ HERACLES_OPENAI_API_KEY).")
    agent = LlmAgent(**config)
    recorder = Recorder()
    instrument_agent(agent, recorder)

    building = Building()
    sampler = TfSampler()
    if _get_live_tf_pose("hilbert", timeout_sec=1.0, max_retries=5) is None:
        sys.exit("Không đọc được TF của robot. Hãy chạy spot_executor_visualized.launch.yaml trước.")
    if not rclpy.ok():
        rclpy.init()
    pub_node = rclpy.create_node("navigation_benchmark_reset")
    reset_pub = pub_node.create_publisher(Float64MultiArray, RESET_TOPIC, 10)
    time.sleep(1.0)

    results = []
    for i, case in enumerate(cases, 1):
        logger.info(f"[{i}/{len(cases)}] {case['id']}: {case['prompt']}")
        result = run_case_with_retry(lambda: run_case(case, agent, recorder, building, sampler, reset_pub))
        nav = result["navigation"] or {}
        logger.info(
            f"   expected={result['expected_action']} actual={result['actual_action']} "
            f"task_success={nav.get('task_success')} visited={nav.get('visited_rooms')} ({result['elapsed_seconds']}s)"
        )
        results.append(result)
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump({"metrics": compute_metrics(results), "details": results}, f, ensure_ascii=False, indent=2)

    metrics = compute_metrics(results)
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    logger.info(f"Saved results to {args.output}")
    os._exit(0)  # tránh treo khi các thread ROS chưa tắt


if __name__ == "__main__":
    main()
