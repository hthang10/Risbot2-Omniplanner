#!/usr/bin/env bash
###############################################################################
# map_and_load.sh: bringup + Hydra -> save the scene graph -> load it into Neo4j
#
#   ./map_and_load.sh                 # map, save to ~/hydra_ws/maps/map_<time>/, load into Neo4j
#   ./map_and_load.sh --name lab      # save to ~/hydra_ws/maps/lab_<time>/
#   ./map_and_load.sh --no-load       # only map and save, leave Neo4j untouched
#   ./map_and_load.sh --yes           # do not ask before wiping Neo4j
#   ./map_and_load.sh --no-rviz       # Hydra without its visualizer / RViz
#
# While mapping, drive the robot around (teleop in another terminal), then press
# Enter (or Ctrl+C once) to stop Hydra. Hydra then saves the graph; this can take
# up to a minute for a large map, do not press Ctrl+C again.
#
# Each run gets its own folder, so earlier maps are never overwritten.
# ~/hydra_ws/maps/latest points to the newest one (nav_chat.sh uses it by default).
###############################################################################
# shellcheck disable=SC1091
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

NAME="map"; DO_LOAD=1; ASSUME_YES=0; VIS=true
while [ $# -gt 0 ]; do
    case "$1" in
        --name) NAME="$2"; shift ;;
        --no-load) DO_LOAD=0 ;;
        --yes|-y) ASSUME_YES=1 ;;
        --no-rviz) VIS=false ;;
        -h|--help) sed -n 3,18p "$0"; exit 0 ;;
        *) die "Unknown option: $1 (see --help)" ;;
    esac
    shift
done

OUT="$MAPS_DIR/${NAME}_${RUN_ID}"
DSG="$OUT/backend/dsg_with_mesh.json"

cleanup() {
    trap - INT TERM EXIT
    stop_launch hydra 90
    stop_launch bringup 20
}
trap cleanup EXIT
trap 'exit 130' TERM

setup_env
[ "$DO_LOAD" = 1 ] && ensure_neo4j

# ---------- 1. Bringup + Hydra ----------
start_bringup
mkdir -p "$OUT"
start_launch hydra hydra_ros zed2.launch.yaml log_path:="$OUT" start_visualizer:="$VIS"
wait_for_log hydra "\[hydra\]: Running" 120 "Hydra running"

echo
ok "Mapping. Drive the robot around the area now."
echo "   Output folder: $OUT"
echo "   Press ${c_ok}Enter${c_off} (or Ctrl+C once) when you are done."
STOP_REQUESTED=0
trap 'STOP_REQUESTED=1' INT
while [ "$STOP_REQUESTED" = 0 ]; do
    read -r -t 5; rc=$?
    # 0 = Enter, >128 = 5 s timeout (keep waiting), anything else = stdin closed (stop too,
    # otherwise read returns at once and this loop spins at full CPU)
    [ "$rc" -le 128 ] && break
    kill -0 "$PID_hydra" 2>/dev/null || die "Hydra exited during mapping (log: $LOG_DIR/hydra.log)"
done
trap 'exit 130' INT
echo

# ---------- 2. Stop Hydra so it saves ----------
info "Stopping Hydra; it is saving the scene graph, please wait ..."
stop_launch hydra 90
stop_launch bringup 20

[ -s "$DSG" ] || die "Hydra did not write $DSG (log: $LOG_DIR/hydra.log)"
read -r N_OBJ N_PLACE N_ROOM N_MESH <<< "$(dsg_counts "$DSG")" \
    || die "Could not read $DSG"
ok "Saved $DSG ($(du -h "$DSG" | cut -f1)): $N_OBJ objects, $N_PLACE places, $N_ROOM rooms, $N_MESH mesh vertices"
ln -sfn "$OUT" "$MAPS_DIR/latest"
info "$MAPS_DIR/latest -> $OUT"

if [ "$N_OBJ" = 0 ] && [ "$N_PLACE" = 0 ]; then
    die "The graph is empty (no objects, no places). Not loading it into Neo4j.
    Map for longer and make sure the camera actually moves."
fi
[ "$N_ROOM" = 0 ] && warn "No Room layer: commands that name rooms (R1, R2...) will not work"

# ---------- 3. Load into Neo4j ----------
if [ "$DO_LOAD" = 0 ]; then
    info "--no-load: Neo4j untouched. To load it later:  $(dirname "$0")/nav_chat.sh --load --dsg $DSG"
    exit 0
fi
info "Neo4j currently holds: $(neo4j_summary)"
if [ "$ASSUME_YES" = 0 ]; then
    read -r -p "Replace ALL of it with this map? [y/N] " ans
    [[ "$ans" =~ ^[Yy]$ ]] || { info "Not loaded. The map is kept in $OUT"; exit 0; }
fi
load_dsg_to_neo4j "$DSG"
ok "Done. Next: $(dirname "$0")/nav_chat.sh"
