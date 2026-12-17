# AIStock4A 云端部署指南（无域名 · HTTPS 自签 CA · 单用户登录）

将后端、定时调度、盘中巡检与数据全部部署在 Ubuntu 云服务器上；Nginx 在高位端口（默认 `18443`）提供 HTTPS 反向代理与 `gzip`，本地 Mac 仅通过浏览器和 `AIStock4A.app` 远程访问，无需在云端连接 GitHub，也无需域名备案。

---

## 1. 腾讯云防火墙放行

在腾讯云轻量应用服务器控制台 → **防火墙** 中仅放行：
- `22`（SSH，建议绑定密钥或仅对常用 IP 放行）
- `18443`（HTTPS 对外访问端口；可按需改成其他高位端口，内地未备案建议避开 `80/443`）

> **不要**放行 `8100`（FastAPI 仅监听云端本机 `127.0.0.1:8100`）。

---

## 2. 从本地 Mac 推送代码

在仓库根目录执行（把 `<公网IP>` 换成你的服务器 IP；`--init-data` 会把当前本地 `backend/data` 一并带上去）：

```bash
bash deploy/cloud/push.sh root@<公网IP> --no-restart --init-data
```

---

## 3. 云端一键初始化

SSH 登录服务器后执行（如改了端口，一并传 `--port`）：

```bash
ssh root@<公网IP>
sudo bash /opt/aistock4a/deploy/cloud/setup_cloud.sh --ip <公网IP> --port 18443
```

脚本会自动完成：
1. 设置 `Asia/Shanghai` 时区；若内存 `< 3.5G` 自动创建 2G `/swapfile`
2. 安装 `python3-venv`、`nginx`、`openssl`、`rsync` 等，并从腾讯云 PyPI 镜像安装 `requirements.txt` 与 `requirements-scheduler.txt`
3. 生成 10 年私有根 CA（`/etc/aistock4a/certs/aistock4a-ca.crt`）及带 `IP SAN` 的服务端证书（默认 395 天）
4. 配置 Nginx（HTTPS + `gzip` + SSE 禁缓冲 + `/api/auth/login` 限流）与 `systemd` 单 worker 服务（`aistock4a.service`）
5. 生成 `/opt/aistock4a/.env`（自动填入随机 `JWT_SECRET`）

编辑 `.env`，至少填入 `AUTH_ADMIN_PASSWORD`（≥ 8 位强密码），并复制你需要的 LLM / 数据源 / Webhook 配置：

```bash
sudo nano /opt/aistock4a/.env
sudo systemctl restart aistock4a
sudo systemctl status aistock4a
```

*(如不想在网页端远程改 `.env` 密钥，把 `.env` 中的 `CONFIG_API_ALLOW_REMOTE` 改为 `0` 后重启即可，不影响一键同步和盘中提醒。)*

---

## 4. 在本机信任自签根证书（只需一次）

在本地 Mac 下载根证书：

```bash
scp root@<公网IP>:/etc/aistock4a/certs/aistock4a-ca.crt ~/Desktop/
```

**macOS 信任方式**（二选一）：
- 命令行：
  ```bash
  sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain ~/Desktop/aistock4a-ca.crt
  ```
- 图形界面：双击 `aistock4a-ca.crt` 导入「钥匙串访问」→ 双击 `AIStock4A Private Root CA` → 展开「信任」→ 设为 **始终信任**。

**iPhone / iPad（可选）**：
- AirDrop 发送 `aistock4a-ca.crt` 到手机 → 设置 → **已下载描述文件** → 安装 → 设置 → 通用 → 关于本机 → **证书信任设置** → 开启对 `AIStock4A Private Root CA` 的完全信任。

---

## 5. 连接与登录

- **macOS 菜单栏 `AIStock4A.app`**：右键菜单 → **配置远程服务器…** → 填入 `https://<公网IP>:18443` → 保存并连接 → 使用 `.env` 中的 `admin` 和密码登录。
  - 登录令牌保存在 `~/Library/Application Support/AIStock4A/auth.json`（权限 `0600`），后续重新编译 App 无需反复输钥匙串密码。
  - 随时可在「配置远程服务器…」中留空或点「切回本地模式」。
- **浏览器**：直接打开 `https://<公网IP>:18443`，首次访问会自动弹出单用户登录框；`access_token` 过期会自动使用 `refresh_token`（默认 30 天）静默续期。

---

## 6. 日常更新与证书续期

- **推送代码并重启**：
  ```bash
  bash deploy/cloud/push.sh root@<公网IP>
  # 若新增了 Python 依赖，追加 --install-deps
  bash deploy/cloud/push.sh root@<公网IP> --install-deps
  ```
- **查看云端日志**：
  ```bash
  ssh root@<公网IP> "tail -n 100 -f /opt/aistock4a/backend/data/logs/server.log"
  ```
- **证书到期前续期**（复用已有 10 年根 CA，Mac/手机无需重新信任）：
  ```bash
  ssh root@<公网IP> "sudo bash /opt/aistock4a/deploy/cloud/setup_cloud.sh --ip <公网IP> --renew-cert"
  ```
