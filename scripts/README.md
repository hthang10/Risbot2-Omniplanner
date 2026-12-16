# RISBot2 run scripts: 3D scene-graph mapping and natural-language navigation

| File | Purpose |
|---|---|
| `map_and_load.sh` | Starts the robot + Hydra, you drive the robot to map the area, then it saves the scene graph and loads it into Neo4j |
| `nav_chat.sh` | Starts the robot + navigation (AMCL, Omniplanner, Nav2) and opens a chat to give commands in natural language |
| `common.sh` | Shared functions for the two scripts above. **Do not run it directly.** |

Workflow: **run `map_and_load.sh` once per area, then run `nav_chat.sh` every time you want to command the robot.**

For the system architecture and dependencies, see the [main README](../README.md).

---

## Setup (once)

1. **Build the workspace** (Release build, see the [main README](../README.md#build)):
   ```bash
   cd ~/hydra_ws && colcon build
   ```
2. **LLM API keys** go in `~/.heracles_env`. Never commit this file.
   ```bash
   export HERACLES_OPENAI_API_KEY="sk-..."  # OpenAI gpt-4o-mini (default)
   export OPENAI_API_KEY="$HERACLES_OPENAI_API_KEY"
   export HERACLES_GEMINI_API_KEY="..."     # Gemini (optional, used with --llm gemini)
   ```
3. **Arduino port permission** (`/dev/ttyACM0`):
   ```bash
   sudo usermod -aG dialout $USER
   ```
   Then log out and log back in. Check with `getent group dialout`: the output must include your user name.
4. **Neo4j** runs in Docker on port 7687, user `neo4j / neo4j_pw`. The scripts find the container whose image is `neo4j` and start it if it is stopped. If the machine has no such container yet:
   ```bash
   docker compose -f ~/hydra_ws/src/Risbot2-Omniplanner/heracles/docker/docker-compose.yaml up -d neo4j
   ```
5. **Plug in all sensors:** ZED 2 (USB 3), Hokuyo (Ethernet, IP `192.168.44.10`), Arduino (`/dev/ttyACM0`).

You do not need to `source` anything before running the scripts: they load ROS 2, the workspace and `~/.heracles_env` themselves.

```bash
cd ~/hydra_ws/src/Risbot2-Omniplanner/scripts
```

---

## 1. `map_and_load.sh`: map an area and load it into Neo4j

```bash
./map_and_load.sh --name lab_room
```

The script does the following, in order:

1. Starts bringup (ZED, LiDAR, EKF, motors) and waits for the camera to open. If the ZED reports an error or has not opened after 60 s, the script reboots the ZED and tries again (at most 2 times).
2. Starts Hydra and waits until it is running.
3. Prints **"Mapping. Drive the robot around the area now."** Open another terminal and drive the robot around the area:
   ```bash
   source ~/hydra_ws/install/setup.bash
   ros2 run risbot2_teleop teleop_keyboard
   ```
   Drive slowly and point the camera at objects so Hydra can detect them.
4. When you are done, go back to the script's terminal and **press Enter** (or Ctrl+C **once**).
5. Hydra stops and saves the scene graph. For a large map this can take up to a minute. **Do not press Ctrl+C again**: that can leave a corrupted file.
6. The script prints the number of objects and places in the map, then asks **"Replace ALL of it with this map? [y/N]"**. Type `y` to load it into Neo4j. This **deletes all existing data in Neo4j**.

| Option | Meaning |
|---|---|
| `--name NAME` | Name of the map folder (default `map`) |
| `--no-load` | Only build and save the map; do not touch Neo4j |
| `--yes`, `-y` | Load into Neo4j without asking |
| `--no-rviz` | Do not open RViz / the Hydra visualizer |
| `--help` | Show a short help |

**Output:**
- Each run is saved in its own folder, `~/hydra_ws/maps/<name>_<date>_<time>/`, so old maps are never overwritten. The main file is `backend/dsg_with_mesh.json`.
- `~/hydra_ws/maps/latest` always points to the newest map.
- If the map is empty (0 objects and 0 places), the script **does not load** it into Neo4j. Map again and drive longer.

---

## 2. `nav_chat.sh`: navigate by natural language

```bash
./nav_chat.sh
```

The script does the following, in order:

1. Checks the API key, the scene-graph file (default `~/hydra_ws/maps/latest`) and the data in Neo4j.
2. Starts bringup, then navigation: AMCL on the 2D map sliced from the scene graph, Omniplanner, Nav2 and the bridge between them.
3. Waits for Omniplanner to be ready, checks `/scan`, `/dev/ttyACM0` and TF `map → base_link`, and prints a warning for anything missing.
4. Opens the ChatDSG chat.

**Before giving a command:** in RViz (Fixed Frame = `map`), use **2D Pose Estimate** to set the robot's current position and heading. If you skip this, AMCL assumes the robot is at `(0, 0)`.

**In the chat:**

| Key | Action |
|---|---|
| Typing | Write a command, e.g. *"Go to the trash can"*, *"Go to the door, then come back to the box"* |
| **Ctrl+B** | Send the command. Enter only adds a new line; it does not send. |
| **Ctrl+Q** | Quit the chat; this also shuts down navigation and bringup |

If a command is ambiguous (e.g. there are several chairs), the agent asks you; answer in the chat as usual. Multi-stop commands run **leg by leg**: the robot must reach the previous leg's goal before it starts the next one.

| Option | Meaning |
|---|---|
| `--dsg FILE.json` | Use another scene-graph file instead of `latest` |
| `--load` | Load that file into Neo4j before starting (deletes the old data) |
| `--controller nav\|mppi\|teb` | Nav2 local controller: DWB (default), MPPI, TEB |
| `--llm openai\|gemini` | LLM to use. Default is OpenAI (gpt-4o-mini) if an OpenAI key exists, otherwise Gemini. |
| `--z-cut 0.4` | Height (m) **above the floor** (the floor is detected in the mesh) at which the mesh is sliced into the 2D map for AMCL. Default 0.4 m. |
| `--no-rviz` | Do not open RViz |
| `--help` | Show a short help |

Example: run an older map with MPPI.
```bash
./nav_chat.sh --dsg ~/hydra_ws/maps/lab_room_20261213_101500/backend/dsg_with_mesh.json --load --controller mppi
```

> **The 2D map for AMCL and the data in Neo4j must come from the same file.** If they differ, the script warns *"Neo4j was loaded from ... but the 2D map for AMCL comes from ..."*. Add `--load` to sync them.

---

## Logs and cleanup

- The logs of each run are in `~/hydra_ws/log/risbot2_runs/<date>_<time>/`: `bringup.log`, `hydra.log`, `nav.log`, `load_scene_graph.log`. On an error, the script prints the path of the log to read.
- When a script exits, even after an error, it shuts down every ROS process it started.

## Common errors

| Message | What to do |
|---|---|
| `ZED error: ...` / `ZED did not open within 60s` | The script stops bringup, reboots the ZED with `/usr/local/zed/tools/ZED_Explorer --reboot`, waits for the ZED to come back on USB, and starts bringup again (at most 2 times). Nothing to do. |
| `ZED still not working after 2 reboot(s)` | Unplug and replug the ZED, use a USB 3 port, and check with `lsusb \| grep -i stereolabs`. The log of each attempt is in `bringup_failed_N.log`. |
| `No permission on /dev/ttyACM0` | Do step 3 of Setup |
| `Hokuyo LiDAR not reachable` | Check the network cable and `ping 192.168.44.10`. The IP is set in `urg_node2/config/params_ether.yaml`. |
| `Neo4j is empty` | Run `map_and_load.sh`, or `nav_chat.sh --load --dsg FILE` |
| `Scene graph not found: .../maps/latest/...` | There is no map yet. Run `map_and_load.sh` first. |
| `The graph is empty` | Hydra saw nothing. Map again, drive longer and point the camera at objects. |
| `No Room layer` | Only a warning. Commands that name a room (R1, R2...) will not work; object commands still work. |
| `No TF map -> base_link yet` | Set the robot's pose with 2D Pose Estimate in RViz |
| `No LLM key` | Add the key to `~/.heracles_env` (step 2 of Setup) |

## Environment variables (optional)

| Variable | Default |
|---|---|
| `RISBOT2_WS` | `~/hydra_ws` |
| `RISBOT2_MAPS_DIR` | `~/hydra_ws/maps` |
| `RISBOT2_LOG_DIR` | `~/hydra_ws/log/risbot2_runs` |
| `ZED_OPEN_TIMEOUT` | `60`: seconds to wait for the ZED to open on each attempt |
| `ZED_MAX_REBOOTS` | `2`: number of ZED reboots before giving up |
| `NEO4J_CONTAINER` | The first container whose image is `neo4j` |
| `HERACLES_NEO4J_URI` / `_USERNAME` / `_PASSWORD` | `neo4j://127.0.0.1:7687` / `neo4j` / `neo4j_pw` |
