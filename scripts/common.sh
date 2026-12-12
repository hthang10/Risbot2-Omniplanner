#!/usr/bin/env bash
# Shared helpers for map_and_load.sh and nav_chat.sh. Source this file, do not run it.

# ---------- Paths and settings (override with environment variables) ----------
WS="${RISBOT2_WS:-$HOME/hydra_ws}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MAPS_DIR="${RISBOT2_MAPS_DIR:-$WS/maps}"
LOADED_MARKER="$MAPS_DIR/.neo4j_loaded"          # path of the DSG last loaded into Neo4j

export HERACLES_NEO4J_USERNAME="${HERACLES_NEO4J_USERNAME:-neo4j}"
export HERACLES_NEO4J_PASSWORD="${HERACLES_NEO4J_PASSWORD:-neo4j_pw}"
export HERACLES_NEO4J_URI="${HERACLES_NEO4J_URI:-neo4j://127.0.0.1:7687}"

RUN_ID="$(date +%Y%m%d_%H%M%S)"
LOG_DIR="${RISBOT2_LOG_DIR:-$WS/log/risbot2_runs}/$RUN_ID"

# ---------- Output ----------
c_info=$'\e[1;34m'; c_ok=$'\e[1;32m'; c_warn=$'\e[1;33m'; c_err=$'\e[1;31m'; c_off=$'\e[0m'
info() { echo "${c_info}[*]${c_off} $*"; }
ok()   { echo "${c_ok}[OK]${c_off} $*"; }
warn() { echo "${c_warn}[!]${c_off} $*"; }
die()  { echo "${c_err}[X]${c_off} $*" >&2; exit 1; }

# ---------- Environment ----------
setup_env() {
    # conda's python must not shadow the system python that ROS 2 uses
    PATH="$(echo "$PATH" | tr ':' '\n' | grep -v -e miniconda -e anaconda | paste -sd:)"
    export PATH
    unset CONDA_PREFIX CONDA_DEFAULT_ENV PYTHONHOME

    if [ -z "$ROS_DISTRO" ]; then
        for d in jazzy humble; do
            [ -f "/opt/ros/$d/setup.bash" ] && { ROS_DISTRO=$d; break; }
        done
    fi
    [ -f "/opt/ros/$ROS_DISTRO/setup.bash" ] || die "ROS 2 not found in /opt/ros"
    # shellcheck disable=SC1090
    source "/opt/ros/$ROS_DISTRO/setup.bash"
    [ -f "$WS/install/setup.bash" ] || die "Workspace not built: $WS/install/setup.bash"
    # shellcheck disable=SC1091
    source "$WS/install/setup.bash"
    # shellcheck disable=SC1091
    [ -f "$HOME/.heracles_env" ] && source "$HOME/.heracles_env"

    mkdir -p "$LOG_DIR" "$MAPS_DIR"
    info "Logs: $LOG_DIR"
}

# ---------- Neo4j ----------
neo4j_container() {
    if [ -n "$NEO4J_CONTAINER" ]; then echo "$NEO4J_CONTAINER"; return; fi
    docker ps -a --format '{{.Names}} {{.Image}}' | awk '$2 ~ /^neo4j(:|$)/ {print $1; exit}'
}

ensure_neo4j() {
    command -v docker >/dev/null || die "docker not found"
    NEO4J_CONTAINER="$(neo4j_container)"
    [ -n "$NEO4J_CONTAINER" ] || die "No Neo4j container found. Create one, e.g.:
    docker compose -f $REPO/heracles/docker/docker-compose.yaml up -d neo4j"
    if [ "$(docker inspect -f '{{.State.Running}}' "$NEO4J_CONTAINER")" != "true" ]; then
        info "Starting Neo4j container '$NEO4J_CONTAINER'"
        docker start "$NEO4J_CONTAINER" >/dev/null || die "Could not start $NEO4J_CONTAINER"
    fi
    for _ in $(seq 1 30); do
        neo4j_query "RETURN 1;" >/dev/null 2>&1 && { ok "Neo4j '$NEO4J_CONTAINER' is up"; return; }
        sleep 2
    done
    die "Neo4j '$NEO4J_CONTAINER' did not answer within 60 s"
}

# Run a Cypher query, print plain rows without the header
neo4j_query() {
    docker exec "$NEO4J_CONTAINER" cypher-shell --format plain \
        -u "$HERACLES_NEO4J_USERNAME" -p "$HERACLES_NEO4J_PASSWORD" "$1" | tail -n +2
}

neo4j_summary() {
    neo4j_query "MATCH (n) WITH labels(n)[0] AS l, count(*) AS c RETURN l + '=' + toString(c) ORDER BY 1;" \
        | tr -d '"' | paste -sd' '
}

# ---------- Scene graph files ----------
# Prints "objects places rooms mesh_vertices" for a DSG json
dsg_counts() {
    /usr/bin/python3 - "$1" <<'EOF'
import sys
import spark_dsg as d
g = d.DynamicSceneGraph.load(sys.argv[1])
def n(name):
    layer = getattr(d.DsgLayers, name, None)
    return g.get_layer(layer).num_nodes() if layer is not None and g.has_layer(layer) else 0
mesh = g.mesh.num_vertices() if g.has_mesh() else 0
print(n("OBJECTS"), n("MESH_PLACES") + n("PLACES"), n("ROOMS"), mesh)
EOF
}

load_dsg_to_neo4j() {
    local dsg="$1"
    info "Loading $dsg into Neo4j (this deletes everything currently in the DB)"
    (cd "$REPO/heracles/heracles/examples" &&
        /usr/bin/python3 load_scene_graph.py --scene_graph "$dsg" --neo4j_uri "$HERACLES_NEO4J_URI") \
        > "$LOG_DIR/load_scene_graph.log" 2>&1 \
        || { tail -20 "$LOG_DIR/load_scene_graph.log"; die "Loading into Neo4j failed (log: $LOG_DIR/load_scene_graph.log)"; }
    realpath "$dsg" > "$LOADED_MARKER"
    ok "Neo4j now holds: $(neo4j_summary)"
}

# ---------- ROS launch processes ----------
# start_launch <name> <args...>: run "ros2 launch <args>" in its own session (so the terminal's
# Ctrl+C does not hit it directly) and store its PID in PID_<name>.
start_launch() {
    local name="$1"; shift
    local log="$LOG_DIR/$name.log"
    # bash makes background jobs of a script ignore SIGINT and ros2 launch inherits that, so it
    # would never see our Ctrl+C; --default-signal=INT restores the normal handler.
    setsid env --default-signal=INT ros2 launch "$@" > "$log" 2>&1 &
    printf -v "PID_$name" '%s' "$!"
    info "Started $name (pid $!, log: $log)"
}

# stop_launch <name> [timeout_s]: Ctrl+C the launch, escalate if it does not exit
stop_launch() {
    local name="$1" timeout="${2:-20}" pid_var="PID_$1"
    local pid="${!pid_var}"
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null || return 0
    info "Stopping $name ..."
    kill -INT "$pid" 2>/dev/null
    for _ in $(seq 1 "$timeout"); do
        kill -0 "$pid" 2>/dev/null || { ok "$name stopped"; printf -v "$pid_var" '%s' ""; return 0; }
        sleep 1
    done
    warn "$name did not stop in ${timeout}s, sending SIGTERM"
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null
    sleep 3
    kill -KILL -- "-$pid" 2>/dev/null
    printf -v "$pid_var" '%s' ""
}

# wait_for_log <name> <regex> <timeout_s> <description>
wait_for_log() {
    local name="$1" pattern="$2" timeout="$3" what="$4" pid_var="PID_$1"
    local log="$LOG_DIR/$name.log"
    info "Waiting for $what (up to ${timeout}s) ..."
    for _ in $(seq 1 "$timeout"); do
        grep -qE "$pattern" "$log" 2>/dev/null && { ok "$what"; return 0; }
        kill -0 "${!pid_var}" 2>/dev/null || { tail -20 "$log"; die "$name exited early (log: $log)"; }
        sleep 1
    done
    tail -20 "$log"
    die "Timed out waiting for $what (log: $log)"
}

# ---------- ZED camera ----------
ZED_EXPLORER="${ZED_EXPLORER:-/usr/local/zed/tools/ZED_Explorer}"
ZED_OPEN_TIMEOUT="${ZED_OPEN_TIMEOUT:-60}"     # seconds to wait for the camera per attempt
ZED_MAX_REBOOTS="${ZED_MAX_REBOOTS:-2}"        # reboots of the ZED before giving up
# Lines in the ZED wrapper's log that mean the camera will not open on this attempt
ZED_ERROR_PATTERN="CAMERA STREAM FAILED TO START|Camera detection timeout|CAMERA NOT DETECTED|LOW USB BANDWIDTH|CAMERA REBOOTING|process has died.*__ns:=/zed"

zed_on_usb() { lsusb 2>/dev/null | grep -qi "2b03:"; }   # 2b03 = Stereolabs

# Reboot the ZED and wait until it is back on USB. ZED_Explorer exits at once and always
# prints "Success", even with no camera, so the USB check is what tells us it is back.
reboot_zed() {
    [ -x "$ZED_EXPLORER" ] || { warn "Cannot reboot the ZED: $ZED_EXPLORER not found"; return 1; }
    info "Rebooting the ZED ($ZED_EXPLORER --reboot) ..."
    timeout 30 "$ZED_EXPLORER" --reboot >> "$LOG_DIR/zed_reboot.log" 2>&1
    sleep 3                                   # let it drop off the bus first
    for _ in $(seq 1 30); do
        if zed_on_usb; then
            sleep 3                           # give the driver a moment after enumeration
            ok "ZED is back on USB"
            return 0
        fi
        sleep 1
    done
    warn "ZED did not come back on USB within 30s"
    return 1
}

# Wait for the camera in the bringup log. Returns 0 = opened, 1 = ZED error or timeout.
wait_for_zed() {
    local log="$LOG_DIR/bringup.log"
    info "Waiting for ZED camera (up to ${ZED_OPEN_TIMEOUT}s) ..."
    for _ in $(seq 1 "$ZED_OPEN_TIMEOUT"); do
        grep -q "Camera successfully opened" "$log" 2>/dev/null && { ok "ZED camera opened"; return 0; }
        if grep -qE "$ZED_ERROR_PATTERN" "$log" 2>/dev/null; then
            warn "ZED error: $(grep -oE "$ZED_ERROR_PATTERN" "$log" | head -1)"
            return 1
        fi
        kill -0 "$PID_bringup" 2>/dev/null || { warn "bringup exited before the camera opened"; return 1; }
        sleep 1
    done
    warn "ZED did not open within ${ZED_OPEN_TIMEOUT}s"
    return 1
}

# Start bringup; if the ZED fails or hangs, stop bringup, reboot the ZED and try again.
start_bringup() {
    if [ ! -e /dev/ttyACM0 ]; then
        warn "/dev/ttyACM0 not found: risbot2_node (motor driver) will not run"
    elif [ ! -w /dev/ttyACM0 ]; then
        warn "No permission on /dev/ttyACM0: run 'sudo usermod -aG dialout $USER', then log out and back in"
    fi
    zed_on_usb || warn "ZED not found on USB (lsusb): check the cable / use a USB 3 port"

    local attempt
    for attempt in $(seq 0 "$ZED_MAX_REBOOTS"); do
        start_launch bringup risbot2_bringup robot_wzed.launch.py
        if wait_for_zed; then
            if grep -q "Could not open network Hokuyo" "$LOG_DIR/bringup.log"; then
                warn "Hokuyo LiDAR not reachable: no /scan, AMCL cannot localize (check its IP / the Ethernet subnet)"
            fi
            return 0
        fi
        stop_launch bringup 20
        mv "$LOG_DIR/bringup.log" "$LOG_DIR/bringup_failed_$((attempt + 1)).log"
        if [ "$attempt" -lt "$ZED_MAX_REBOOTS" ]; then
            warn "Retrying bringup after a ZED reboot ($((attempt + 1))/$ZED_MAX_REBOOTS)"
            reboot_zed
        fi
    done
    tail -15 "$LOG_DIR/bringup_failed_$((ZED_MAX_REBOOTS + 1)).log"
    die "ZED still not working after $ZED_MAX_REBOOTS reboot(s). Unplug/replug it, or check: $ZED_EXPLORER -a
    Logs: $LOG_DIR/bringup_failed_*.log"
}
