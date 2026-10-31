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


def _default_dsgdb_conf():
    import os

    return HeraclesDsgInterface(
        uri=os.getenv("HERACLES_NEO4J_URI", "neo4j://127.0.0.1:7687"),
        dsg_interface_type="heracles",
        HERACLES_NEO4J_USERNAME=os.getenv("HERACLES_NEO4J_USERNAME", "neo4j"),
        HERACLES_NEO4J_PASSWORD=os.getenv("HERACLES_NEO4J_PASSWORD", "neo4j_pw"),
    )


def _resolve_rooms(db, room_q):
    """
    Ánh xạ tên phòng sang mã phòng. Ưu tiên trùng khớp hoàn toàn với mã hoặc bí danh; chỉ khi
    không có mới dùng bí danh chứa chuỗi (ví dụ "phòng khách" khớp hoàn toàn R1, còn R4 có bí danh
    "hành lang phòng khách" chỉ khớp một phần).
    """
    records, _, _ = db.driver.execute_query(
        "MATCH (r:Room) RETURN toLower(r.nodeSymbol) AS id, [a IN coalesce(r.semantic_aliases, []) | toLower(a)] AS aliases",
        database_=db.db_name,
    )
    rooms = [r.data() for r in records]
    exact = [r["id"] for r in rooms if room_q == r["id"] or room_q in r["aliases"]]
    if exact:
        return exact
    return [r["id"] for r in rooms if any(room_q in a for a in r["aliases"])]


def find_objects(
    query: str,
    room: Optional[str] = None,
    material: Optional[str] = None,
    dsgdb_conf: HeraclesDsgInterface = None,
    robot_name: str = robot_profile.ROBOT_NAME,
) -> str:
    """
    Tìm vật thể theo lớp/tên gọi, có thể lọc theo phòng và chất liệu, rồi phân loại kết quả
    để tác tử quyết định thực thi, hỏi lại hay từ chối.

    So khớp không phân biệt chữ hoa/thường trên class, detailed_class, name, nodeSymbol và
    semantic_aliases. `room` nhận mã phòng (R2) hoặc tên gọi trong semantic_aliases của phòng
    (ví dụ "phòng khách"). Ứng viên được sắp theo khoảng cách thẳng tới robot (TF).
    """
    if dsgdb_conf is None:
        dsgdb_conf = _default_dsgdb_conf()

    q = (query or "").strip().lower()
    room_q = (room or "").strip().lower()
    material_q = (material or "").strip().lower()
    if not q:
        return json.dumps({"error": "query must not be empty"}, ensure_ascii=False)

    # OPTIONAL MATCH: DSG dựng bằng Hydra trên RISBot2 có thể không có tầng phòng; khi đó vẫn
    # tìm được vật thể (room = null), chỉ không lọc được theo phòng.
    cypher = """
    MATCH (o:Object)
    OPTIONAL MATCH (r:Room)-[:CONTAINS*1..3]->(o)
    WITH DISTINCT r, o
    WHERE (toLower(o.class) = $q OR toLower(coalesce(o.detailed_class, '')) = $q
           OR toLower(o.nodeSymbol) = $q OR toLower(coalesce(o.name, '')) CONTAINS $q
           OR ANY(a IN coalesce(o.semantic_aliases, []) WHERE toLower(a) CONTAINS $q))
      AND (size($rooms) = 0 OR toLower(r.nodeSymbol) IN $rooms)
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
        rooms = _resolve_rooms(db, room_q) if room_q else []
        if room_q and not rooms:
            return json.dumps({"query": query, "room_filter": room, "resolution": "none",
                               "instruction": f"No room matches '{room}'. Ask the user which room they mean."},
                              ensure_ascii=False, indent=2)
        # Neo4jWrapper.query không nhận tham số; dùng driver trực tiếp để không nối chuỗi vào truy vấn
        records, _, _ = db.driver.execute_query(
            cypher,
            parameters_={"q": q, "rooms": rooms, "material": material_q},
            database_=db.db_name,
        )
        rows = [r.data() for r in records]

    pose = _get_live_tf_pose(robot_name=robot_name, timeout_sec=0.4, max_retries=3)
    candidates = []
    for row in rows:
        has_xy = row["x"] is not None and row["y"] is not None
        dist = math.hypot(row["x"] - pose[0], row["y"] - pose[1]) if pose and has_xy else None
        candidates.append({
            "id": row["id"].lower(),
            "class": row["class"],
            "room": (row["room"] or "").lower(),
            "material": row["material"],
            "distance_to_robot_m": round(dist, 1) if dist is not None else None,
        })
    candidates.sort(key=lambda c: (c["distance_to_robot_m"] is None, c["distance_to_robot_m"] or 0.0))

    by_room = {}
    for c in candidates:
        if c["room"]:
            by_room[c["room"]] = by_room.get(c["room"], 0) + 1
    unknown_room = any(not c["room"] for c in candidates)

    result = {
        "query": query,
        "room_filter": room,
        "room_filter_resolved_to": [r.upper() for r in rooms],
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
    elif unknown_room:
        result["resolution"] = "multiple_unknown_room"
        result["instruction"] = (
            "Ambiguous and the scene graph does not give the room of every candidate: do not move. "
            "List the candidates (ID and distance to the robot) and ask the user which one they mean."
        )
    elif len(by_room) > 1:
        rooms = ", ".join(f"{r.upper()} ({n})" for r, n in result["count_by_room"].items())
        result["resolution"] = "multiple_rooms"
        result["instruction"] = (
            f"Ambiguous: do not move and do not list object IDs. Ask the user which room they mean: {rooms}."
        )
    else:
        result["resolution"] = "multiple_same_room"
        result["target"] = candidates[0]
        result["instruction"] = (
            f"All candidates are in {candidates[0]['room'].upper()}. Go to the nearest one with the goal "
            f"(visited-object {candidates[0]['id']}) and tell the user which one you chose."
        )
    result["candidates"] = candidates[:MAX_LISTED]
    return json.dumps(result, ensure_ascii=False, indent=2)


object_search_tool = ToolDescription(
    name="find_objects",
    description=(
        "Find objects in the 3D scene graph by category or name, optionally filtered by room and material, "
        "and get a disambiguation decision (resolution = unique / none / multiple_rooms / multiple_same_room) "
        "with an instruction to follow. Use it whenever the user refers to an object by category or description "
        "instead of an exact ID. Matching is case-insensitive."
    ),
    parameters=[
        FunctionParameter("query", str, "Object category from the label space (e.g. 'seating', 'trash', 'sign') or an object name/ID."),
        FunctionParameter("room", str, "Optional room filter: a room ID like 'R2' or a room name like 'phòng khách' / 'lounge'."),
        FunctionParameter("material", str, "Optional material filter, e.g. 'metal', 'plastic', 'wood'."),
    ],
    function=find_objects,
)

register_tool(object_search_tool)
