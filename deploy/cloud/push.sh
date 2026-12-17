#!/usr/bin/env bash
# 从本地 Mac 增量推送代码到云服务器（无需云端访问 GitHub）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

TARGET=""
APP_DIR="/opt/aistock4a"
APP_USER="aistock"
SSH_PORT="22"
APP_PORT="8100"
INIT_DATA=0
INSTALL_DEPS=0
NO_RESTART=0
PYPI_INDEX="https://mirrors.cloud.tencent.com/pypi/simple"

usage() {
  cat <<'EOF'
用法：
  bash deploy/cloud/push.sh <user@公网IP> [选项]

选项：
  --init-data       首次部署时同步本地 backend/data（不删除远端已有文件，跳过 logs/cache）
  --install-deps    同步后在云端执行 pip install（腾讯云 PyPI 镜像）
  --no-restart      仅同步文件，不重启 aistock4a 服务
  --ssh-port <端口> SSH 端口（默认 22）
  --app-dir <目录>  远端目录（默认 /opt/aistock4a）
  --user <用户>     远端运行用户（默认 aistock）
  --app-port <端口> 远端后端健康检查端口（默认 8100）
  -h, --help        显示帮助
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --init-data) INIT_DATA=1; shift ;;
    --install-deps) INSTALL_DEPS=1; shift ;;
    --no-restart) NO_RESTART=1; shift ;;
    --ssh-port) SSH_PORT="${2:-}"; shift 2 ;;
    --app-dir) APP_DIR="${2:-}"; shift 2 ;;
    --user) APP_USER="${2:-}"; shift 2 ;;
    --app-port) APP_PORT="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "未知参数：$1" >&2; usage; exit 2 ;;
    *)
      if [ -z "$TARGET" ]; then TARGET="$1"; shift
      else echo "多余参数：$1" >&2; usage; exit 2; fi
      ;;
  esac
done

if [ -z "$TARGET" ]; then
  echo "请指定 SSH 目标，例如 root@1.2.3.4" >&2
  usage
  exit 2
fi

SSH_OPTS=(-p "$SSH_PORT" -o StrictHostKeyChecking=accept-new)
RSYNC_SSH="ssh -p ${SSH_PORT} -o StrictHostKeyChecking=accept-new"
REMOTE_USER="${TARGET%%@*}"
SUDO_PREFIX=""
RSYNC_EXTRA=()
if [ "$REMOTE_USER" != "root" ]; then
  SUDO_PREFIX="sudo "
  RSYNC_EXTRA=(--rsync-path="sudo rsync")
fi

echo "[1/3] 确保远端目录存在..."
ssh "${SSH_OPTS[@]}" "$TARGET" "${SUDO_PREFIX}mkdir -p '${APP_DIR}/backend' '${APP_DIR}/frontend' '${APP_DIR}/deploy/cloud'"

echo "[2/3] 增量同步代码与配置..."
rsync -az --delete \
  -e "$RSYNC_SSH" ${RSYNC_EXTRA[@]+"${RSYNC_EXTRA[@]}"} \
  --exclude='data/' \
  --exclude='__pycache__/' \
  --exclude='*.pyc' \
  --exclude='.DS_Store' \
  --exclude='.env' \
  "${REPO_ROOT}/backend/" "${TARGET}:${APP_DIR}/backend/"

rsync -az --delete \
  -e "$RSYNC_SSH" ${RSYNC_EXTRA[@]+"${RSYNC_EXTRA[@]}"} \
  --exclude='ops-config.*.json' \
  --exclude='.DS_Store' \
  "${REPO_ROOT}/frontend/" "${TARGET}:${APP_DIR}/frontend/"

rsync -az \
  -e "$RSYNC_SSH" ${RSYNC_EXTRA[@]+"${RSYNC_EXTRA[@]}"} \
  "${REPO_ROOT}/requirements.txt" \
  "${REPO_ROOT}/requirements-scheduler.txt" \
  "${REPO_ROOT}/requirements-marketdb.txt" \
  "${REPO_ROOT}/.env.example" \
  "${TARGET}:${APP_DIR}/"

rsync -az \
  -e "$RSYNC_SSH" ${RSYNC_EXTRA[@]+"${RSYNC_EXTRA[@]}"} \
  "${REPO_ROOT}/deploy/cloud/" "${TARGET}:${APP_DIR}/deploy/cloud/"

if [ "$INIT_DATA" -eq 1 ] && [ -d "${REPO_ROOT}/backend/data" ]; then
  echo "同步本地 backend/data（不删除远端文件）..."
  rsync -az \
    -e "$RSYNC_SSH" ${RSYNC_EXTRA[@]+"${RSYNC_EXTRA[@]}"} \
    --exclude='logs/' \
    --exclude='cache/' \
    --exclude='.DS_Store' \
    "${REPO_ROOT}/backend/data/" "${TARGET}:${APP_DIR}/backend/data/"
fi

echo "[3/3] 修正权限并收尾..."
REMOTE_CMD="if id -u '${APP_USER}' >/dev/null 2>&1; then ${SUDO_PREFIX}chown -R '${APP_USER}:${APP_USER}' '${APP_DIR}'; fi"
if [ "$INSTALL_DEPS" -eq 1 ]; then
  REMOTE_CMD="${REMOTE_CMD} && ${SUDO_PREFIX}'${APP_DIR}/.venv/bin/pip' install -r '${APP_DIR}/requirements.txt' -r '${APP_DIR}/requirements-scheduler.txt' -i '${PYPI_INDEX}'"
fi
if [ "$NO_RESTART" -eq 0 ]; then
  REMOTE_CMD="${REMOTE_CMD} && if systemctl list-unit-files aistock4a.service >/dev/null 2>&1; then ${SUDO_PREFIX}systemctl restart aistock4a && sleep 2 && curl -sS --max-time 5 'http://127.0.0.1:${APP_PORT}/api/health' && echo ''; else echo '未检测到 aistock4a.service，跳过重启。'; fi"
fi
ssh "${SSH_OPTS[@]}" "$TARGET" "$REMOTE_CMD"
echo "推送完成。"
