#!/usr/bin/env bash
###############################################################################
# run_chatdsg.sh
# ─────────────────────────────────────────────────────────────────────────────
# All-in-One: Neo4j → Load Scene Graph → ChatDSG
#
# Cách dùng:
#   ./run_chatdsg.sh                                # scene graph mặc định (dsg_with_mesh.json)
#   ./run_chatdsg.sh /đường/dẫn/tới/my_dsg.json    # scene graph tùy chọn
###############################################################################
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_FILE="${SCRIPT_DIR}/docker/docker-compose.yaml"

# Scene graph: tham số dòng lệnh hoặc file mặc định
DEFAULT_DSG="${SCRIPT_DIR}/heracles/examples/scene_graphs/frontend/dsg_with_mesh.json"
CUSTOM_DSG="${1:-}"

# API key: đặt trong môi trường hoặc ~/.heracles_env, không ghi khóa vào mã nguồn
[ -f "$HOME/.heracles_env" ] && source "$HOME/.heracles_env"
if [ -z "${HERACLES_GEMINI_API_KEY:-}" ]; then
    echo "Thiếu HERACLES_GEMINI_API_KEY (export hoặc đặt trong ~/.heracles_env)"
    exit 1
fi
export HERACLES_GEMINI_API_KEY

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
RED='\033[0;31m'
NC='\033[0m'

cleanup() {
    echo ""
    echo -e "${YELLOW}Dừng tất cả containers...${NC}"
    docker compose -f "${COMPOSE_FILE}" down 2>/dev/null || true
    echo -e "${GREEN}✔ Đã dọn dẹp xong!${NC}"
}
trap cleanup EXIT

echo -e "${CYAN}╔══════════════════════════════════════════════════╗${NC}"
echo -e "${CYAN}║        🤖  ChatDSG + Neo4j  All-in-One          ║${NC}"
echo -e "${CYAN}╚══════════════════════════════════════════════════╝${NC}"
echo ""

# ── 1. Khởi động Neo4j ──────────────────────────────────────────────────────
echo -e "${YELLOW}[1/3]${NC} Khởi động Neo4j..."
docker compose -f "${COMPOSE_FILE}" up -d neo4j

echo -ne "      ⏳ Đợi Neo4j healthy"
for i in $(seq 1 30); do
    STATUS=$(docker inspect --format='{{.State.Health.Status}}' \
        "$(docker compose -f "${COMPOSE_FILE}" ps -q neo4j)" 2>/dev/null || echo "starting")
    if [ "$STATUS" = "healthy" ]; then
        echo -e "\r${GREEN}      ✔ Neo4j sẵn sàng! (bolt://localhost:7687)          ${NC}"
        break
    fi
    echo -ne "."
    sleep 1
done
echo ""

# ── 2. Load Scene Graph ─────────────────────────────────────────────────────
echo -e "${YELLOW}[2/3]${NC} Load scene graph vào Neo4j..."

# Build cli image nếu chưa có
docker compose -f "${COMPOSE_FILE}" build cli 2>&1 | tail -1

if [ -n "${CUSTOM_DSG}" ]; then
    # ── Dùng scene graph tùy chọn từ host: mount file vào container ──
    if [ ! -f "${CUSTOM_DSG}" ]; then
        echo -e "${RED}      ✘ Không tìm thấy file: ${CUSTOM_DSG}${NC}"
        exit 1
    fi
    CUSTOM_DSG_ABS="$(realpath "${CUSTOM_DSG}")"
    echo -e "      📄 File: ${CYAN}${CUSTOM_DSG_ABS}${NC}"

    docker compose -f "${COMPOSE_FILE}" run --rm \
        -v "${CUSTOM_DSG_ABS}:/custom_dsg.json:ro" \
        --entrypoint python3 \
        cli \
        /heracles/examples/load_scene_graph.py \
        --scene_graph /custom_dsg.json \
        --neo4j_uri neo4j://neo4j:7687
else
    # ── Dùng scene graph mặc định: frontend/dsg_with_mesh.json ──
    echo -e "      📄 File: ${CYAN}scene_graphs/frontend/dsg_with_mesh.json${NC}"

    docker compose -f "${COMPOSE_FILE}" run --rm \
        --entrypoint python3 \
        cli \
        /heracles/examples/load_scene_graph.py \
        --scene_graph /heracles/examples/scene_graphs/frontend/dsg_with_mesh.json \
        --neo4j_uri neo4j://neo4j:7687
fi

echo -e "${GREEN}      ✔ Scene graph đã load xong!${NC}"
echo ""

# ── 3. Chạy ChatDSG ─────────────────────────────────────────────────────────
echo -e "${YELLOW}[3/3]${NC} Khởi động ChatDSG..."
echo -e "      🤖 Model: Gemini 3.6 Flash | Robot: risbot2"
echo -e "      ${CYAN}Nhập lệnh điều khiển robot. Ctrl+C để thoát.${NC}"
echo -e "${CYAN}──────────────────────────────────────────────────────${NC}"
echo ""

docker compose -f "${COMPOSE_FILE}" run --rm chatdsg
