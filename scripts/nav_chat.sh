#!/usr/bin/env bash
###############################################################################
# nav_chat.sh: bringup + 3DSG navigation (AMCL + Omniplanner + Nav2) + ChatDSG
#
#   ./nav_chat.sh                          # map ~/hydra_ws/maps/latest, controller DWB, OpenAI
#   ./nav_chat.sh --dsg FILE.json          # use another scene graph file
#   ./nav_chat.sh --load                   # load that file into Neo4j first (wipes the DB)
#   ./nav_chat.sh --controller mppi        # nav (DWB, default) | mppi | teb
#   ./nav_chat.sh --llm gemini             # openai (default, gpt-4o-mini) | gemini
#   ./nav_chat.sh --z-cut 0.4              # slice height above the floor for the AMCL map (default 0.4 m)
#   ./nav_chat.sh --no-rviz
#
# The 2D map for AMCL and the graph in Neo4j must come from the same file; the script warns
# if they differ. After RViz opens, set the robot's start pose with "2D Pose Estimate".
# In the chat: Ctrl+B sends a message, Ctrl+Q quits (and stops everything).
###############################################################################
# shellcheck disable=SC1091
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

DSG="$MAPS_DIR/latest/backend/dsg_with_mesh.json"; DO_LOAD=0; CONTROLLER=nav
LLM=""; Z_CUT=0.4; RVIZ=true
while [ $# -gt 0 ]; do
    case "$1" in
        --dsg) DSG="$2"; shift ;;
        --load) DO_LOAD=1 ;;
        --controller) CONTROLLER="$2"; shift ;;
        --llm) LLM="$2"; shift ;;
        --z-cut) Z_CUT="$2"; shift ;;
        --no-rviz) RVIZ=false ;;
        -h|--help) sed -n 3,16p "$0"; exit 0 ;;
        *) die "Unknown option: $1 (see --help)" ;;
    esac
    shift
done

case "$CONTROLLER" in
    nav)  NAV_LAUNCH=risbot2_3dsg_nav.launch.py ;;
    mppi) NAV_LAUNCH=risbot2_3dsg_mppi_nav.launch.py ;;
    teb)  NAV_LAUNCH=risbot2_3dsg_teb_nav.launch.py ;;
    *) die "--controller must be nav, mppi or teb" ;;
esac

cleanup() {
    trap - INT TERM EXIT
    echo
    stop_launch nav 20
    stop_launch bringup 20
}
trap cleanup EXIT
trap 'exit 130' INT TERM

setup_env

# ---------- LLM key ----------
if [ -z "$LLM" ]; then
    if [ -n "${HERACLES_OPENAI_API_KEY:-}" ]; then LLM=openai
    elif [ -n "${HERACLES_GEMINI_API_KEY:-}" ]; then LLM=gemini
    else die "No LLM key. Put HERACLES_GEMINI_API_KEY or HERACLES_OPENAI_API_KEY in ~/.heracles_env"; fi
fi
case "$LLM" in
    gemini) [ -n "${HERACLES_GEMINI_API_KEY:-}" ] || die "HERACLES_GEMINI_API_KEY is not set (~/.heracles_env)"
            CHAT_FLAGS=(--gemini) ;;
    openai) [ -n "${HERACLES_OPENAI_API_KEY:-}" ] || die "HERACLES_OPENAI_API_KEY is not set (~/.heracles_env)"
            CHAT_FLAGS=() ;;
    *) die "--llm must be gemini or openai" ;;
esac
ok "LLM: $LLM"

# ---------- Scene graph + Neo4j ----------
[ -s "$DSG" ] || die "Scene graph not found: $DSG
    Run map_and_load.sh first, or pass --dsg FILE"
DSG="$(realpath "$DSG")"
read -r N_OBJ N_PLACE N_ROOM _ <<< "$(dsg_counts "$DSG")" || die "Could not read $DSG"
ok "Scene graph $DSG: $N_OBJ objects, $N_PLACE places, $N_ROOM rooms"
[ "$N_OBJ" = 0 ] && [ "$N_PLACE" = 0 ] && die "The scene graph is empty"

ensure_neo4j
if [ "$DO_LOAD" = 1 ]; then
    load_dsg_to_neo4j "$DSG"
else
    SUMMARY="$(neo4j_summary)"
    [ -n "$SUMMARY" ] || die "Neo4j is empty. Load a map with:  $0 --load --dsg $DSG"
    ok "Neo4j holds: $SUMMARY"
    LOADED="$(cat "$LOADED_MARKER" 2>/dev/null)"
    if [ "$LOADED" != "$DSG" ]; then
        warn "Neo4j was loaded from: ${LOADED:-<unknown>}"
        warn "but the 2D map for AMCL comes from: $DSG"
        warn "Positions will not match unless both are the same map. Use --load to sync them."
    fi
fi

# ---------- Bringup + navigation ----------
start_bringup
start_launch nav risbot2_navigation2 "$NAV_LAUNCH" use_amcl:=true z_cut:="$Z_CUT" \
    dsg_filepath:="$DSG" launch_rviz:="$RVIZ" launch_hydra_visualizer:="$RVIZ"

PDDL_TOPIC="/omniplanner_node/multirobot_region_rearrange_objects_pddl/pddl_goal"
info "Waiting for Omniplanner (up to 90s) ..."
for i in $(seq 1 90); do
    ros2 topic info "$PDDL_TOPIC" 2>/dev/null | grep -q "Subscription count: [1-9]" && break
    kill -0 "$PID_nav" 2>/dev/null || { tail -20 "$LOG_DIR/nav.log"; die "Navigation launch exited (log: $LOG_DIR/nav.log)"; }
    [ "$i" = 90 ] && die "Omniplanner is not listening on $PDDL_TOPIC (log: $LOG_DIR/nav.log)"
    sleep 1
done
ok "Omniplanner ready"

# ---------- Health checks (warnings only) ----------
[ "$(ros2 topic info /scan 2>/dev/null | grep -oP 'Publisher count: \K\d+')" = "0" ] \
    && warn "Nothing publishes /scan: AMCL cannot localize (check the Hokuyo LiDAR)"
command -v fast-downward >/dev/null || warn "fast-downward not in PATH"
if ! timeout 8 ros2 run tf2_ros tf2_echo map base_link 2>/dev/null | grep -q Translation; then
    warn "No TF map -> base_link yet. In RViz, set the robot pose with '2D Pose Estimate'."
fi

# ---------- Chat ----------
echo
ok "Everything is up. Type a command in the chat, send it with Ctrl+B, quit with Ctrl+Q."
"$REPO/run_chatdsg_robot.sh" "${CHAT_FLAGS[@]}"
