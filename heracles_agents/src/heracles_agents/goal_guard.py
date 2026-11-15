"""
Kiểm tra goal PDDL trước khi gửi cho robot (phiên bản v4).

Bộ kiểm tra so goal mà tác tử định gửi với (1) các câu lệnh người dùng kể từ lần gửi goal
trước và (2) kết quả find_objects gần nhất chưa được dùng. Các quy tắc là tổng quát, chỉ dựa
vào mã thực thể và cụm từ chỉ đường đi trong câu lệnh:

  - mã vật thể (O59) người dùng nêu phải có mặt trong goal dưới dạng (visited-object o59);
  - phòng sau "đi qua"/"ghé qua" (không bị phủ định) phải có trong goal;
  - các mục trên phải xuất hiện trong goal theo đúng thứ tự trong câu lệnh;
  - phòng bị cấm ("tránh R2", "không đi qua R2", "cấm R2") không được là mục tiêu trong goal;
  - nếu find_objects đã chọn được vật thể thì goal phải chứa vật thể đó; nếu kết quả còn mơ hồ
    giữa nhiều phòng thì goal phải chỉ ra một vật thể cụ thể.

Vi phạm thì công cụ không được gọi; tác tử nhận về thông báo lỗi để tự sửa goal. Nếu tác tử gửi
lại đúng goal đã bị từ chối, goal được cho qua để tránh vòng lặp vô hạn.
"""

import json
import logging
import re

logger = logging.getLogger(__name__)

GOAL_TOOLS = {"send_multirobot_pddl_goal", "execute_sequential_pddl_plan", "send_pddl_goal"}
GOAL_ARG_NAMES = ("robot_name_to_pddl_goal", "pddl_goal_sequence", "pddl_goal_string")
REJECT_MARKER = "GOAL_REJECTED"
TOOL_OUTPUT_PREFIX = "Output of tool call"

_ROOM_ALIASES = None


def _room_aliases():
    """Bảng tên gọi -> mã phòng lấy từ Neo4j (một lần); lỗi kết nối thì chỉ dùng mã phòng."""
    global _ROOM_ALIASES
    if _ROOM_ALIASES is not None:
        return _ROOM_ALIASES
    _ROOM_ALIASES = {}
    try:
        from heracles.query_interface import Neo4jWrapper
        from heracles_agents.tools.object_search_tool import _default_dsgdb_conf

        conf = _default_dsgdb_conf()
        with Neo4jWrapper(
            conf.uri,
            (conf.username.get_secret_value(), conf.password.get_secret_value()),
            atomic_queries=True,
            print_profiles=False,
        ) as db:
            records, _, _ = db.driver.execute_query(
                "MATCH (r:Room) RETURN toLower(r.nodeSymbol) AS id, coalesce(r.semantic_aliases, []) AS aliases",
                database_=db.db_name,
            )
        for rec in records:
            for alias in rec["aliases"]:
                _ROOM_ALIASES[alias.strip().lower()] = rec["id"]
    except Exception as ex:
        logger.warning(f"goal_guard: could not load room aliases ({ex}); using room IDs only")
    return _ROOM_ALIASES


def _room_pattern():
    names = sorted(_room_aliases(), key=len, reverse=True)
    alts = [re.escape(n) for n in names] + [r"r\d+"]
    return "(?:" + "|".join(alts) + r")(?![\w])"


def _room_id(token):
    token = token.strip().lower()
    return token if re.fullmatch(r"r\d+", token) else _room_aliases().get(token, token)


def parse_instruction(text):
    """Trả về (danh sách mục bắt buộc theo thứ tự [(vị trí, loại, mã)], tập phòng bị cấm)."""
    t = text.lower()
    room = _room_pattern()
    room_list = rf"(?:phòng\s+)?({room})((?:\s*(?:,|và)\s*(?:phòng\s+)?{room})*)"

    def rooms_in(match):
        ids = [_room_id(match.group(1))]
        ids += [_room_id(m) for m in re.findall(room, match.group(2) or "")]
        return ids

    forbidden, negated_spans = set(), []
    neg = rf"(?:tránh(?:\s+tuyệt\s+đối)?|cấm(?:\s+đi)?(?:\s+qua|\s+vào)?|không\s+(?:được\s+)?(?:đi\s+)?(?:qua|vào))\s+{room_list}"
    for m in re.finditer(neg, t):
        forbidden.update(rooms_in(m))
        negated_spans.append(m.span())

    required = []
    for m in re.finditer(r"\bo(\d+)\b", t):
        required.append((m.start(), "object", f"o{m.group(1)}"))
    via = rf"(?:đi\s+qua|ghé\s+qua|ghé|qua)\s+{room_list}"
    for m in re.finditer(via, t):
        if any(s <= m.start() < e for s, e in negated_spans):
            continue
        for rid in rooms_in(m):
            if rid not in forbidden:
                required.append((m.start(), "room", rid))
    required.sort()
    return required, forbidden


def _goal_position(goal, kind, ident):
    if kind == "object":
        m = re.search(rf"\(\s*(?:visited-object|at-object|holding)\s+{ident}\b", goal)
        if m is None:
            m = re.search(rf"(?:visited-object|at-object|holding)\s+{ident}\b", goal)
    elif kind == "place":
        m = re.search(rf"\(\s*(?:visited-place|at-place|at-poi)\s+{ident}\b", goal)
    else:
        m = re.search(rf"\(\s*(?:visited-region|in-region|explored-region)\s+{ident}\b", goal)
    return m.start() if m else None


def _goal_text(args):
    for name in GOAL_ARG_NAMES:
        if name in args:
            return str(args[name]).lower()
    return json.dumps(args).lower()


def _item_field(item, key):
    if isinstance(item, dict):
        return item.get(key)
    return getattr(item, key, None)


def _extract_gemini_output(item):
    raw = _item_field(item, "output")
    if raw is None:
        resp = _item_field(item, "response")
        if isinstance(resp, dict):
            raw = resp.get("result")
        elif resp is not None:
            raw = resp
    return "" if raw is None else str(raw)


def collect_context(history):
    """
    Duyệt lịch sử hội thoại (hỗ trợ cả định dạng OpenAI và Gemini), trả về:
    - danh sách các câu lệnh người dùng,
    - danh sách các kết quả find_objects từ sau lần gửi goal thành công gần nhất,
    - tập các goal đã bị từ chối.
    """
    call_names, call_goals = {}, {}
    pending_gemini_goals = []
    user_texts, finds, rejected = [], [], set()
    for item in history:
        role = _item_field(item, "role")
        content = _item_field(item, "content")
        item_type = _item_field(item, "type")
        if role == "user" and isinstance(content, str) and not content.startswith(TOOL_OUTPUT_PREFIX):
            user_texts.append(content)
            continue
        if item_type == "function_call":
            call_id = _item_field(item, "call_id")
            call_names[call_id] = _item_field(item, "name")
            try:
                call_goals[call_id] = _goal_text(json.loads(_item_field(item, "arguments") or "{}"))
            except (TypeError, ValueError):
                call_goals[call_id] = ""
            continue
        if item_type == "function_call_output":
            call_id = _item_field(item, "call_id")
            name, output = call_names.get(call_id), str(_item_field(item, "output") or "")
            if name == "find_objects":
                try:
                    parsed = json.loads(output)
                    if isinstance(parsed, dict):
                        finds.append(parsed)
                except ValueError:
                    pass
            elif name in GOAL_TOOLS:
                if output.startswith(REJECT_MARKER):
                    rejected.add(call_goals.get(call_id, ""))
                else:
                    # goal đã gửi: các câu lệnh và kết quả tìm kiếm trước đó đã được dùng xong
                    user_texts, finds, rejected = [], [], set()
                    pending_gemini_goals.clear()
            continue
        if item_type == "gemini_function_call":
            gname = _item_field(item, "name")
            gargs = _item_field(item, "args") or {}
            if gname in GOAL_TOOLS:
                try:
                    pending_gemini_goals.append(_goal_text(gargs if isinstance(gargs, dict) else {}))
                except Exception:
                    pending_gemini_goals.append("")
            continue
        if item_type == "gemini_function_response":
            gname = _item_field(item, "name")
            output = _extract_gemini_output(item)
            if gname == "find_objects":
                try:
                    parsed = json.loads(output)
                    if isinstance(parsed, dict):
                        finds.append(parsed)
                except ValueError:
                    pass
            elif gname in GOAL_TOOLS:
                gtext = pending_gemini_goals.pop(0) if pending_gemini_goals else ""
                if output.startswith(REJECT_MARKER):
                    if gtext:
                        rejected.add(gtext)
                else:
                    user_texts, finds, rejected = [], [], set()
                    pending_gemini_goals.clear()
    return user_texts, finds, rejected


def check_goal(history, tool_name, args, pending_find=None):
    """Trả về None nếu goal hợp lệ, ngược lại là thông báo lỗi gửi lại cho tác tử."""
    if tool_name not in GOAL_TOOLS:
        return None
    try:
        user_texts, finds, rejected = collect_context(history)
        if pending_find is not None:
            if isinstance(pending_find, list):
                finds.extend(f for f in pending_find if isinstance(f, dict))
            elif isinstance(pending_find, dict):
                finds.append(pending_find)
        goal = _goal_text(args)
        if goal in rejected:
            logger.info("goal_guard: identical goal re-sent after rejection; letting it through")
            return None
        problems = _problems(goal, " \n".join(user_texts), finds)
    except Exception as ex:
        logger.warning(f"goal_guard: check skipped ({ex})")
        return None
    if not problems:
        return None
    msg = f"{REJECT_MARKER}: the goal was NOT sent. " + " ".join(problems) + (
        " Fix the goal and call the tool again (no need to ask the user for confirmation again)."
    )
    logger.info(f"goal_guard: {msg}")
    return msg


def _problems(goal, instruction, finds):
    problems = []
    required, forbidden = parse_instruction(instruction)
    explicit_object_ids = {ident for _, kind, ident in required if kind == "object"}

    seen = set()
    for _, kind, ident in required:
        if (kind, ident) in seen:
            continue
        seen.add((kind, ident))
        if _goal_position(goal, kind, ident) is None:
            if kind == "object":
                problems.append(
                    f"The user named object {ident.upper()}, so the goal must contain (visited-object {ident}); "
                    "going only to its room is not enough."
                )
            else:
                problems.append(
                    f"The user asked to pass through {ident.upper()}, so the goal must contain (visited-region {ident}) "
                    "before the final destination."
                )

    present = []
    for _, kind, ident in required:
        pos = _goal_position(goal, kind, ident)
        if pos is not None and ident not in [i for _, i in present]:
            present.append((pos, ident))
    if len(present) > 1 and [i for _, i in sorted(present)] != [i for _, i in present]:
        problems.append(
            "The goal lists the targets in a different order from the instruction; keep the order "
            + " -> ".join(i.upper() for _, i in present) + "."
        )

    for rid in sorted(forbidden):
        if _goal_position(goal, "room", rid) is not None:
            problems.append(f"{rid.upper()} is forbidden by the user and must not appear in the goal.")

    if isinstance(finds, dict):
        finds_list = [finds]
    elif isinstance(finds, list):
        finds_list = [f for f in finds if isinstance(f, dict)]
    else:
        finds_list = []

    if finds_list:
        goal_objects = re.findall(r"\b(?:visited-object|at-object|holding)\s+(o\d+)\b", goal)
        has_object = len(goal_objects) > 0
        last_find = finds_list[-1]

        # Kiểm tra từng ID vật thể trong goal xem có khớp kết quả find_objects tương ứng không
        for oid in goal_objects:
            matched_find = None
            for f in reversed(finds_list):
                target_id = (f.get("target") or {}).get("id", "").lower()
                cand_ids = {c.get("id", "").lower() for c in f.get("candidates", [])}
                if oid == target_id or oid in cand_ids:
                    matched_find = f
                    break
            if matched_find is not None:
                res = matched_find.get("resolution")
                if res in ("multiple_rooms", "multiple_unknown_room"):
                    problems.append(
                        matched_find.get("instruction")
                        or "Ambiguous find_objects result across rooms; clarify with the user first."
                    )
                elif res in ("unique", "multiple_same_room"):
                    target_id = (matched_find.get("target") or {}).get("id", "").lower()
                    if target_id and oid != target_id and oid not in explicit_object_ids:
                        problems.append(
                            f"find_objects resolved the nearest target to {target_id.upper()}; "
                            f"use (visited-object {target_id}) instead of {oid.upper()}."
                        )

        # Kiểm tra kết quả find_objects mới nhất (hoặc khi goal chưa có object nào)
        last_res = last_find.get("resolution")
        if last_res in ("unique", "multiple_same_room"):
            target = (last_find.get("target") or {}).get("id", "").lower()
            ids = {c.get("id", "").lower() for c in last_find.get("candidates", [])}
            if target and not any(_goal_position(goal, "object", i) is not None for i in ids | {target}):
                problems.append(
                    f"find_objects resolved the target to {target.upper()}; the goal must contain (visited-object {target})."
                )
        elif last_res in ("multiple_rooms", "multiple_unknown_room") and not has_object:
            problems.append(
                "The last find_objects result was ambiguous across rooms. Call find_objects again with the "
                "room the user chose (room=...), or clarify with the user first."
            )
    return problems
