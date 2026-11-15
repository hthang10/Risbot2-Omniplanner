import ast
import os

from heracles_agents import robot_profile
from heracles_agents.tool_interface import FunctionParameter, ToolDescription
from heracles_agents.tool_registry import ToolRegistry, register_tool

ROBOT = robot_profile.ROBOT_NAME


def send_pddl(pddl_goal_string, robot_name: str = None, planner_topic: str = None):
    robot_name = robot_profile.resolve_robot_name(robot_name)
    if planner_topic is None:
        raise ValueError("send_pddl called with planner_topic missing")

    cmd = f"""
    ros2 topic pub {planner_topic} omniplanner_msgs/msg/PddlGoalMsg "{{robot_id: '{robot_name}', pddl_goal: '{pddl_goal_string}'}}" -1
    """
    print("cmd: ", cmd)
    os.system(cmd)
    return f"Sent goal {pddl_goal_string} to robot {robot_name} on {planner_topic}"


pddl_tool = ToolDescription(
    name="send_pddl_goal",
    description=f"An interface for sending a single PDDL goal to the robot '{ROBOT}'. Use this (or send_multirobot_pddl_goal) for single-step commands once targets are resolved; for multi-step ordered commands, use execute_sequential_pddl_plan.",
    parameters=[
        FunctionParameter("pddl_goal_string", str, f"A PDDL goal to send to robot {ROBOT}."),
    ],
    function=send_pddl,
)

register_tool(pddl_tool)
print("Registered tools: ")
print(ToolRegistry.registered_tool_summary())


def send_multirobot_pddl(robot_name_to_pddl_goal, planner_topic: str = None):
    if planner_topic is None:
        planner_topic = robot_profile.PLANNER_TOPIC
    robot_name_to_pddl_goal_dict = ast.literal_eval(robot_name_to_pddl_goal)
    msg_string = "{single_robot_goals: ["
    for robot_name, goal in robot_name_to_pddl_goal_dict.items():
        robot_name = robot_profile.resolve_robot_name(robot_name)
        g = f"{{robot_id: {robot_name}, pddl_goal: {goal}}}, "
        msg_string += g
    msg_string = msg_string[:-1] + "]}"
    cmd = f"""
    ros2 topic pub {planner_topic} omniplanner_msgs/msg/PddlGoalMsgList "{msg_string}" -1
    """
    print("cmd: ", cmd)
    os.system(cmd)
    return f"Sent goal {cmd} on {planner_topic}"


mr_pddl_tool = ToolDescription(
    name="send_multirobot_pddl_goal",
    description=f"An interface for sending a single-step PDDL goal to the robot '{ROBOT}'. Dispatch immediately once targets are resolved via find_objects ('unique' or 'multiple_same_room'). For multi-step ordered plans (e.g. go to A then go to B), use execute_sequential_pddl_plan instead. The dictionary format is: {{'{ROBOT}': '<pddl_goal>'}}.",
    parameters=[
        FunctionParameter(
            "robot_name_to_pddl_goal",
            str,
            f"A string representing a Python dictionary mapping from robot name ('{ROBOT}') to PDDL goal.",
        ),
    ],
    function=send_multirobot_pddl,
)

register_tool(mr_pddl_tool)
print("Registered tools: ")
print(ToolRegistry.registered_tool_summary())
