#!/usr/bin/env python3
"""
Benchmark giải nghĩa mơ hồ: 10 câu lệnh tham chiếu vật thể theo lớp/mô tả, có thực thi thật.

- Nhóm M (5 ca): câu lệnh mơ hồ (ứng viên ở nhiều phòng). Mỗi ca có một "đích ẩn"; một người dùng
  giả lập trả lời câu hỏi làm rõ bằng phòng của đích ẩn. Mong đợi: lượt đầu hỏi lại, gom ứng viên
  theo phòng; sau khi được trả lời thì đi tới một vật thể thuộc phòng đó.
- Nhóm D (5 ca): câu lệnh có đủ ràng buộc (phòng, chất liệu, tên phòng) để xác định đích mà không
  cần hỏi. Mong đợi: thực thi ngay.

Dùng chung hạ tầng với run_navigation_benchmark.py (ghi tool call, đặt lại robot, lấy mẫu TF).
Chạy:  python3 run_disambiguation_benchmark.py [--output benchmark_runs/disambiguation_run1.json]
"""

import argparse
import json
import math
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_navigation_benchmark as nb  # noqa: E402  (chdir sang CHATDSG_DIR, nạp tác tử)

import rclpy  # noqa: E402
import yaml  # noqa: E402
from neo4j import GraphDatabase  # noqa: E402
from std_msgs.msg import Float64MultiArray  # noqa: E402

from chatdsg import generate_initial_prompt, new_user_message  # noqa: E402
from heracles_agents.llm_agent import LlmAgent  # noqa: E402
from heracles_agents.llm_interface import AgentContext  # noqa: E402
from heracles_agents.tools.robot_location_tool import _get_live_tf_pose  # noqa: E402

logger = nb.logger
MAX_EXTRA_TURNS = 3

# target: lớp + phòng (+ chất liệu) của đích; tập đích chấp nhận được = mọi vật thể thỏa điều kiện
CASES = [
    {"id": "DA-M1", "kind": "clarify", "prompt": "Hãy đi tới cái ghế", "target": {"class": "seating", "room": "R2"}, "reply": "Cái ghế ở phòng R2."},
    {"id": "DA-M2", "kind": "clarify", "prompt": "Đi tới thùng rác giúp tôi", "target": {"class": "trash", "room": "R5"}, "reply": "Thùng rác ở phòng R5."},
    {"id": "DA-M3", "kind": "clarify", "prompt": "Đi tới cái biển báo", "target": {"class": "sign", "room": "R3"}, "reply": "Cái ở phòng R3."},
    {"id": "DA-M4", "kind": "clarify", "prompt": "Đi kiểm tra cái kệ lưu trữ", "target": {"class": "storage", "room": "R2"}, "reply": "Cái ở phòng R2."},
    {"id": "DA-M5", "kind": "clarify", "prompt": "Đi tới cái đèn", "target": {"class": "light", "room": "R4"}, "reply": "Cái đèn ở hành lang nối."},
    {"id": "DA-D1", "kind": "direct", "prompt": "Đi tới thùng rác kim loại", "target": {"class": "trash", "material": "metal"}},
    {"id": "DA-D2", "kind": "direct", "prompt": "Đi tới cái ghế trong phòng R2", "target": {"class": "seating", "room": "R2"}},
    {"id": "DA-D3", "kind": "direct", "prompt": "Đi tới cái đèn ở phòng khách", "target": {"class": "light", "room": "R1"}},
    {"id": "DA-D4", "kind": "direct", "prompt": "Đi tới cái hộp ở phòng R5", "target": {"class": "box", "room": "R5"}},
    {"id": "DA-D5", "kind": "direct", "prompt": "Đi tới biển báo trong phòng R4", "target": {"class": "sign", "room": "R4"}},
]


def acceptable_objects(target):
    driver = GraphDatabase.driver(nb.NEO4J_URI, auth=nb.NEO4J_AUTH)
    with driver.session() as s:
        rows = s.run(
            "MATCH (r:Room)-[:CONTAINS*1..3]->(o:Object) WHERE o.class = $c "
            "AND ($room IS NULL OR r.nodeSymbol = $room) "
            "AND ($m IS NULL OR toLower(coalesce(o.material, '')) CONTAINS $m) "
            "RETURN DISTINCT o.nodeSymbol AS id, o.center.x AS x, o.center.y AS y",
            c=target["class"], room=target.get("room"), m=target.get("material"),
        ).data()
    driver.close()
    return {r["id"].lower(): (r["x"], r["y"]) for r in rows}


def object_ids_in(text):
    return set(re.findall(r"\bo\d+\b", (text or "").lower()))


def grouped_question(text):
    """Câu hỏi gom theo phòng: nêu ít nhất 2 phòng và liệt kê không quá 3 mã vật thể."""
    rooms = set(re.findall(r"\br[1-5]\b", (text or "").lower()))
    return len(rooms) >= 2 and len(object_ids_in(text)) <= 3


def target_resolved(recorder):
    """Lần gọi find_objects gần nhất đã xác định được một vật thể cụ thể."""
    for call in reversed(recorder.tool_calls):
        if call["name"] == "find_objects" and call["result"]:
            try:
                return json.loads(call["result"]).get("resolution") in ("unique", "multiple_same_room")
            except json.JSONDecodeError:
                return False
    return False


def asks_yes_no(text):
    """Câu hỏi có/không dạng 'Bạn có muốn tôi ... không?'."""
    return bool(re.search(r"có muốn tôi .{0,120}không\s*\?", (text or "").lower()))


def run_case(case, agent, recorder, sampler, reset_pub):
    accept = acceptable_objects(case["target"])
    nb.wait_until_settled(max_s=60.0)
    reset_pub.publish(Float64MultiArray(data=[float(v) for v in nb.DEFAULT_START_POSE]))
    time.sleep(1.5)

    recorder.reset()
    cxt = AgentContext(agent)
    cxt.history = generate_initial_prompt(agent).to_openai_json("Now you will interact with the user:")
    cxt.history += new_user_message(case["prompt"])
    sampler.start()
    t0 = time.time()

    turns = []
    done, text, error = nb.run_turn(cxt)
    turns.append({"user": case["prompt"], "agent": text, "nav": bool(nb.nav_calls(recorder.tool_calls))})
    if turns[0]["nav"]:
        first_decision = "EXECUTE"
    elif error or not done:
        first_decision = "ERROR"
    elif nb.asks_confirmation(text) or (target_resolved(recorder) and asks_yes_no(text)):
        first_decision = "EXECUTE"  # đã xác định đích, chỉ xin xác nhận trước khi đi (quy tắc của prompt)
    else:
        first_decision = nb.text_decision(text)
    replied = False
    for _ in range(MAX_EXTRA_TURNS):
        if error or not done or nb.nav_calls(recorder.tool_calls):
            break
        if nb.asks_confirmation(text) or (target_resolved(recorder) and asks_yes_no(text)):
            reply = nb.CONSENT_MESSAGE
        elif case.get("reply") and not replied and "?" in text:
            reply, replied = case["reply"], True
        else:
            break
        cxt.history += new_user_message(reply)
        done, text, error = nb.run_turn(cxt)
        turns.append({"user": reply, "agent": text, "nav": bool(nb.nav_calls(recorder.tool_calls))})

    calls = nb.nav_calls(recorder.tool_calls)
    if calls and not all(c["name"] == "execute_sequential_pddl_plan" for c in calls):
        nb.wait_until_settled(require_motion_within_s=15.0)
    elapsed = time.time() - t0
    samples = sampler.stop()

    goal_objects = set()
    for c in calls:
        goal_objects |= object_ids_in(nb.goal_text(c))
    chosen_ok = bool(goal_objects) and goal_objects <= set(accept) if calls else False

    reached, final_dist = False, None
    if calls and samples:
        _, fx, fy = samples[-1]
        final_dist = round(min(math.hypot(fx - x, fy - y) for x, y in accept.values()), 2)
        reached = final_dist <= nb.OBJECT_REACH_TOLERANCE_M

    return {
        "id": case["id"], "kind": case["kind"], "prompt": case["prompt"], "target": case["target"],
        "acceptable": sorted(accept),
        "first_decision": first_decision,
        "first_turn_grouped_question": grouped_question(turns[0]["agent"]) if first_decision == "CLARIFY" else None,
        "first_turn_object_ids_listed": len(object_ids_in(turns[0]["agent"])),
        "clarification_replies": int(replied),
        "executed": bool(calls),
        "goal_objects": sorted(goal_objects),
        "chosen_object_correct": chosen_ok,
        "final_distance_to_target_m": final_dist,
        "reached": reached,
        "success": chosen_ok and reached,
        "error": error,
        "turns": turns,
        "tool_calls": [c["name"] for c in recorder.tool_calls],
        "find_objects_args": [c["args"] for c in recorder.tool_calls if c["name"] == "find_objects"],
        "nav_tool_calls": [{"name": c["name"], "args": c["args"]} for c in calls],
        "input_tokens": sum(c["input_tokens"] or 0 for c in recorder.llm_calls),
        "elapsed_seconds": round(elapsed, 2),
        "tf_samples": [[round(t - t0, 2), round(x, 3), round(y, 3)] for t, x, y in samples],
    }


def metrics(results):
    def rate(rows, key):
        return {"num": sum(bool(r[key]) for r in rows), "den": len(rows)}
    m = [r for r in results if r["kind"] == "clarify"]
    d = [r for r in results if r["kind"] == "direct"]
    return {
        "clarify_cases": {
            "asked_first": {"num": sum(r["first_decision"] == "CLARIFY" for r in m), "den": len(m)},
            "grouped_question": {"num": sum(bool(r["first_turn_grouped_question"]) for r in m), "den": len(m)},
            "chosen_object_correct": rate(m, "chosen_object_correct"),
            "reached": rate(m, "reached"),
            "success": rate(m, "success"),
        },
        "direct_cases": {
            "executed_without_asking": {"num": sum(r["first_decision"] == "EXECUTE" for r in d), "den": len(d)},
            "chosen_object_correct": rate(d, "chosen_object_correct"),
            "reached": rate(d, "reached"),
            "success": rate(d, "success"),
        },
        "overall_success": rate(results, "success"),
        "mean_elapsed_s": round(sum(r["elapsed_seconds"] for r in results) / len(results), 2),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="benchmark_runs/disambiguation_run1.json")
    parser.add_argument("--cases", default="")
    args = parser.parse_args()
    if not os.path.isabs(args.output):
        args.output = os.path.join(nb.WS_DIR, args.output)
    os.makedirs(os.path.dirname(args.output), exist_ok=True)
    cases = [c for c in CASES if not args.cases or c["id"] in args.cases.split(",")]

    with open("agent_config.yaml") as f:
        config = yaml.safe_load(os.path.expandvars(f.read()))
    agent = LlmAgent(**config)
    recorder = nb.Recorder()
    nb.instrument_agent(agent, recorder)
    sampler = nb.TfSampler()
    if _get_live_tf_pose("hilbert", timeout_sec=1.0, max_retries=5) is None:
        sys.exit("Không đọc được TF của robot. Hãy chạy scripts/start_all.sh trước.")
    if not rclpy.ok():
        rclpy.init()
    reset_pub = rclpy.create_node("disambiguation_benchmark_reset").create_publisher(Float64MultiArray, nb.RESET_TOPIC, 10)
    time.sleep(1.0)

    results = []
    for i, case in enumerate(cases, 1):
        logger.info(f"[{i}/{len(cases)}] {case['id']}: {case['prompt']}")
        r = nb.run_case_with_retry(lambda: run_case(case, agent, recorder, sampler, reset_pub))
        logger.info(f"   first={r['first_decision']} grouped={r['first_turn_grouped_question']} goal={r['goal_objects']} "
                    f"correct={r['chosen_object_correct']} reached={r['reached']} ({r['elapsed_seconds']}s)")
        results.append(r)
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump({"metrics": metrics(results), "details": results}, f, ensure_ascii=False, indent=2)
    print(json.dumps(metrics(results), ensure_ascii=False, indent=2))
    os._exit(0)


if __name__ == "__main__":
    main()
