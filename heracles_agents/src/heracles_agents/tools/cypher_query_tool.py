import re

from heracles.query_interface import Neo4jWrapper

from heracles_agents.dsg_interfaces import HeraclesDsgInterface
from heracles_agents.tool_interface import FunctionParameter, ToolDescription
from heracles_agents.tool_registry import ToolRegistry, register_tool


_SYMBOL_LITERAL = re.compile(r"(nodeSymbol\s*(?:=|:)\s*)(['\"])([A-Za-z]\d+)\2")
_SYMBOL_LIST = re.compile(r"(nodeSymbol\s+IN\s*)\[([^\]]*)\]", re.IGNORECASE)


def normalize_node_symbols(cypher_string):
    """
    nodeSymbol trong cơ sở dữ liệu luôn viết hoa (R3, O59, P1396) nhưng tác tử thường dùng chữ
    thường như trong PDDL; viết hoa các hằng so sánh với nodeSymbol để truy vấn không trả về rỗng.
    """
    s = _SYMBOL_LITERAL.sub(lambda m: m.group(1) + m.group(2) + m.group(3).upper() + m.group(2), cypher_string)
    return _SYMBOL_LIST.sub(
        lambda m: m.group(1) + "[" + re.sub(r"(['\"])([A-Za-z]\d+)\1", lambda q: q.group(1) + q.group(2).upper() + q.group(1), m.group(2)) + "]",
        s,
    )


def query_db(cypher_string, dsgdb_conf: HeraclesDsgInterface = None):
    if dsgdb_conf is None:
        raise ValueError(
            "query_db called with dsgdb_conf=None. Did you forget to bind the config to the tool?"
        )
    with Neo4jWrapper(
        dsgdb_conf.uri,
        (
            dsgdb_conf.username.get_secret_value(),
            dsgdb_conf.password.get_secret_value(),
        ),
        atomic_queries=True,
        print_profiles=False,
    ) as db:
        if dsgdb_conf.n_object_verification is not None:
            v = db.query("MATCH (n: Object) RETURN COUNT(*) as count")
            count = v[0]["count"]
            assert count == dsgdb_conf.n_object_verification, (
                f"Connected database has {count} objects ({dsgdb_conf.n_object_verification} expected)"
            )
        try:
            query_result = str(db.query(normalize_node_symbols(cypher_string)))
            return query_result
        except Exception as ex:
            print(ex)
            query_result = str(ex)
            return query_result


# TODO: we need to warp the query_db in another function that takes only the cypher string, and not the dsgdb_conf
# Probably need to have the experiment runner automatically insert the experiment description into the tool call?
cypher_tool = ToolDescription(
    name="run_cypher_query",
    description="An interface for running Cypher queries on a Neo4j database containing a 3D Scene Graph.",
    parameters=[
        FunctionParameter("cypher_string", str, "Your Cypher query"),
    ],
    function=query_db,
)

register_tool(cypher_tool)
print("Registered tools: ")
print(ToolRegistry.registered_tool_summary())
