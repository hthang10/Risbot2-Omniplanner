# Script chạy RISBot2: lập bản đồ 3DSG và điều hướng bằng ngôn ngữ

| File | Dùng để |
|---|---|
| `map_and_load.sh` | Bật robot + Hydra, lái robot lập bản đồ, lưu scene graph, nạp vào Neo4j |
| `nav_chat.sh` | Bật robot + navigation (AMCL, Omniplanner, Nav2), mở khung chat để ra lệnh bằng tiếng Việt |
| `common.sh` | Hàm dùng chung cho hai script trên. **Không chạy trực tiếp.** |

Quy trình: **chạy `map_and_load.sh` một lần cho mỗi khu vực, rồi chạy `nav_chat.sh` mỗi lần muốn điều khiển robot.**

---

## Chuẩn bị (làm một lần)

1. **Build workspace:**
   ```bash
   cd ~/hydra_ws && colcon build
   ```
2. **Khóa API của LLM** đặt trong `~/.heracles_env`. File này không được commit.
   ```bash
   export HERACLES_OPENAI_API_KEY="sk-..."  # OpenAI gpt-4o-mini (mặc định)
   export OPENAI_API_KEY="$HERACLES_OPENAI_API_KEY"
   export HERACLES_GEMINI_API_KEY="..."     # Gemini (tùy chọn, dùng với --llm gemini)
   ```
3. **Quyền cổng Arduino** (`/dev/ttyACM0`):
   ```bash
   sudo usermod -aG dialout $USER
   ```
   Sau đó đăng xuất rồi đăng nhập lại. Kiểm tra bằng `getent group dialout`: kết quả phải có tên bạn.
4. **Neo4j** chạy bằng Docker ở cổng 7687, tài khoản `neo4j / neo4j_pw`. Script tự tìm container có image `neo4j` và tự bật nếu nó đang tắt. Nếu máy chưa có container nào:
   ```bash
   docker compose -f ~/hydra_ws/src/Risbot2-Omniplanner/heracles/docker/docker-compose.yaml up -d neo4j
   ```
5. **Cắm đủ cảm biến:** ZED 2 (USB 3), Hokuyo (Ethernet, IP `192.168.44.10`), Arduino (`/dev/ttyACM0`).

Không cần `source` gì trước khi chạy script, vì script tự nạp ROS 2, workspace và `~/.heracles_env`.

```bash
cd ~/hydra_ws/src/Risbot2-Omniplanner/scripts
```

---

## 1. `map_and_load.sh`: lập bản đồ và nạp vào Neo4j

```bash
./map_and_load.sh --name phong_lab
```

Script lần lượt làm các bước sau:

1. Bật bringup (ZED, LiDAR, EKF, động cơ), chờ camera mở. Nếu ZED báo lỗi hoặc quá 60 s chưa mở, script tự reboot ZED rồi thử lại (tối đa 2 lần).
2. Bật Hydra, chờ Hydra chạy.
3. Báo **"Mapping. Drive the robot around the area now."** Mở terminal khác và lái robot đi quanh khu vực:
   ```bash
   source ~/hydra_ws/install/setup.bash
   ros2 run risbot2_teleop teleop_keyboard
   ```
   Lái chậm, quay camera về phía các đồ vật để Hydra nhận diện được chúng.
4. Lái xong thì quay lại terminal của script, **nhấn Enter** (hoặc Ctrl+C **một lần**).
5. Hydra dừng và lưu scene graph. Với bản đồ lớn, bước này có thể mất tới 1 phút. **Không nhấn Ctrl+C thêm lần nữa**, vì làm vậy có thể khiến file lưu bị hỏng.
6. Script in số vật thể và place trong bản đồ, rồi hỏi **"Replace ALL of it with this map? [y/N]"**. Gõ `y` để nạp vào Neo4j. Bước này **xóa toàn bộ dữ liệu cũ trong Neo4j**.

| Tùy chọn | Ý nghĩa |
|---|---|
| `--name TEN` | Tên thư mục bản đồ (mặc định `map`) |
| `--no-load` | Chỉ lập và lưu bản đồ, không đụng tới Neo4j |
| `--yes`, `-y` | Nạp vào Neo4j mà không hỏi lại |
| `--no-rviz` | Không mở RViz / Hydra visualizer |
| `--help` | Xem hướng dẫn ngắn |

**Kết quả:**
- Mỗi lần chạy lưu vào một thư mục riêng, `~/hydra_ws/maps/<tên>_<ngày>_<giờ>/`, nên bản đồ cũ không bao giờ bị ghi đè. File chính là `backend/dsg_with_mesh.json`.
- `~/hydra_ws/maps/latest` luôn trỏ tới bản đồ mới nhất.
- Nếu bản đồ rỗng (0 vật thể và 0 place), script **không nạp** vào Neo4j. Khi đó lập lại bản đồ và lái lâu hơn.

---

## 2. `nav_chat.sh`: điều hướng bằng ngôn ngữ

```bash
./nav_chat.sh
```

Script lần lượt làm các bước sau:

1. Kiểm tra khóa API, file scene graph (mặc định `~/hydra_ws/maps/latest`) và dữ liệu trong Neo4j.
2. Bật bringup, rồi navigation: AMCL trên bản đồ 2D cắt từ scene graph, Omniplanner, Nav2 và cầu nối giữa chúng.
3. Chờ Omniplanner sẵn sàng, kiểm tra `/scan`, `/dev/ttyACM0`, TF `map → base_link`, rồi in cảnh báo nếu thiếu thứ gì.
4. Mở khung chat ChatDSG.

**Trước khi ra lệnh:** trong RViz (Fixed Frame = `map`), dùng **2D Pose Estimate** để đặt đúng vị trí và hướng hiện tại của robot. Nếu bỏ qua bước này, AMCL sẽ coi robot đang ở `(0, 0)`.

**Trong khung chat:**

| Phím | Tác dụng |
|---|---|
| Gõ chữ | Soạn lệnh, ví dụ: *"Đi tới cái thùng rác"*, *"Đi đến cái cửa rồi quay về cái hộp"* |
| **Ctrl+B** | Gửi lệnh. Enter chỉ xuống dòng, không gửi. |
| **Ctrl+Q** | Thoát chat, đồng thời tắt navigation và bringup |

Nếu lệnh mơ hồ (ví dụ có nhiều cái ghế), tác tử sẽ hỏi lại; trả lời trong chat như bình thường. Lệnh nhiều điểm được thực hiện **từng chặng**: robot phải tới đích của chặng trước thì mới nhận chặng sau.

| Tùy chọn | Ý nghĩa |
|---|---|
| `--dsg FILE.json` | Dùng file scene graph khác thay cho `latest` |
| `--load` | Nạp file đó vào Neo4j trước khi chạy (xóa dữ liệu cũ) |
| `--controller nav\|mppi\|teb` | Bộ điều khiển cục bộ của Nav2: DWB (mặc định), MPPI, TEB |
| `--llm openai\|gemini` | Chọn LLM. Mặc định là OpenAI (gpt-4o-mini) nếu có khóa OpenAI, nếu không thì dùng Gemini. |
| `--z-cut 0.4` | Độ cao (m) **tính từ sàn** (sàn tự phát hiện trong mesh) để cắt mesh thành bản đồ 2D cho AMCL. Mặc định 0.4 m. |
| `--no-rviz` | Không mở RViz |
| `--help` | Xem hướng dẫn ngắn |

Ví dụ: chạy lại một bản đồ cũ với MPPI.
```bash
./nav_chat.sh --dsg ~/hydra_ws/maps/phong_lab_20261213_101500/backend/dsg_with_mesh.json --load --controller mppi
```

> **Bản đồ 2D cho AMCL và dữ liệu trong Neo4j phải cùng một file.** Nếu hai cái khác nhau, script sẽ cảnh báo *"Neo4j was loaded from ... but the 2D map for AMCL comes from ..."*. Khi đó thêm `--load` để đồng bộ.

---

## Log và dọn dẹp

- Log của mỗi lần chạy nằm ở `~/hydra_ws/log/risbot2_runs/<ngày>_<giờ>/`: `bringup.log`, `hydra.log`, `nav.log`, `load_scene_graph.log`. Khi có lỗi, script in đường dẫn tới log cần xem.
- Khi script kết thúc, kể cả khi bị lỗi, nó tự tắt các tiến trình ROS mà nó đã bật.

## Lỗi thường gặp

| Thông báo | Cách xử lý |
|---|---|
| `ZED error: ...` / `ZED did not open within 60s` | Script tự tắt bringup, reboot ZED bằng `/usr/local/zed/tools/ZED_Explorer --reboot`, chờ ZED xuất hiện lại trên USB rồi chạy lại bringup (tối đa 2 lần). Không cần làm gì thêm. |
| `ZED still not working after 2 reboot(s)` | Rút ra cắm lại ZED, dùng cổng USB 3, kiểm tra bằng `lsusb \| grep -i stereolabs`. Log từng lần thử nằm trong `bringup_failed_N.log`. |
| `No permission on /dev/ttyACM0` | Làm bước 3 ở phần Chuẩn bị |
| `Hokuyo LiDAR not reachable` | Kiểm tra cáp mạng và `ping 192.168.44.10`. IP cấu hình nằm trong `urg_node2/config/params_ether.yaml`. |
| `Neo4j is empty` | Chạy `map_and_load.sh`, hoặc `nav_chat.sh --load --dsg FILE` |
| `Scene graph not found: .../maps/latest/...` | Chưa có bản đồ nào. Chạy `map_and_load.sh` trước. |
| `The graph is empty` | Hydra không thấy gì. Lập lại bản đồ, lái lâu hơn và quay camera về phía đồ vật. |
| `No Room layer` | Chỉ là cảnh báo. Lệnh nêu tên phòng (R1, R2...) sẽ không dùng được; lệnh theo vật thể vẫn chạy. |
| `No TF map -> base_link yet` | Đặt vị trí robot bằng 2D Pose Estimate trong RViz |
| `No LLM key` | Thêm khóa vào `~/.heracles_env` (bước 2 ở phần Chuẩn bị) |

## Biến môi trường (tùy chọn)

| Biến | Mặc định |
|---|---|
| `RISBOT2_WS` | `~/hydra_ws` |
| `RISBOT2_MAPS_DIR` | `~/hydra_ws/maps` |
| `RISBOT2_LOG_DIR` | `~/hydra_ws/log/risbot2_runs` |
| `ZED_OPEN_TIMEOUT` | `60`: số giây chờ ZED mở mỗi lần thử |
| `ZED_MAX_REBOOTS` | `2`: số lần reboot ZED trước khi dừng hẳn |
| `NEO4J_CONTAINER` | Container đầu tiên có image `neo4j` |
| `HERACLES_NEO4J_URI` / `_USERNAME` / `_PASSWORD` | `neo4j://127.0.0.1:7687` / `neo4j` / `neo4j_pw` |
