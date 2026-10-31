"""Thông số của robot mà tác tử ChatDSG điều khiển, đọc từ biến môi trường.

Mặc định là robot thật RISBot2 theo kiến trúc trong omni2:
  - risbot2_3dsg_mppi_nav.launch.py chạy omniplanner_node và omniplanner_nav2_bridge không có namespace;
  - adaptor "phoenix" của Omniplanner tên risbot2, body_frame base_link
    (risbot2_navigation2/param/risbot2_omniplanner.yaml);
  - TF: map (AMCL) -> odom -> base_footprint (EKF) -> base_link (URDF).

    HERACLES_ROBOT_NAME            tên robot trong Omniplanner (robot_id của goal PDDL)
    HERACLES_ROBOT_BASE_FRAME      khung TF thân robot
    HERACLES_TF_REF_FRAMES         các khung tham chiếu thử lần lượt, cách nhau bởi dấu phẩy;
                                   khung đầu tiên phải trùng khung của DSG
    HERACLES_PLANNER_TOPIC         topic PddlGoalMsgList của Omniplanner
    HERACLES_EXECUTOR_STATUS_TOPIC topic NodeInfoMsg của bộ thực thi ("Processing"/"Idle")
    HERACLES_STEP_TIMEOUT_S        thời gian chờ tối đa cho một chặng
    HERACLES_LOCATION_FALLBACK     "none": báo không rõ vị trí khi không có TF; "r1": giả định
                                   phòng R1 của Building 45 (chỉ dùng cho bản mô phỏng FakeSpot)
"""

import os

# Các tên chung chung LLM hay dùng thay cho tên robot thật ("hilbert" là robot mô phỏng trong
# prompt/ví dụ cũ). Với một robot duy nhất, chúng luôn có nghĩa là robot đang dùng.
GENERIC_ROBOT_NAMES = (
    None, "", "robot1", "robot", "robot_0", "robot0", "robot_1", "default", "unknown", "spot", "hilbert",
)

ROBOT_NAME = os.getenv("HERACLES_ROBOT_NAME", "risbot2")
ROBOT_BASE_FRAME = os.getenv("HERACLES_ROBOT_BASE_FRAME", "base_link")
# Chỉ "map": rơi về "odom" sẽ cho tọa độ lệch so với đồ thị cảnh
TF_REF_FRAMES = [
    f.strip() for f in os.getenv("HERACLES_TF_REF_FRAMES", "map").split(",") if f.strip()
]
PLANNER_TOPIC = os.getenv(
    "HERACLES_PLANNER_TOPIC",
    "/omniplanner_node/multirobot_region_rearrange_objects_pddl/pddl_goal",
)
EXECUTOR_STATUS_TOPIC = os.getenv(
    "HERACLES_EXECUTOR_STATUS_TOPIC", "/omniplanner_nav2_bridge/node_status"
)
# RISBot2 (động cơ bước, vx_max 0,18 m/s trong risbot2_mppi.yaml) đi chậm
STEP_TIMEOUT_S = float(os.getenv("HERACLES_STEP_TIMEOUT_S", "180"))
LOCATION_FALLBACK = os.getenv("HERACLES_LOCATION_FALLBACK", "none").strip().lower()


def resolve_robot_name(robot_name):
    """Đổi tên chung chung ("robot", "spot", ...) thành tên robot đang dùng."""
    return ROBOT_NAME if robot_name in GENERIC_ROBOT_NAMES else robot_name
