import json
import logging
import math
from typing import Optional

from heracles.query_interface import Neo4jWrapper
from heracles_agents import robot_profile
from heracles_agents.dsg_interfaces import HeraclesDsgInterface
from heracles_agents.tool_interface import FunctionParameter, ToolDescription
from heracles_agents.tool_registry import register_tool
from heracles_agents.tools.robot_location_tool import _get_live_tf_pose

logger = logging.getLogger(__name__)

MAX_LISTED = 10

# Ánh xạ từ khóa tiếng Việt (phổ biến trên RISBot2 / chat) sang nhãn class tiếng Anh trong DSG/label space.
_VI_CLASS_ALIASES = {
    "cửa": ["door"],
    "cánh cửa": ["door"],
    "cửa ra vào": ["door"],
    "hộp": ["box"],
    "thùng": ["box", "trash"],
    "thùng hàng": ["box"],
    "hộp giấy": ["box"],
    "thùng carton": ["box"],
    "ghế": ["seating", "chair", "sofa", "couch"],
    "chỗ ngồi": ["seating", "chair"],
    "ghế ngồi": ["seating", "chair"],
    "ghế bành": ["seating", "sofa", "couch"],
    "thùng rác": ["trash", "trash bin", "trash can", "bin"],
    "sọt rác": ["trash", "trash bin", "trash can", "bin"],
    "rác": ["trash"],
    "tủ": ["storage", "cabinet", "shelf"],
    "kệ": ["storage", "shelf"],
    "giá": ["storage", "shelf"],
    "bàn": ["table", "desk"],
    "đèn": ["light", "lamp"],
    "bóng đèn": ["light"],
    "giường": ["bed"],
    "cửa sổ": ["window"],
    "túi": ["bag", "backpack"],
    "balo": ["bag", "backpack"],
    "giỏ": ["basket"],
    "đồ ăn": ["food"],
    "thức ăn": ["food"],
    "xe đạp": ["bicycle"],
    "biển báo": ["sign"],
    "bảng": ["sign", "board"],
    "quần áo": ["clothes"],
    "thiết bị": ["appliance"],
    "cây": ["tree", "potted plant", "plant"],
    "chậu cây": ["potted plant", "plant", "tree"],
    "hoa": ["flower"],
    "đồng hồ": ["clock"],
    "tivi": ["tv", "monitor"],
    "màn hình": ["tv", "monitor"],
    "tủ lạnh": ["refrigerator", "fridge"],
}

_GENERIC_SINGLE_ROOM_TERMS = {"room", "phòng", "phong", "single_room", "current", "hiện tại"}


def _expand_query_terms(q: str) -> list[str]:
    """Mở rộng từ khóa tìm kiếm tiếng Việt/Anh thành danh sách các từ khóa ứng viên (chữ thường)."""
    q_norm = " ".join((q or "").strip().lower().split())
    if not q_norm:
        return []
    terms = [q_norm]
    variants = [q_norm]
    for prefix in ("cái ", "chiếc ", "những ", "các "):
        if q_norm.startswith(prefix):
            stripped = q_norm[len(prefix):].strip()
            if stripped:
                variants.append(stripped)
                terms.append(stripped)
    for v in variants:
        if v in _VI_CLASS_ALIASES:
            terms.extend(_VI_CLASS_ALIASES[v])
    # Giữ thứ tự, loại trùng
    seen = set()
    unique_terms = []
    for t in terms:
        if t and t not in seen:
            seen.add(t)
            unique_terms.append(t)
    return unique_terms


def _exec_cypher(db, cypher: str, parameters: Optional[dict] = None) -> list[dict]:
    """Thực thi Cypher an toàn qua Neo4j driver (ưu tiên execute_query có tham số)."""
    if hasattr(db, "driver") and db.driver is not None:
        records, _, _ = db.driver.execute_query(
            cypher,
            parameters_=parameters or {},
            database_=getattr(db, "db_name", None),
        )
        return [r.data() for r in records]
    return db.submit_query(cypher)


def _default_dsgdb_conf():
    import os

    return HeraclesDsgInterface(
        uri=os.getenv("HERACLES_NEO4J_URI", "neo4j://127.0.0.1:7687"),
        dsg_interface_type="heracles",
        HERACLES_NEO4J_USERNAME=os.getenv("HERACLES_NEO4J_USERNAME", "neo4j"),
        HERACLES_NEO4J_PASSWORD=os.getenv("HERACLES_NEO4J_PASSWORD", "neo4j_pw"),
    )


def _resolve_rooms(db, room_q: str, all_rooms: Optional[list[dict]] = None) -> list[str]:
    """
    Ánh xạ tên phòng sang mã phòng. Ưu tiên trùng khớp hoàn toàn với mã hoặc bí danh; chỉ khi
    không có mới dùng bí danh chứa chuỗi (ví dụ "phòng khách" khớp hoàn toàn R1, còn R4 có bí danh
    "hành lang phòng khách" chỉ khớp một phần).
    """
    if all_rooms is None:
        all_rooms = _exec_cypher(
            db,
            "MATCH (r:Room) RETURN toLower(r.nodeSymbol) AS id, [a IN coalesce(r.semantic_aliases, []) | toLower(a)] AS aliases",
        )
    exact = [r["id"] for r in all_rooms if room_q == r["id"] or room_q in (r.get("aliases") or [])]
    if exact:
        return exact
    return [r["id"] for r in all_rooms if any(room_q in a for a in (r.get("aliases") or []))]


def _sort_key_for_candidate(c: dict):
    oid = c["id"]
    num = int(oid[1:]) if oid.startswith("o") and oid[1:].isdigit() else float("inf")
    return (c["distance_to_robot_m"] is None, c["distance_to_robot_m"] or 0.0, num, oid)


def find_objects(
    query: str,
    room: Optional[str] = None,
    material: Optional[str] = None,
    dsgdb_conf: HeraclesDsgInterface = None,
    robot_name: str = robot_profile.ROBOT_NAME,
) -> str:
    """
    Tìm vật thể theo lớp/tên gọi (hỗ trợ cả tiếng Anh và tiếng Việt), có thể lọc theo phòng
    và chất liệu, rồi phân loại kết quả để tác tử quyết định thực thi, hỏi lại hay từ chối.

    Hoạt động tự động cho cả môi trường 1 phòng (0 hoặc 1 node :Room trong DSG) và môi trường
    nhiều phòng (>= 2 node :Room). Ứng viên được sắp theo khoảng cách thẳng tới robot (TF).
    """
    if dsgdb_conf is None:
        dsgdb_conf = _default_dsgdb_conf()

    q = (query or "").strip().lower()
    room_q = (room or "").strip().lower()
    material_q = (material or "").strip().lower()
    if not q:
        return json.dumps({"error": "query must not be empty"}, ensure_ascii=False)

    terms = _expand_query_terms(q)

    # OPTIONAL MATCH: DSG có thể có 0, 1 hoặc nhiều node :Room; vật thể vẫn được tìm thấy dù
    # không có cạnh CONTAINS từ :Room.
    cypher = """
    MATCH (o:Object)
    OPTIONAL MATCH (r:Room)-[:CONTAINS*1..3]->(o)
    WITH DISTINCT r, o
    WHERE ANY(t IN $terms WHERE
              toLower(o.class) = t OR toLower(coalesce(o.detailed_class, '')) = t
              OR toLower(o.nodeSymbol) = t OR toLower(coalesce(o.name, '')) CONTAINS t
              OR ANY(a IN coalesce(o.semantic_aliases, []) WHERE toLower(a) CONTAINS t))
      AND (size($rooms) = 0 OR toLower(r.nodeSymbol) IN $rooms OR ($total_rooms = 1 AND r IS NULL))
      AND ($material = '' OR toLower(coalesce(o.material, '')) CONTAINS $material)
    RETURN o.nodeSymbol AS id, o.class AS class, o.material AS material,
           r.nodeSymbol AS room, o.center.x AS x, o.center.y AS y
    """
    with Neo4jWrapper(
        dsgdb_conf.uri,
        (dsgdb_conf.username.get_secret_value(), dsgdb_conf.password.get_secret_value()),
        atomic_queries=True,
        print_profiles=False,
    ) as db:
        all_rooms = _exec_cypher(
            db,
            "MATCH (r:Room) RETURN toLower(r.nodeSymbol) AS id, "
            "[a IN coalesce(r.semantic_aliases, []) | toLower(a)] AS aliases, "
            "r.center.x AS rx, r.center.y AS ry",
        )
        total_rooms = len(all_rooms)

        if not room_q:
            rooms = []
        elif total_rooms == 0:
            # Bản đồ 1 phòng không có tầng :Room -> bỏ qua filter phòng thay vì báo "No room matches"
            rooms = []
        else:
            rooms = _resolve_rooms(db, room_q, all_rooms=all_rooms)
            if not rooms and total_rooms == 1 and room_q in _GENERIC_SINGLE_ROOM_TERMS:
                rooms = [all_rooms[0]["id"]]
            if not rooms:
                return json.dumps(
                    {
                        "query": query,
                        "room_filter": room,
                        "room_count": total_rooms,
                        "resolution": "none",
                        "instruction": f"No room matches '{room}'. Ask the user which room they mean.",
                    },
                    ensure_ascii=False,
                    indent=2,
                )

        rows = _exec_cypher(
            db,
            cypher,
            parameters={"terms": terms, "rooms": rooms, "material": material_q, "total_rooms": total_rooms},
        )

    pose = _get_live_tf_pose(robot_name=robot_name, timeout_sec=0.4, max_retries=3)
    candidates = []
    seen_ids = set()
    for row in rows:
        oid = (row["id"] or "").lower()
        if not oid or oid in seen_ids:
            continue
        seen_ids.add(oid)
        has_xy = row.get("x") is not None and row.get("y") is not None
        dist = math.hypot(row["x"] - pose[0], row["y"] - pose[1]) if pose and has_xy else None
        inferred_room = (row.get("room") or "").lower()
        # Nếu có đúng 1 phòng và bản đồ dùng cạnh CONTAINS chưa đầy đủ, vẫn giữ thông tin phòng đó
        # nếu object chưa nối CONTAINS, trừ khi total_rooms > 1 cần phân biệt rõ.
        if not inferred_room and total_rooms > 1 and has_xy:
            rooms_with_center = [r for r in all_rooms if r.get("rx") is not None and r.get("ry") is not None]
            if rooms_with_center:
                nearest_r = min(
                    rooms_with_center,
                    key=lambda r: math.hypot(row["x"] - r["rx"], row["y"] - r["ry"]),
                )
                inferred_room = nearest_r["id"]

        candidates.append({
            "id": oid,
            "class": row.get("class"),
            "room": inferred_room,
            "material": row.get("material"),
            "distance_to_robot_m": round(dist, 1) if dist is not None else None,
        })
    candidates.sort(key=_sort_key_for_candidate)

    by_room = {}
    for c in candidates:
        if c["room"]:
            by_room[c["room"]] = by_room.get(c["room"], 0) + 1
    unknown_room = any(not c["room"] for c in candidates)

    result = {
        "query": query,
        "room_filter": room,
        "room_filter_resolved_to": [r.upper() for r in rooms],
        "room_count": total_rooms,
        "material_filter": material,
        "count": len(candidates),
        "count_by_room": dict(sorted(by_room.items(), key=lambda kv: -kv[1])),
    }
    if not candidates:
        result["resolution"] = "none"
        result["instruction"] = "No matching object. Tell the user it does not exist; do not move."
    elif len(candidates) == 1:
        result["resolution"] = "unique"
        result["target"] = candidates[0]
        result["instruction"] = f"Navigate with the goal (visited-object {candidates[0]['id']})."
    elif total_rooms <= 1 or (len(by_room) == 1 and not unknown_room):
        result["resolution"] = "multiple_same_room"
        result["target"] = candidates[0]
        if candidates[0]["room"]:
            result["instruction"] = (
                f"All candidates are in {candidates[0]['room'].upper()}. Go to the nearest one with the goal "
                f"(visited-object {candidates[0]['id']}) and tell the user which one you chose."
            )
        else:
            result["instruction"] = (
                f"Single-room environment: all candidates are in the same space. Go to the nearest one with the goal "
                f"(visited-object {candidates[0]['id']}) and tell the user which one you chose."
            )
    elif len(by_room) > 1:
        rooms_str = ", ".join(f"{r.upper()} ({n})" for r, n in result["count_by_room"].items())
        result["resolution"] = "multiple_rooms"
        result["instruction"] = (
            f"Ambiguous: do not move and do not list object IDs. Ask the user which room they mean: {rooms_str}."
        )
    else:
        result["resolution"] = "multiple_unknown_room"
        result["instruction"] = (
            "Ambiguous and the scene graph does not give the room of every candidate: do not move. "
            "List the candidates (ID and distance to the robot) and ask the user which one they mean."
        )
    result["candidates"] = candidates[:MAX_LISTED]
    return json.dumps(result, ensure_ascii=False, indent=2)


object_search_tool = ToolDescription(
    name="find_objects",
    description=(
        "Find objects in the 3D scene graph by category or name (supports both English label-space names and common "
        "Vietnamese names like 'cái cửa', 'cái hộp', 'ghế', 'thùng rác'), optionally filtered by room and material. "
        "Works seamlessly in both single-room (0 or 1 :Room) and multi-room (>= 2 :Room) environments, and returns "
        "a disambiguation decision (resolution = unique / multiple_same_room / multiple_rooms / none) with an "
        "instruction to follow. When resolution is 'unique' or 'multiple_same_room', immediately use target.id for PDDL planning."
    ),
    parameters=[
        FunctionParameter("query", str, "Object category from the label space (e.g. 'door', 'box', 'seating', 'trash') or an object name/ID (Vietnamese or English)."),
        FunctionParameter("room", str, "Optional room filter: a room ID like 'R2' or a room name like 'phòng khách' / 'lounge'."),
        FunctionParameter("material", str, "Optional material filter, e.g. 'metal', 'plastic', 'wood'."),
    ],
    function=find_objects,
)

register_tool(object_search_tool)
