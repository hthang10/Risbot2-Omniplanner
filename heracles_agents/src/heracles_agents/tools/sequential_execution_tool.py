import json
import logging
from typing import Any, List, Union

from heracles_agents import robot_profile
from heracles_agents.dsg_interfaces import HeraclesDsgInterface
from heracles_agents.sequential_coordinator import SequentialPddlCoordinator
from heracles_agents.tool_interface import FunctionParameter, ToolDescription
from heracles_agents.tool_registry import ToolRegistry, register_tool

logger = logging.getLogger(__name__)

_COORDINATOR = None


def get_coordinator(
    robot_name: str = robot_profile.ROBOT_NAME,
    planner_topic: str = robot_profile.PLANNER_TOPIC,
    dsgdb_conf: HeraclesDsgInterface = None,
) -> SequentialPddlCoordinator:
    global _COORDINATOR
    if _COORDINATOR is None:
        _COORDINATOR = SequentialPddlCoordinator(
            robot_name=robot_name,
            planner_topic=planner_topic,
            dsgdb_conf=dsgdb_conf,
        )
    else:
        _COORDINATOR.robot_name = robot_profile.resolve_robot_name(robot_name)
        if planner_topic:
            _COORDINATOR.planner_topic = planner_topic
        if dsgdb_conf:
            _COORDINATOR.dsgdb_conf = dsgdb_conf
    return _COORDINATOR


def execute_sequential_pddl_plan(
    pddl_goal_sequence: str,
    robot_name: str = robot_profile.ROBOT_NAME,
    planner_topic: str = robot_profile.PLANNER_TOPIC,
    dsgdb_conf: HeraclesDsgInterface = None,
    timeout_per_step: float = robot_profile.STEP_TIMEOUT_S,
) -> str:
    """
    Thực thi chuỗi PDDL goal tuần tự theo vòng lặp Agent Loop.
    Chia nhỏ các mục tiêu phức hợp (chứa and) thành từng chặng, đo đạc vị trí robot thực tế trước mỗi chặng,
    và ép Fast Downward giải từng bước để đảm bảo 100% thứ tự thực hiện.
    """
    robot_name = robot_profile.resolve_robot_name(robot_name)

    coordinator = get_coordinator(
        robot_name=robot_name,
        planner_topic=planner_topic,
        dsgdb_conf=dsgdb_conf,
    )

    try:
        summary = coordinator.execute_sequence(
            pddl_goal_input=pddl_goal_sequence,
            timeout_per_step=timeout_per_step,
        )
        return json.dumps(summary, ensure_ascii=False, indent=2)
    except Exception as ex:
        logger.error(f"Error executing sequential plan: {ex}")
        return json.dumps({"success": False, "error": str(ex)}, ensure_ascii=False, indent=2)


sequential_execution_tool = ToolDescription(
    name="execute_sequential_pddl_plan",
    description="Execute a multi-step sequential PDDL goal by decomposing it into individual sub-goals and running each in a sequential Agent Loop. Use this tool when the user specifies an ordered sequence of tasks (e.g., 'first go to X, then go to Y', 'inspect A then head to B') to guarantee strict order and update the robot's real-time position between steps.",
    parameters=[
        FunctionParameter(
            "pddl_goal_sequence",
            str,
            "A sequential PDDL goal string, e.g. '(and (visited-region r3) (in-region r5))' or '(and (visited-object o8) (in-region r1))'.",
        ),
        FunctionParameter(
            "robot_name",
            str,
            f"The name of the robot (default: '{robot_profile.ROBOT_NAME}').",
        ),
    ],
    function=execute_sequential_pddl_plan,
)

register_tool(sequential_execution_tool)
