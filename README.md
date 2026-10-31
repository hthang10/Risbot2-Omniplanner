# Integration of 3D Scene Graphs into Robot Navigation Using Natural Language in Dynamic Environments

[![ROS2 Humble](https://img.shields.io/badge/ROS2-Humble-blue)](https://docs.ros.org/en/humble/index.html)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

---

## Kiến trúc trên RISBot2

```
Người dùng ─► ChatDSG (heracles_agents) ─► bộ kiểm tra goal ─► bộ điều phối tuần tự
                 │ ▲ Cypher                                        │ PddlGoalMsgList     ▲ Processing/Idle
                 ▼ │                                               ▼                     │ + TF map→base_link
               Neo4j (bolt 7687) ─► heracles_publisher ─► OmniPlanner (global, Fast Downward / GotoPoints)
                                                                   │ nav_msgs/Path (adaptor "phoenix")
                                                                   ▼
                                                   omniplanner_nav2_bridge ─► Nav2 controller_server (MPPI)
                                                                                     │ /cmd_vel
                                                                                     ▼
                                                                  risbot2_node → Arduino → động cơ bước
Định vị: AMCL trên occupancy grid 2D cắt từ mesh của DSG (dsg_mesh_to_2d_map_node) + /scan
TF:      map ─(AMCL)→ odom ─(EKF, ZED2 VO)→ base_footprint ─(URDF)→ base_link
```

| Thành phần | Vai trò | Nằm ở |
|---|---|---|
| Global planner | OmniPlanner: PDDL (Fast Downward) cho ChatDSG, GotoPoints để thử trực tiếp | `Omniplanner/`, cấu hình `risbot2_navigation2/param/risbot2_omniplanner.yaml` |
| Local planner | Nav2 `controller_server` với MPPI | `risbot2_navigation2/param/risbot2_mppi.yaml` |
| Định vị | AMCL trên bản đồ 2D cắt từ scene graph + laser scan 2D | `risbot2_3dsg_mppi_nav.launch.py` |
| Cầu nối | Path của OmniPlanner → action `FollowPath`; phát trạng thái chặng | `risbot2_node/scripts/omniplanner_nav2_bridge.py` |
| Tác tử ngôn ngữ | ChatDSG: Cypher, `find_objects`, bộ kiểm tra goal, bộ điều phối tuần tự | `heracles_agents/` |

TF tree và các khung (`map`, `odom`, `base_footprint`, `base_link`) giữ nguyên như bản RISBot2 trước đó.

---

## Chạy

Chạy theo thứ tự, mỗi bước một terminal. Ví dụ dưới đây dùng DSG có sẵn của RISBot2; thay `DSG` bằng file
của bạn nếu cần, nhưng **bước 1 và bước 3 phải dùng cùng một file**.

```bash
DSG=~/robot_ws/src/omni2/Risbot2-Omniplanner/heracles/heracles/examples/scene_graphs/backend/dsg_with_mesh.json
```

### 1. Bật Neo4j và load scene graph

```bash
cd ~/robot_ws/src/omni2/Risbot2-Omniplanner/heracles
docker compose -f docker/docker-compose.yaml up -d neo4j        # bolt 7687, tài khoản neo4j / neo4j_pw

docker compose -f docker/docker-compose.yaml run --rm \
    -v "$(realpath "$DSG")":/custom_dsg.json:ro \
    --entrypoint python3 cli \
    /heracles/examples/load_scene_graph.py \
    --scene_graph /custom_dsg.json --neo4j_uri neo4j://neo4j:7687
```

### 2. Bật phần cứng RISBot2

```bash
ros2 launch risbot2_bringup robot_wzed.launch.py
```

### 3. Navigation: AMCL + OmniPlanner + MPPI + cầu nối

```bash
ros2 launch risbot2_navigation2 risbot2_3dsg_mppi_nav.launch.py dsg_filepath:=$DSG
```

Sau khi RViz mở, dùng **2D Pose Estimate** (Fixed Frame = `map`) đặt đúng vị trí ban đầu của robot.
Kiểm tra: `ros2 run tf2_ros tf2_echo map base_link` phải ra tọa độ khớp với vị trí thật.

### 4. Mở ChatDSG

```bash
cd ~/robot_ws/src/omni2/Risbot2-Omniplanner
./run_chatdsg_robot.sh            # OpenAI GPT-4o-mini (HERACLES_OPENAI_API_KEY)
./run_chatdsg_robot.sh --gemini   # Gemini (HERACLES_GEMINI_API_KEY)
```

Gộp bước 1 và 4: `./run_chatdsg_robot.sh --scene-graph $DSG` nạp DSG vào Neo4j rồi mở chat
(Neo4j vẫn phải được bật trước).

Khóa API đặt trong `~/.heracles_env`, không commit file này:

```bash
export HERACLES_OPENAI_API_KEY="sk-..."       # hoặc
export HERACLES_GEMINI_API_KEY="..."
export RISBOT2_WS_SETUP=~/hydra_ws/install/setup.bash   # nếu workspace không ở ~/hydra_ws
```

`RISBOT2_DSG_FILEPATH` trong môi trường thay cho tham số `dsg_filepath` của launch.

**Phụ thuộc thêm so với bản trước:**
- `fast-downward` trong `PATH` của `omniplanner_node`. Planner PDDL cần nó; GotoPoints thì không.
- Build `heracles_agents` trong cùng workspace (`colcon build`).
- Thư viện Python: `pip install pydantic-settings plum-dispatch lark tiktoken textual neo4j openai google-genai`.
- `run_chatdsg_robot.sh` nạp `~/hydra_ws/install/setup.bash`; đặt `RISBOT2_WS_SETUP` nếu workspace ở chỗ khác.

**Thử điều hướng không cần LLM:**

```bash
ros2 topic pub --once /omniplanner_node/goto_points_planner/goto_points_goal \
    omniplanner_msgs/msg/GotoPointsGoalMsg "{robot_id: 'risbot2', point_names_to_visit: ['O(15)']}"   # hoặc '1.0,0.5' (tọa độ map)
ros2 topic pub --once /omniplanner_node/multirobot_region_rearrange_objects_pddl/pddl_goal \
    omniplanner_msgs/msg/PddlGoalMsgList "{single_robot_goals: [{robot_id: 'risbot2', pddl_goal: '(visited-object o15)'}]}"
ros2 topic echo /omniplanner_nav2_bridge/node_status --field notes   # Processing ... → Idle (last result: succeeded)
```

**Dừng robot ngay:** `ros2 topic pub --once /omniplanner_nav2_bridge/cancel std_msgs/msg/Empty "{}"`

---

## Tính năng tích hợp từ omniplanner-chatdsg-thesis

- **Bộ điều phối tuần tự** (`execute_sequential_pddl_plan`): tách goal thành từng chặng theo thứ tự trong câu
  lệnh, gửi từng chặng, chờ cầu nối báo `Idle`, kiểm tra vị trí bằng TF `map → base_link` (đúng phòng, hoặc
  cách vật thể ≤ 1,5 m), dừng chuỗi khi một chặng thất bại.
- **Bộ kiểm tra goal** (`goal_guard.py`): chặn goal PDDL thiếu vật thể/phòng đã nêu, sai thứ tự, hoặc chứa phòng
  cấm, rồi trả `GOAL_REJECTED` kèm lý do để tác tử sửa. Áp dụng cho cả OpenAI và Gemini.
- **`find_objects`**: tìm vật thể theo lớp, tên, phòng, chất liệu và quyết định đi ngay, chọn vật gần nhất, hay hỏi lại.
- **Đường vòng tránh phòng cấm** ở tầng ngôn ngữ (`shortestPath` loại phòng cấm trong Neo4j).
- **`get_robot_location`** đọc vị trí từ TF; trên robot thật không đoán phòng khi không có TF.
- Benchmark của đồ án (`heracles_agents/examples/chatdsg/run_*_benchmark.py`) chỉ dành cho FakeSpot, không chạy trên RISBot2.

### Giới hạn với scene graph hiện có

`heracles/heracles/examples/scene_graphs/backend/dsg_with_mesh.json` (thu bằng Hydra trên RISBot2) có 10 vật thể và
8 MeshPlace nhưng **không có tầng phòng (ROOMS)**. Với DSG này:

- Đi tới vật thể hoạt động: `(visited-object oN)`, `find_objects`. Khi có nhiều ứng viên mà không biết phòng,
  tác tử hỏi lại thay vì tự chọn.
- Các lệnh theo phòng không dùng được: "đi tới phòng X", "đi qua X rồi tới Y", "tránh phòng X". Cần DSG có phòng
  (bật phát hiện phòng của Hydra, hoặc thêm node `Room` cùng quan hệ `CONTAINS` và `ROOM_CONNECTED` vào Neo4j),
  cùng `semantic_aliases` tiếng Việt như mẫu Building 45 của đồ án.

### An toàn

- Phòng cấm chỉ được xử lý ở tầng ngôn ngữ. MPPI chỉ tránh vật cản mà laser thấy.
- Khi không tra được TF `map → base_link`, OmniPlanner từ chối lập kế hoạch thay vì lập từ gốc tọa độ (0, 0).
- Đừng tin câu "đã hoàn thành" của LLM. Kết quả thật là `status` của từng chặng do bộ điều phối trả về.
- Goal vật thể dẫn tới tâm vật thể, nên MPPI có thể dừng trước vật thể và báo `aborted`. Bộ điều phối vẫn
  tính chặng là tới nơi nếu robot cách tâm vật thể ≤ 1,5 m.

---

## Thay đổi so với bản trước

| File | Thay đổi |
|---|---|
| `risbot2_navigation2/param/risbot2_omniplanner.yaml` | Thêm planner `multirobot_region_rearrange_objects_pddl`. Trước đây ChatDSG gửi goal PDDL tới topic này nhưng không có planner nào nhận |
| `risbot2_node/scripts/omniplanner_nav2_bridge.py` | Phát `~/node_status`, nhận `~/cancel`, chèn điểm cho Path (`path_resolution`, mặc định 0,1 m), tùy chọn `orient_along_path` (mặc định tắt, giữ yaw 0 như trước), sửa lỗi xóa nhầm goal handle. Tên node, topic, QoS, controller `FollowPath` giữ nguyên |
| `risbot2_3dsg_mppi_nav.launch.py` | Tham số `z_cut` có tác dụng (trước bị cố định 0,5). Thêm `path_resolution`, `orient_along_path`. `dsg_filepath` đọc được từ `RISBOT2_DSG_FILEPATH` |
| `Omniplanner/.../omniplanner_node.py`, `goto_points.py` | Không lập kế hoạch khi thiếu pose robot (trước đây mặc định [0, 0, 0, 0]); không gọi `on_plan_compiled` khi lập kế hoạch lỗi |
| `heracles/.../graph_interface.py` | Chịu được node thiếu `name`, `class`, `center`, `bbox` khi đọc từ Neo4j |
| `heracles_agents/` (mới) | Tác tử của đồ án, mặc định cho RISBot2 (`robot_profile.py`), tích hợp sẵn provider Gemini |
| `run_chatdsg_robot.sh` (mới) | Chạy ChatDSG trực tiếp với ROS 2 |
| `heracles/run_chatdsg.sh` | Bỏ khóa Gemini ghi cứng; đọc từ môi trường hoặc `~/.heracles_env` |
| `heracles/docker/register_gemini_provider.py` | Luồng ChatDSG cũ trong Docker chỉ gửi GotoPoints như trước, không gửi thêm goal PDDL (tránh hai kế hoạch cho một lệnh) |
