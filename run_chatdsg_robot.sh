#!/usr/bin/env bash
###############################################################################
# run_chatdsg_robot.sh
# ─────────────────────────────────────────────────────────────────────────────
# Chạy tác tử ChatDSG (heracles_agents) trực tiếp trên RISBot2, điều khiển robot thật qua
# Omniplanner → omniplanner_nav2_bridge → Nav2 MPPI.
#
# Cần chạy trước (terminal khác):
#   ros2 launch risbot2_bringup robot_wzed.launch.py
#   ros2 launch risbot2_navigation2 risbot2_3dsg_mppi_nav.launch.py
#   Neo4j (bolt 7687) đã nạp scene graph, ví dụ: docker compose -f heracles/docker/docker-compose.yaml up -d neo4j
#
# Cách dùng:
#   ./run_chatdsg_robot.sh                          # OpenAI (HERACLES_OPENAI_API_KEY)
#   ./run_chatdsg_robot.sh --gemini                 # Gemini (HERACLES_GEMINI_API_KEY)
#   ./run_chatdsg_robot.sh --scene-graph dsg.json   # nạp scene graph vào Neo4j rồi mở chat
#
# Khóa API đặt trong ~/.heracles_env (không commit file này).
# Workspace đã build (colcon) chứa heracles_agents, omniplanner_msgs, ros_system_monitor_msgs:
#   RISBOT2_WS_SETUP=<ws>/install/setup.bash   (mặc định ~/hydra_ws/install/setup.bash)
###############################################################################

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[ -f "$HOME/.heracles_env" ] && source "$HOME/.heracles_env"

AGENT_CONFIG=agent_config.yaml
CHAT_ARGS=()
while [ $# -gt 0 ]; do
    case "$1" in
        --gemini) AGENT_CONFIG=agent_config_gemini.yaml ;;
        *) CHAT_ARGS+=("$1") ;;
    esac
    shift
done

# ROS 2 + workspace (setup.bash của ROS không chạy được với set -u/-e)
if [ -z "$ROS_DISTRO" ]; then
    for d in jazzy humble; do [ -f "/opt/ros/$d/setup.bash" ] && { ROS_DISTRO=$d; break; }; done
fi
source "/opt/ros/$ROS_DISTRO/setup.bash"
RISBOT2_WS_SETUP="${RISBOT2_WS_SETUP:-$HOME/hydra_ws/install/setup.bash}"
if [ ! -f "$RISBOT2_WS_SETUP" ]; then
    echo "Không thấy $RISBOT2_WS_SETUP. Đặt RISBOT2_WS_SETUP=<workspace>/install/setup.bash"
    exit 1
fi
source "$RISBOT2_WS_SETUP"
[ -n "$OMNI_VENV" ] && source "$OMNI_VENV/bin/activate"

# Neo4j: cùng cổng 7687 với heracles/docker/docker-compose.yaml và risbot2_3dsg_mppi_nav.launch.py
export HERACLES_NEO4J_URI="${HERACLES_NEO4J_URI:-neo4j://127.0.0.1:7687}"
export HERACLES_NEO4J_USERNAME="${HERACLES_NEO4J_USERNAME:-neo4j}"
export HERACLES_NEO4J_PASSWORD="${HERACLES_NEO4J_PASSWORD:-neo4j_pw}"
export ADT4_HERACLES_IP="${ADT4_HERACLES_IP:-127.0.0.1}"
export ADT4_HERACLES_PORT="${ADT4_HERACLES_PORT:-7687}"
# Prompt mô tả scene graph / PDDL đọc từ cây nguồn
export HERACLES_AGENTS_PATH="${HERACLES_AGENTS_PATH:-$SCRIPT_DIR/heracles_agents}"
# Thông số robot của tác tử (mặc định trong heracles_agents/robot_profile.py đã là RISBot2)
export HERACLES_ROBOT_NAME="${HERACLES_ROBOT_NAME:-risbot2}"

if [ "$AGENT_CONFIG" = agent_config_gemini.yaml ]; then
    [ -n "$HERACLES_GEMINI_API_KEY" ] || { echo "Thiếu HERACLES_GEMINI_API_KEY (đặt trong ~/.heracles_env)"; exit 1; }
else
    [ -n "$HERACLES_OPENAI_API_KEY" ] || { echo "Thiếu HERACLES_OPENAI_API_KEY (đặt trong ~/.heracles_env), hoặc dùng --gemini"; exit 1; }
fi

# Cảnh báo sớm nếu Omniplanner chưa đăng ký planner PDDL (goal sẽ không tới robot)
PLANNER_TOPIC="${HERACLES_PLANNER_TOPIC:-/omniplanner_node/multirobot_region_rearrange_objects_pddl/pddl_goal}"
if ! timeout 5 ros2 topic info "$PLANNER_TOPIC" 2>/dev/null | grep -q "Subscription count: [1-9]"; then
    echo "CẢNH BÁO: chưa có node nào nghe $PLANNER_TOPIC."
    echo "  Đã chạy risbot2_3dsg_mppi_nav.launch.py với risbot2_omniplanner.yaml mới chưa?"
fi

cd "$HERACLES_AGENTS_PATH/examples/chatdsg"
exec python3 chatdsg.py --agent-config "$AGENT_CONFIG" "${CHAT_ARGS[@]}"
