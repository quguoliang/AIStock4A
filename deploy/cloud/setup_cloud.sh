#!/usr/bin/env bash
# 在 Ubuntu 24.04/26.04 云服务器上部署 AIStock4A（方案 2：HTTPS + 自签 CA + IP SAN + Nginx + systemd）
set -euo pipefail

PUBLIC_IP=""
HTTPS_PORT="18443"
APP_DIR="/opt/aistock4a"
APP_PORT="8100"
APP_USER="aistock"
LEAF_DAYS="${LEAF_DAYS:-395}"
CA_DAYS="${CA_DAYS:-3650}"
PYPI_INDEX="https://mirrors.cloud.tencent.com/pypi/simple"
RENEW_CERT=0
NO_SWAP=0
CERT_DIR="/etc/aistock4a/certs"
SERVICE_NAME="aistock4a"

usage() {
  cat <<'EOF'
用法：
  sudo bash setup_cloud.sh --ip <公网IP> [选项]

选项：
  --ip <IP>           云服务器公网 IP（必填，写入证书 SAN）
  --port <端口>        Nginx 对外 HTTPS 端口（默认 18443，内地未备案建议避开 80/443）
  --app-dir <目录>     项目部署目录（默认 /opt/aistock4a）
  --app-port <端口>    FastAPI 本机监听端口（默认 8100）
  --user <用户>        运行后端的系统用户（默认 aistock）
  --leaf-days <天数>   服务端证书有效期天数（默认 395）
  --renew-cert        仅复用现有根 CA 重新签发服务端证书并重载 Nginx
  --no-swap           不自动创建 2G swapfile
  -h, --help          显示帮助
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --ip) PUBLIC_IP="${2:-}"; shift 2 ;;
    --port) HTTPS_PORT="${2:-}"; shift 2 ;;
    --app-dir) APP_DIR="${2:-}"; shift 2 ;;
    --app-port) APP_PORT="${2:-}"; shift 2 ;;
    --user) APP_USER="${2:-}"; shift 2 ;;
    --leaf-days) LEAF_DAYS="${2:-}"; shift 2 ;;
    --renew-cert) RENEW_CERT=1; shift ;;
    --no-swap) NO_SWAP=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数：$1" >&2; usage; exit 2 ;;
  esac
done

if [ "$(id -u)" -ne 0 ]; then
  echo "请使用 root 或 sudo 运行本脚本。" >&2
  exit 1
fi

if [ -z "$PUBLIC_IP" ]; then
  echo "请通过 --ip 指定云服务器公网 IP。" >&2
  usage
  exit 2
fi

if ! [[ "$PUBLIC_IP" =~ ^[0-9a-fA-F.:]+$ ]]; then
  echo "公网 IP 格式无效：$PUBLIC_IP" >&2
  exit 2
fi

if ! [[ "$HTTPS_PORT" =~ ^[0-9]+$ ]] || [ "$HTTPS_PORT" -lt 1 ] || [ "$HTTPS_PORT" -gt 65535 ]; then
  echo "HTTPS 端口无效：$HTTPS_PORT" >&2
  exit 2
fi

if ! [[ "$APP_PORT" =~ ^[0-9]+$ ]] || [ "$APP_PORT" -lt 1 ] || [ "$APP_PORT" -gt 65535 ]; then
  echo "后端端口无效：$APP_PORT" >&2
  exit 2
fi

generate_certs() {
  mkdir -p "$CERT_DIR"
  chmod 0755 "$CERT_DIR"

  local ca_key="${CERT_DIR}/ca.key"
  local ca_crt="${CERT_DIR}/aistock4a-ca.crt"
  local srv_key="${CERT_DIR}/server.key"
  local srv_csr="${CERT_DIR}/server.csr"
  local srv_crt="${CERT_DIR}/server.crt"
  local ca_ext="${CERT_DIR}/ca.ext"
  local srv_ext="${CERT_DIR}/server.ext"

  if [ ! -f "$ca_key" ] || [ ! -f "$ca_crt" ]; then
    echo "生成私有根 CA（有效期 ${CA_DAYS} 天）..."
    cat > "$ca_ext" <<'EOF'
[req]
distinguished_name = dn
x509_extensions = v3_ca
prompt = no

[dn]
CN = AIStock4A Private Root CA
O = AIStock4A

[v3_ca]
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always,issuer
basicConstraints = critical, CA:TRUE, pathlen:0
keyUsage = critical, digitalSignature, cRLSign, keyCertSign
EOF
    openssl req -x509 -newkey rsa:4096 -nodes -sha256 \
      -days "$CA_DAYS" \
      -keyout "$ca_key" \
      -out "$ca_crt" \
      -config "$ca_ext"
    chmod 0600 "$ca_key"
    chmod 0644 "$ca_crt"
    rm -f "$ca_ext"
  else
    echo "复用已有根 CA：${ca_crt}"
  fi

  echo "签发服务端证书（IP SAN: ${PUBLIC_IP}，有效期 ${LEAF_DAYS} 天）..."
  cat > "$srv_ext" <<EOF
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid, issuer
subjectAltName = IP:${PUBLIC_IP}
EOF

  openssl req -newkey rsa:2048 -nodes \
    -keyout "$srv_key" \
    -out "$srv_csr" \
    -subj "/CN=${PUBLIC_IP}/O=AIStock4A"

  openssl x509 -req -sha256 \
    -in "$srv_csr" \
    -CA "$ca_crt" \
    -CAkey "$ca_key" \
    -CAcreateserial \
    -out "$srv_crt" \
    -days "$LEAF_DAYS" \
    -extfile "$srv_ext"

  chmod 0600 "$srv_key"
  chmod 0644 "$srv_crt"
  rm -f "$srv_csr" "$srv_ext"

  openssl verify -CAfile "$ca_crt" "$srv_crt"
}

if [ "$RENEW_CERT" -eq 1 ]; then
  generate_certs
  nginx -t
  systemctl reload nginx
  echo "证书已续期并重载 Nginx（根 CA 未变，客户端无需重新信任）。"
  exit 0
fi

echo "[1/7] 检查时区与 Swap..."
if command -v timedatectl >/dev/null 2>&1; then
  timedatectl set-timezone Asia/Shanghai || true
fi

if [ "$NO_SWAP" -eq 0 ] && [ ! -f /swapfile ]; then
  MEM_MB="$(awk '/MemTotal/ {printf "%d", $2/1024}' /proc/meminfo 2>/dev/null || echo 0)"
  if [ "$MEM_MB" -gt 0 ] && [ "$MEM_MB" -lt 3500 ]; then
    echo "检测到内存 ${MEM_MB} MB，创建 2G /swapfile..."
    fallocate -l 2G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
    chmod 0600 /swapfile
    mkswap /swapfile >/dev/null
    swapon /swapfile
    if ! grep -q '^/swapfile ' /etc/fstab; then
      echo '/swapfile none swap sw 0 0' >> /etc/fstab
    fi
  fi
fi

echo "[2/7] 安装系统依赖..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip nginx openssl rsync curl

echo "[3/7] 准备用户与目录（${APP_USER}, ${APP_DIR}）..."
if ! id -u "$APP_USER" >/dev/null 2>&1; then
  useradd --system --create-home --home-dir "/home/${APP_USER}" --shell /usr/sbin/nologin "$APP_USER"
fi
mkdir -p "${APP_DIR}/backend/data/logs"
if [ ! -f "${APP_DIR}/backend/main.py" ]; then
  echo "未在 ${APP_DIR}/backend/main.py 找到代码。请先在本地运行 deploy/cloud/push.sh root@${PUBLIC_IP} --no-restart。" >&2
  exit 1
fi

echo "[4/7] 创建 Python 虚拟环境并安装依赖..."
if [ ! -d "${APP_DIR}/.venv" ]; then
  python3 -m venv "${APP_DIR}/.venv"
fi
"${APP_DIR}/.venv/bin/pip" install --upgrade pip -i "$PYPI_INDEX" --quiet || true
"${APP_DIR}/.venv/bin/pip" install -r "${APP_DIR}/requirements.txt" -r "${APP_DIR}/requirements-scheduler.txt" -i "$PYPI_INDEX" \
  || "${APP_DIR}/.venv/bin/pip" install -r "${APP_DIR}/requirements.txt" -r "${APP_DIR}/requirements-scheduler.txt"

echo "[5/7] 准备 .env 配置..."
ENV_FILE="${APP_DIR}/.env"
TEMPLATE="${APP_DIR}/deploy/cloud/env.cloud.example"
if [ ! -f "$ENV_FILE" ]; then
  cp "$TEMPLATE" "$ENV_FILE"
  RAND_SECRET="$(openssl rand -hex 32)"
  sed -i "s|^JWT_SECRET=.*|JWT_SECRET=${RAND_SECRET}|" "$ENV_FILE"
  sed -i "s|^ASTOCK_OPS_TAG=.*|ASTOCK_OPS_TAG=${HTTPS_PORT}|" "$ENV_FILE"
  sed -i "s|^PORT=.*|PORT=${APP_PORT}|" "$ENV_FILE"
  echo "已创建 ${ENV_FILE} 并自动生成 JWT_SECRET。"
fi
chown -R "${APP_USER}:${APP_USER}" "$APP_DIR"
chmod 0600 "$ENV_FILE"

echo "[6/7] 生成自签 CA / HTTPS 证书并配置 Nginx..."
generate_certs

cat > /etc/nginx/conf.d/aistock4a-ratelimit.conf <<'EOF'
limit_req_zone $binary_remote_addr zone=aistock_login:10m rate=10r/m;
EOF

if [[ "$PUBLIC_IP" == *:* ]]; then
  LISTEN_DIRECTIVE="listen [::]:${HTTPS_PORT} ssl http2;"
else
  LISTEN_DIRECTIVE="listen ${HTTPS_PORT} ssl http2;"
fi

cat > /etc/nginx/sites-available/aistock4a <<EOF
server {
    ${LISTEN_DIRECTIVE}
    server_name _;

    ssl_certificate     ${CERT_DIR}/server.crt;
    ssl_certificate_key ${CERT_DIR}/server.key;
    ssl_protocols       TLSv1.2 TLSv1.3;
    ssl_prefer_server_ciphers off;
    ssl_session_cache   shared:SSL:10m;
    ssl_session_timeout 10m;

    client_max_body_size 16m;

    gzip on;
    gzip_vary on;
    gzip_min_length 1024;
    gzip_comp_level 5;
    gzip_types text/plain text/css text/javascript application/javascript application/json image/svg+xml;

    location = /static/echarts.min.js {
        proxy_pass http://127.0.0.1:${APP_PORT};
        proxy_set_header Host \$http_host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        expires 7d;
        add_header Cache-Control "public, max-age=604800";
    }

    location = /api/auth/login {
        limit_req zone=aistock_login burst=8 nodelay;
        limit_req_status 429;
        proxy_pass http://127.0.0.1:${APP_PORT};
        proxy_http_version 1.1;
        proxy_set_header Host \$http_host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
    }

    location / {
        proxy_pass http://127.0.0.1:${APP_PORT};
        proxy_http_version 1.1;
        proxy_set_header Host \$http_host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header Connection "";
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }
}
EOF

ln -sfn /etc/nginx/sites-available/aistock4a /etc/nginx/sites-enabled/aistock4a
nginx -t
systemctl enable --now nginx
systemctl reload nginx

echo "[7/7] 配置 systemd 服务..."
cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<EOF
[Unit]
Description=AIStock4A FastAPI Backend
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${APP_USER}
Group=${APP_USER}
WorkingDirectory=${APP_DIR}
Environment=TZ=Asia/Shanghai
Environment=PYTHONUNBUFFERED=1
ExecStart=${APP_DIR}/.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port ${APP_PORT} --workers 1 --app-dir ${APP_DIR}/backend
Restart=always
RestartSec=3
TimeoutStopSec=15
StandardOutput=append:${APP_DIR}/backend/data/logs/server.log
StandardError=append:${APP_DIR}/backend/data/logs/server.log

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "$SERVICE_NAME"

ADMIN_PW="$(grep -E '^AUTH_ADMIN_PASSWORD=' "$ENV_FILE" | head -n 1 | cut -d= -f2- | tr -d '[:space:]')"
if [ -z "$ADMIN_PW" ]; then
  echo ""
  echo "============================================================"
  echo "安装完成！请完成以下 3 步后即可使用："
  echo "1) 编辑 ${ENV_FILE}，填写 AUTH_ADMIN_PASSWORD（>=8位）及 LLM/数据源 Key"
  echo "2) 启动后端：systemctl restart ${SERVICE_NAME} && systemctl status ${SERVICE_NAME}"
  echo "3) 在本地 Mac 下载并信任根证书："
  echo "   scp root@${PUBLIC_IP}:${CERT_DIR}/aistock4a-ca.crt ~/Desktop/"
  echo "   访问地址：https://${PUBLIC_IP}:${HTTPS_PORT}"
  echo "============================================================"
else
  systemctl restart "$SERVICE_NAME"
  sleep 2
  echo ""
  echo "============================================================"
  echo "部署完成并已启动 ${SERVICE_NAME}！"
  echo "访问地址：https://${PUBLIC_IP}:${HTTPS_PORT}"
  echo "根证书路径：${CERT_DIR}/aistock4a-ca.crt"
  echo "============================================================"
  curl -sS --max-time 5 "http://127.0.0.1:${APP_PORT}/api/health" || true
  echo ""
fi
