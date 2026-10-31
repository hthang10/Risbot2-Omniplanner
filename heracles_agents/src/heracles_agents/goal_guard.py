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
        m = re.search(rf"visited-object\s+{ident}\b", goal)
    else:
        m = re.search(rf"\((?:visited-region|in-region)\s+{ident}\b", goal)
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


def collect_context(history):
    """
    Duyệt lịch sử hội thoại, trả về các câu lệnh người dùng, kết quả find_objects gần nhất và
    các goal đã bị từ chối, tất cả tính từ lần gửi goal thành công gần nhất.
    """
    call_names, call_goals = {}, {}
    user_texts, last_find, rejected = [], None, set()
    for item in history:
        role = _item_field(item, "role")
        content = _item_field(item, "content")
        if role == "user" and isinstance(content, str) and not content.startswith(TOOL_OUTPUT_PREFIX):
            user_texts.append(content)
            continue
        if _item_field(item, "type") == "function_call":
            call_id = _item_field(item, "call_id")
            call_names[call_id] = _item_field(item, "name")
            try:
                call_goals[call_id] = _goal_text(json.loads(_item_field(item, "arguments") or "{}"))
            except (TypeError, ValueError):
                call_goals[call_id] = ""
            continue
        if _item_field(item, "type") == "function_call_output":
            call_id = _item_field(item, "call_id")
            name, output = call_names.get(call_id), str(_item_field(item, "output") or "")
            if name == "find_objects":
                try:
                    last_find = json.loads(output)
                except ValueError:
                    pass
            elif name in GOAL_TOOLS:
                if output.startswith(REJECT_MARKER):
                    rejected.add(call_goals.get(call_id, ""))
                else:
                    # goal đã gửi: các câu lệnh và kết quả tìm kiếm trước đó đã được dùng xong
                    user_texts, last_find, rejected = [], None, set()
    return user_texts, last_find, rejected


def check_goal(history, tool_name, args, pending_find=None):
    """Trả về None nếu goal hợp lệ, ngược lại là thông báo lỗi gửi lại cho tác tử."""
    if tool_name not in GOAL_TOOLS:
        return None
    try:
        user_texts, last_find, rejected = collect_context(history)
        if pending_find is not None:
            last_find = pending_find
        goal = _goal_text(args)
        if goal in rejected:
            logger.info("goal_guard: identical goal re-sent after rejection; letting it through")
            return None
        problems = _problems(goal, " \n".join(user_texts), last_find)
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


def _problems(goal, instruction, last_find):
    problems = []
    required, forbidden = parse_instruction(instruction)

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

    if last_find:
        resolution = last_find.get("resolution")
        has_object = re.search(r"visited-object\s+o\d+", goal) is not None
        if resolution in ("unique", "multiple_same_room"):
            target = (last_find.get("target") or {}).get("id", "").lower()
            ids = {c.get("id", "").lower() for c in last_find.get("candidates", [])}
            if target and not any(_goal_position(goal, "object", i) is not None for i in ids | {target}):
                problems.append(
                    f"find_objects resolved the target to {target.upper()}; the goal must contain (visited-object {target})."
                )
        elif resolution == "multiple_rooms" and not has_object:
            problems.append(
                "The last find_objects result was ambiguous across rooms. Call find_objects again with the "
                "room the user chose (room=...), then use (visited-object <id>) from its result."
            )
    return problems
