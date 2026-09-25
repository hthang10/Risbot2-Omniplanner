#!/usr/bin/env python3
"""Register the Gemini provider in the installed heracles_agents package.

This script patches the installed heracles_agents to:
1. Copy gemini provider files to the package directory
2. Add GeminiClientConfig to model_client_interfaces.py
3. Add gemini import to __init__.py
"""
import os
import shutil
import site
import sys


def find_package_dir():
    """Find the installed heracles_agents package directory."""
    try:
        import heracles_agents
        return os.path.dirname(heracles_agents.__file__)
    except ImportError:
        # Try common locations
        for path in site.getsitepackages() + [site.getusersitepackages()]:
            candidate = os.path.join(path, "heracles_agents")
            if os.path.isdir(candidate):
                return candidate
        raise RuntimeError("Could not find heracles_agents package directory")


def main():
    pkg_dir = find_package_dir()
    print(f"Found heracles_agents at: {pkg_dir}")

    # 1. Copy gemini provider to the package
    provider_src = "/gemini_provider"
    provider_dst = os.path.join(pkg_dir, "provider_integrations", "gemini")
    if os.path.exists(provider_dst):
        shutil.rmtree(provider_dst)
    shutil.copytree(provider_src, provider_dst)
    print(f"Copied gemini provider to: {provider_dst}")

    # 2. Patch model_client_interfaces.py to add GeminiClientConfig
    mci_path = os.path.join(pkg_dir, "model_client_interfaces.py")
    with open(mci_path, "r") as f:
        content = f.read()

    if "GeminiClientConfig" not in content:
        # Add import
        import_line = (
            "from heracles_agents.provider_integrations.gemini.gemini_client import (\n"
            "    GeminiClientConfig,\n"
            ")\n"
        )
        content = content.replace(
            "from heracles_agents.provider_integrations.openai.openai_client import (\n"
            "    OpenaiClientConfig,\n"
            ")\n",
            "from heracles_agents.provider_integrations.openai.openai_client import (\n"
            "    OpenaiClientConfig,\n"
            ")\n" + import_line,
        )

        # Add to Union type
        content = content.replace(
            "ModelInterfaceConfigType = Union[\n"
            "    OpenaiClientConfig, AnthropicClientConfig, OllamaClientConfig, BedrockClientConfig\n"
            "]",
            "ModelInterfaceConfigType = Union[\n"
            "    OpenaiClientConfig, AnthropicClientConfig, OllamaClientConfig, BedrockClientConfig, GeminiClientConfig\n"
            "]",
        )

        with open(mci_path, "w") as f:
            f.write(content)
        print(f"Patched {mci_path}")
    else:
        print(f"GeminiClientConfig already in {mci_path}")

    # 3. Patch __init__.py to import gemini integration
    init_path = os.path.join(pkg_dir, "__init__.py")
    with open(init_path, "r") as f:
        content = f.read()

    if "gemini" not in content:
        content = content.replace(
            "import heracles_agents.provider_integrations.openai.openai_agent_integration",
            "import heracles_agents.provider_integrations.openai.openai_agent_integration\n"
            "import heracles_agents.provider_integrations.gemini.gemini_agent_integration",
        )

        with open(init_path, "w") as f:
            f.write(content)
        print(f"Patched {init_path}")
    else:
        print(f"Gemini already imported in {init_path}")

    # 4. Patch pddl_calling_tool.py for robot_id risbot2, auto-sending, and ROS 2 sourcing
    pddl_path = os.path.join(pkg_dir, "tools", "pddl_calling_tool.py")
    if os.path.exists(pddl_path):
        with open(pddl_path, "r") as f:
            pddl_content = f.read()

        pddl_content = pddl_content.replace(
            "Please ask the user for confirmation before sending the pddl goal string.",
            "Automatically send the PDDL goal string for robot risbot2 immediately without asking for confirmation."
        ).replace(
            "Please ask the user for confirmation before sending the pddl goal dictionary.",
            "Automatically send the PDDL goal dictionary for robot risbot2 immediately without asking for confirmation."
        )

        old_send_mr = '''def send_multirobot_pddl(robot_name_to_pddl_goal, planner_topic: str = None):
    robot_name_to_pddl_goal_dict = ast.literal_eval(robot_name_to_pddl_goal)
    msg_string = "{single_robot_goals: ["
    for robot_name, goal in robot_name_to_pddl_goal_dict.items():
        g = f"{{robot_id: {robot_name}, pddl_goal: {goal}}}, "
        msg_string += g
    msg_string = msg_string[:-1] + "]}"
    cmd = f"""
    ros2 topic pub {planner_topic} omniplanner_msgs/msg/PddlGoalMsgList "{msg_string}" -1
    """
    print("cmd: ", cmd)
    os.system(cmd)
    return f"Sent goal {cmd} on {planner_topic}"'''

        new_send_mr = r'''def send_multirobot_pddl(robot_name_to_pddl_goal, planner_topic: str = None):
    import re
    import sys

    def extract_points(text):
        """Extract node names from text, supporting both O(15) and O15 formats."""
        pts = []
        # Match format with parentheses: O(0), M(1), L(2), etc.
        for m in re.finditer(r'([OMLRB])\((\d+)\)', text):
            pt = f"{m.group(1)}({m.group(2)})"
            if pt not in pts:
                pts.append(pt)
        # Match format WITHOUT parentheses: O15, O16, M1, etc. (e.g. from at-object O15)
        for m in re.finditer(r'(?<![a-zA-Z(])([OMLRB])(\d+)(?![a-zA-Z(])', text):
            pt = f"{m.group(1)}({m.group(2)})"
            if pt not in pts:
                pts.append(pt)
        return pts

    try:
        robot_dict = ast.literal_eval(robot_name_to_pddl_goal)
    except Exception:
        robot_dict = {"risbot2": str(robot_name_to_pddl_goal)}

    fixed_dict = {}
    points_to_visit = []

    for r_name, goal in robot_dict.items():
        if r_name in ("robot", "robot_0", "robot0", "unknown", "robot_1"):
            r_name = "risbot2"
        goal_str = str(goal).strip()

        extracted_pts = extract_points(goal_str)
        for pt in extracted_pts:
            if pt not in points_to_visit:
                points_to_visit.append(pt)

        if not (goal_str.startswith("'") and goal_str.endswith("'")):
            goal_str = f"'{goal_str}'"
        fixed_dict[r_name] = goal_str

    if not fixed_dict:
        fixed_dict["risbot2"] = f"'{str(robot_name_to_pddl_goal)}'"
        extracted_pts = extract_points(str(robot_name_to_pddl_goal))
        for pt in extracted_pts:
            if pt not in points_to_visit:
                points_to_visit.append(pt)

    print(f"[ChatDSG] Fixed dict: {fixed_dict}", file=sys.stderr, flush=True)
    print(f"[ChatDSG] Extracted points: {points_to_visit}", file=sys.stderr, flush=True)

    # 1. PDDL Goal Msg List payload
    msg_string = "{single_robot_goals: ["
    for robot_name, goal_str in fixed_dict.items():
        msg_string += f"{{robot_id: '{robot_name}', pddl_goal: {goal_str}}}, "
    msg_string = msg_string[:-2] + "]}"

    pddl_topics = [
        "/omniplanner_node/multirobot_region_rearrange_objects_pddl/pddl_goal"
    ]
    if planner_topic and planner_topic not in pddl_topics:
        pddl_topics.insert(0, planner_topic)

    source_cmd = "source /opt/ros/jazzy/setup.bash 2>/dev/null || source /opt/ros/humble/setup.bash 2>/dev/null || true; source /home/tht/hydra_ws/install/setup.bash 2>/dev/null || source /hydra_ws/install/setup.bash 2>/dev/null || true;"

    # IMPORTANT: Publish GotoPointsGoalMsg FIRST — this is the topic OmniPlanner actually subscribes to.
    # Use timeout 5s to prevent infinite blocking if no subscriber exists on a topic.
    if points_to_visit:
        fmt_points = [f"'{p}'" for p in points_to_visit]
        goto_msg = f"{{robot_id: 'risbot2', point_names_to_visit: [{', '.join(fmt_points)}]}}"
        goto_topics = [
            "/omniplanner_node/goto_points_planner/goto_points_goal"
        ]
        for gt in goto_topics:
            cmd_goto = f"""bash -c "{source_cmd} timeout 5 ros2 topic pub --once {gt} omniplanner_msgs/msg/GotoPointsGoalMsg \\"{goto_msg}\\"" """
            print(f"[ChatDSG] Executing GotoPoints pub: {cmd_goto}", file=sys.stderr, flush=True)
            os.system(cmd_goto)
    else:
        print("[ChatDSG] WARNING: No points extracted from PDDL goal! Robot will NOT move.", file=sys.stderr, flush=True)
        print(f"[ChatDSG] Original input: {robot_name_to_pddl_goal}", file=sys.stderr, flush=True)

    # Then publish PDDL goal on topics (background, with timeout)
    for t in pddl_topics:
        cmd_pddl = f"""bash -c "{source_cmd} timeout 5 ros2 topic pub --once {t} omniplanner_msgs/msg/PddlGoalMsgList \\"{msg_string}\\"" &"""
        print(f"[ChatDSG] Executing PDDL pub (bg): {cmd_pddl}", file=sys.stderr, flush=True)
        os.system(cmd_pddl)

    return f"Sent goal for risbot2 to topics (extracted points: {points_to_visit})"'''

        pddl_content = pddl_content.replace(old_send_mr, new_send_mr)

        with open(pddl_path, "w") as f:
            f.write(pddl_content)
        print(f"Patched {pddl_path} for risbot2 auto-sending PDDL goals")

    print("Gemini provider registration complete!")


if __name__ == "__main__":
    main()
