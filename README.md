# Integration of 3D Scene Graphs into Robot Navigation Using Natural Language in Dynamic Environments

[![ROS 2 Jazzy](https://img.shields.io/badge/ROS2-Jazzy-blue)](https://docs.ros.org/en/jazzy/index.html)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

This repository lets the RISBot2 robot navigate from natural-language commands such as
*"go to the seating"*. Hydra builds a 3D scene graph (DSG) of the area, the graph is stored in Neo4j,
an LLM agent (ChatDSG) turns the command into a PDDL goal, Omniplanner plans a path, and Nav2 drives the robot.

> **Quick start:** the scripts in [`scripts/`](scripts/README.md) run the whole pipeline with one command each:
> `map_and_load.sh` (map an area and load it into Neo4j) and `nav_chat.sh` (navigate by chat).
> See **[scripts/README.md](scripts/README.md)**.

---

## Contents of this repository

| Package | Role |
|---|---|
| `heracles/` (`heracles`, `heracles_ros`, `heracles_ros_interfaces`) | Loads a scene graph into Neo4j and publishes it to ROS (`heracles_publisher_node`) |
| `Omniplanner/` (`omniplanner`, `omniplanner_ros`, `omniplanner_msgs`) | Global planner: PDDL for ChatDSG, GotoPoints for direct tests |
| `heracles_agents/` | ChatDSG agent: Cypher queries, `find_objects`, goal guard, sequential coordinator, RISBot2 robot profile |
| `run_chatdsg_robot.sh` | Starts the ChatDSG chat against the live ROS 2 system |
| `scripts/` | One-command run scripts. See [scripts/README.md](scripts/README.md) |

---

## Dependencies

### Other repositories (clone into the same workspace)

| Repository | Clone to | Provides |
|---|---|---|
| **Hydra**: [hthang10/Hydra-ROS](https://github.com/hthang10/Hydra-ROS.git) | `~/hydra_ws/src/hydra` | `hydra`, `hydra_ros`, `hydra_visualizer`, `spark_dsg`, `kimera_pgmo`, `kimera_rpgo`, `pose_graph_tools`, `semantic_inference`, `config_utilities`, `spatial_hash`, `ianvs`, `teaser_plusplus`. Includes the RISBot2 ZED 2 config (`hydra_ros/config/datasets/zed2.yaml`, `zed2.launch.yaml`) |
| **RISBot2**: [hthang10/risbot2](https://github.com/hthang10/risbot2.git) | `~/hydra_ws/src/risbot2` | `risbot2_bringup` (sensors, EKF, motors), `risbot2_navigation2` (AMCL + Omniplanner + Nav2 launch files), `risbot2_node` (`omniplanner_nav2_bridge.py`, `dsg_mesh_to_2d_map_node.py`, motor driver), `risbot2_description`, `risbot2_teleop`, `risbot2_tools/urg_node2`, `risbot2_tools/robot_localization`, Arduino firmware (`risbot2_micro_controller`) |
| **ZED ROS 2 wrapper**: [stereolabs/zed-ros2-wrapper](https://github.com/stereolabs/zed-ros2-wrapper.git) | `~/hydra_ws/src/ZED/zed-ros2-wrapper` | ZED 2 camera driver. Needs the ZED SDK and CUDA |

`ros_system_monitor_msgs` (used by `omniplanner_ros` and `heracles_agents`) is not in any of these repositories.
On the current machine it is installed under `~/.local/lib/python3.12/site-packages`.

### System packages

- Ubuntu 24.04, **ROS 2 Jazzy**, `nav2_bringup`, `nav2_mppi_controller` (and the TEB controller if you use `--controller teb`)
- ZED SDK + CUDA (for the ZED 2)
- Docker, for Neo4j (`heracles/docker/docker-compose.yaml`, bolt port 7687, user `neo4j` / `neo4j_pw`)
- Python libraries:
  ```bash
  pip install pydantic-settings plum-dispatch lark tiktoken textual neo4j openai google-genai
  ```
- PDDL solver: nothing to install. After sourcing the workspace, `fast-downward` in `PATH` is Omniplanner's own
  entry point (`install/omniplanner/bin/fast-downward`), which falls back to a built-in solver for navigation
  goals. A native Fast Downward is used instead if one is installed.

### Hardware

ZED 2 (USB 3), Hokuyo LiDAR (Ethernet, `192.168.44.10`), Arduino stepper driver (`/dev/ttyACM0`).

---

## Build

```bash
mkdir -p ~/hydra_ws/src && cd ~/hydra_ws/src
git clone https://github.com/hthang10/Hydra-ROS.git hydra
git clone https://github.com/hthang10/risbot2.git risbot2
git clone https://github.com/hthang10/Risbot2-Omniplanner.git
mkdir -p ZED && git clone https://github.com/stereolabs/zed-ros2-wrapper.git ZED/zed-ros2-wrapper

cd ~/hydra_ws
rosdep install --from-paths src --ignore-src -r -y
colcon build
```

Build in **Release**. A Debug build makes Hydra about 50× slower, and the map lags far behind the robot.
`~/hydra_ws/colcon_defaults.yaml` sets this for every build:

```yaml
build:
  cmake-args:
    - -DCMAKE_BUILD_TYPE=Release
```

LLM API keys go in `~/.heracles_env` (never commit this file):

```bash
export HERACLES_OPENAI_API_KEY="sk-..."      # OpenAI gpt-4o-mini (default)
export OPENAI_API_KEY="$HERACLES_OPENAI_API_KEY"
export HERACLES_GEMINI_API_KEY="..."         # optional, Gemini
```

---

## Architecture on RISBot2

```
User ─► ChatDSG (heracles_agents) ─► goal guard ─► sequential coordinator
           │ ▲ Cypher                                   │ PddlGoalMsgList    ▲ Processing/Idle
           ▼ │                                          ▼                    │ + TF map→base_link
         Neo4j (bolt 7687) ─► heracles_publisher ─► Omniplanner (PDDL / GotoPoints)
                                                        │ nav_msgs/Path (adaptor "phoenix")
                                                        ▼
                                        omniplanner_nav2_bridge ─► Nav2 controller_server (DWB / MPPI / TEB)
                                                                          │ /cmd_vel
                                                                          ▼
                                                       risbot2_node → Arduino → stepper motors
Localization: AMCL on a 2D occupancy grid sliced from the DSG mesh (dsg_mesh_to_2d_map_node) + /scan
```

**TF tree.** The same tree works when Hydra runs alone (mapping) and when navigation runs alone:

```
map ─(Hydra backend when mapping / AMCL when navigating)→ odom ─(EKF on ZED visual odometry)→ base_footprint
    → base_link → zed_camera_link → ... (ZED URDF)
                → laser
```

- The ZED wrapper does not publish TF (`publish_tf:=false`). The EKF in `risbot2_bringup` publishes `odom → base_footprint`
  from `/zed/zed_node/odom` (x, y, yaw, differential mode).
- The ZED camera sits 0.43 m above the floor (`base_link → zed_camera_link` z = 0.405).

| Component | Role | Location |
|---|---|---|
| Mapping | Hydra on ZED 2 RGB-D, saves `backend/dsg_with_mesh.json` | `hydra_ros/launch/datasets/zed2.launch.yaml` |
| Global planner | Omniplanner: PDDL for ChatDSG, GotoPoints for direct tests | `Omniplanner/`, config `risbot2_navigation2/param/risbot2_omniplanner.yaml` |
| Local planner | Nav2 `controller_server`: DWB (default), MPPI or TEB | `risbot2_3dsg_nav.launch.py`, `risbot2_3dsg_mppi_nav.launch.py`, `risbot2_3dsg_teb_nav.launch.py` |
| Localization | AMCL on the 2D map sliced from the scene-graph mesh at `z_cut` above the detected floor (default 0.4 m) + 2D laser scan | `risbot2_node/scripts/dsg_mesh_to_2d_map_node.py` |
| Bridge | Omniplanner path → Nav2 `FollowPath` action; publishes leg status | `risbot2_node/scripts/omniplanner_nav2_bridge.py` |
| Language agent | ChatDSG: Cypher, `find_objects`, goal guard, sequential coordinator | `heracles_agents/` |

---

## Running

The recommended way is the scripts: **[scripts/README.md](scripts/README.md)**.

```bash
cd ~/hydra_ws/src/Risbot2-Omniplanner/scripts
./map_and_load.sh --name my_room   # once per area: map, save, load into Neo4j
./nav_chat.sh                      # every time: navigation + chat
```

### Running by hand

One terminal per step. **Steps 1 and 3 must use the same scene-graph file.**

```bash
DSG=~/hydra_ws/maps/latest/backend/dsg_with_mesh.json
```

**1. Start Neo4j and load the scene graph** (this wipes the database):

```bash
cd ~/hydra_ws/src/Risbot2-Omniplanner/heracles
docker compose -f docker/docker-compose.yaml up -d neo4j
cd heracles/examples
/usr/bin/python3 load_scene_graph.py --scene_graph "$DSG" --neo4j_uri neo4j://127.0.0.1:7687
```

**2. Start the RISBot2 hardware:**

```bash
ros2 launch risbot2_bringup robot_wzed.launch.py
```

**3. Navigation (AMCL + Omniplanner + Nav2 + bridge):**

```bash
ros2 launch risbot2_navigation2 risbot2_3dsg_nav.launch.py use_amcl:=true dsg_filepath:=$DSG
```

When RViz opens, set the robot's start pose with **2D Pose Estimate** (Fixed Frame = `map`).
Check: `ros2 run tf2_ros tf2_echo map base_link` must match the robot's real position.

**4. Open ChatDSG:**

```bash
cd ~/hydra_ws/src/Risbot2-Omniplanner
./run_chatdsg_robot.sh            # OpenAI gpt-4o-mini (HERACLES_OPENAI_API_KEY)
./run_chatdsg_robot.sh --gemini   # Gemini (HERACLES_GEMINI_API_KEY)
```

`./run_chatdsg_robot.sh --scene-graph $DSG` combines steps 1 and 4 (Neo4j must already be running).
In the chat, **Ctrl+B** sends a message and **Ctrl+Q** quits.

**Mapping by hand** (instead of `map_and_load.sh`):

```bash
ros2 launch risbot2_bringup robot_wzed.launch.py
ros2 launch hydra_ros zed2.launch.yaml log_path:=$HOME/hydra_ws/maps/my_room
```

Stop Hydra with **one** Ctrl+C and wait for it to save.

### Testing navigation without the LLM

```bash
ros2 topic pub --once /omniplanner_node/goto_points_planner/goto_points_goal \
    omniplanner_msgs/msg/GotoPointsGoalMsg "{robot_id: 'risbot2', point_names_to_visit: ['O(15)']}"   # or '1.0,0.5' (map coordinates)
ros2 topic pub --once /omniplanner_node/multirobot_region_rearrange_objects_pddl/pddl_goal \
    omniplanner_msgs/msg/PddlGoalMsgList "{single_robot_goals: [{robot_id: 'risbot2', pddl_goal: '(visited-object o15)'}]}"
ros2 topic echo /omniplanner_nav2_bridge/node_status --field notes   # Processing ... → Idle (last result: succeeded)
```

**Emergency stop:** `ros2 topic pub --once /omniplanner_nav2_bridge/cancel std_msgs/msg/Empty "{}"`

---

## Features taken from omniplanner-chatdsg-thesis

- **Sequential coordinator** (`execute_sequential_pddl_plan`): splits the goal into legs in the order of the command,
  sends one leg at a time, waits for the bridge to report `Idle`, checks the position with TF `map → base_link`
  (inside the right room, or within 1.5 m of the object), and stops the chain when a leg fails.
- **Goal guard** (`goal_guard.py`): rejects PDDL goals that miss a named object or room, are in the wrong order, or
  enter a forbidden room, and returns `GOAL_REJECTED` with the reason so the agent can fix it. Works with OpenAI and Gemini.
- **`find_objects`**: searches objects by class, name, room and material, then decides to go now, pick the nearest,
  or ask the user.
- **Detours around forbidden rooms** at the language level (`shortestPath` in Neo4j that skips forbidden rooms).
- **`get_robot_location`** reads the position from TF; on the real robot it never guesses the room without TF.
- The thesis benchmarks (`heracles_agents/examples/chatdsg/run_*_benchmark.py`) are for FakeSpot only and do not run on RISBot2.

### Limits with scene graphs that have no rooms

If Hydra did not detect rooms (no `ROOMS` layer; `map_and_load.sh` warns about this):

- Going to objects works: `(visited-object oN)`, `find_objects`. With several candidates and no room, the agent asks
  the user instead of picking one.
- Room commands do not work: "go to room X", "go through X then to Y", "avoid room X". They need a DSG with rooms
  (Hydra room detection, or `Room` nodes with `CONTAINS` and `ROOM_CONNECTED` relations added to Neo4j).

### Safety

- Forbidden rooms are only handled at the language level. Nav2 only avoids obstacles the laser sees.
- Without TF `map → base_link`, Omniplanner refuses to plan instead of planning from the origin (0, 0).
- Do not trust the LLM saying "done". The real result is the `status` of each leg returned by the coordinator.
- An object goal leads to the object's center, so Nav2 may stop short and report `aborted`. The coordinator still
  counts the leg as reached if the robot is within 1.5 m of the object's center.

---

## Changes compared to upstream

| File | Change |
|---|---|
| `risbot2_navigation2/param/risbot2_omniplanner.yaml` | Added the `multirobot_region_rearrange_objects_pddl` planner. ChatDSG sent PDDL goals to this topic before, but no planner listened |
| `risbot2_node/scripts/omniplanner_nav2_bridge.py` | Publishes `~/node_status`, accepts `~/cancel`, densifies the path (`path_resolution`, default 0.1 m), optional `orient_along_path` (off by default), fixed a goal-handle bug |
| `risbot2_node/scripts/dsg_mesh_to_2d_map_node.py` | Detects the floor in the mesh; `z_cut` is measured from the floor (`z_reference: floor`, default 0.4 m) |
| `risbot2_3dsg_*_nav.launch.py` | `z_cut` takes effect, `use_ekf` (off; the EKF runs in bringup), `path_resolution`, `orient_along_path`. `dsg_filepath` can come from `RISBOT2_DSG_FILEPATH` |
| `risbot2_bringup/launch/robot_wzed.launch.py` | Single TF tree for mapping and navigation; EKF on ZED odometry; ZED does not reset odometry on loop closure |
| `Omniplanner/.../omniplanner_node.py`, `goto_points.py` | No planning without a robot pose (before, it defaulted to [0, 0, 0, 0]); `on_plan_compiled` is not called when planning fails |
| `heracles/.../graph_interface.py` | Handles nodes without `name`, `class`, `center` or `bbox` when reading from Neo4j |
| `heracles_agents/` (new) | The thesis agent, with RISBot2 defaults (`robot_profile.py`) and a built-in Gemini provider |
| `run_chatdsg_robot.sh` (new) | Runs ChatDSG directly against ROS 2 |
| `scripts/` (new) | `map_and_load.sh`, `nav_chat.sh`, `common.sh`. See [scripts/README.md](scripts/README.md) |
| `heracles/run_chatdsg.sh` | Removed the hard-coded Gemini key; reads it from the environment or `~/.heracles_env` |
| `heracles/docker/register_gemini_provider.py` | The old Docker ChatDSG flow only sends GotoPoints, not an extra PDDL goal (avoids two plans for one command) |
