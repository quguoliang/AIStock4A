# AIStock4A Windows 桌面应用

原生 Windows 系统托盘 + Edge WebView2 快捷面板桌面端（C# / .NET 8 WinForms），与 `macos/AIStock4A` 菜单栏应用功能对齐。

## 核心功能

- **系统托盘驻留**：自定义涨跌趋势图标（红涨绿跌、未读红点、代码待重启/同步中黄点），悬停显示服务状态与上证指数实时涨跌幅，右键菜单一键操作。
- **悬浮快捷面板**：左键托盘图标在任务栏上方弹出无边框圆角快捷面板（`476×604`，支持高分屏 DPI 缩放），点击外部或按 `Esc` 自动收起；内置「大盘 / 提醒 / 持仓·自选 / 消息 / 服务」5 个页签。
- **本地与远程双模式**：
  - **本地模式**：自动发现项目目录与 `.venv\Scripts\python.exe`，已运行外部服务时自动接管（退出时不杀外部进程），否则静默拉起 `uvicorn` 并写日志到 `backend\data\logs\server.log`（5 MB 轮转）。
  - **远程模式**：支持直连云端 HTTPS/HTTP 实例（如 `https://公网IP:18443`），不依赖本地仓库、不拉起本地 Python，内置登录页、401 令牌自动续期与本地凭据持久化（`%LocalAppData%\AIStock4A\auth.json`）。
- **盘中提醒与系统通知**：后台轮询 `/api/alerts/intraday/history` 并去重，新增买卖点时弹出 Windows 系统通知，点击直达浏览器对应个股页。
- **系统集成**：开机自动启动（写入 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`）、锁屏保活防空闲睡眠（`SetThreadExecutionState`，仅本地模式启用）、单实例互斥（重复启动直接唤起已运行实例的面板）。

## 环境要求

- **运行环境**：Windows 10 / Windows 11（64 位）
  - Microsoft Edge WebView2 Runtime（Windows 11 与新版 Windows 10 已内置；如缺失，应用内会提示下载链接）
  - 若使用默认轻量构建（非 `-SelfContained`），需安装 [.NET 8 Desktop Runtime (x64)](https://dotnet.microsoft.com/download/dotnet/8.0)
- **构建环境**：[.NET 8 SDK](https://dotnet.microsoft.com/download/dotnet/8.0)

## 快速构建

在 Windows 终端（PowerShell 或 CMD）进入项目根目录执行：

```powershell
# 1. 默认构建（依赖本机 .NET 8 Desktop Runtime，体积小、构建快）
.\windows\build_app.ps1

# 2. 独立单文件构建（不依赖目标机器安装 .NET Runtime，便于直接拷贝分发）
.\windows\build_app.ps1 -SelfContained

# 3. 预置云端远程地址 + 创建桌面快捷方式 + 构建后立即启动
.\windows\build_app.ps1 -SelfContained -RemoteUrl "https://你的服务器IP:18443" -CreateDesktopShortcut -Run
```

也可以直接双击 `windows\build_app.bat` 执行默认构建。构建产物位于 `windows\build\AIStock4A.exe`。

## 连接自签 HTTPS 远程服务器

若云端使用 `deploy/cloud/setup_cloud.sh` 生成的自签根证书（`aistock4a-root-ca.crt`）：

1. 将根证书下载到 Windows 电脑并双击打开。
2. 点击 **安装证书** → 选择 **当前用户**（或本地计算机）→ 选择 **将所有的证书都放入下列存储** → 浏览选择 **受信任的根证书颁发机构** → 完成。
3. 右键托盘图标 → **配置远程服务器…** → 填入 `https://公网IP:18443` 并保存，随后在面板内登录即可。

## 数据与配置位置

- 应用偏好：`%LocalAppData%\AIStock4A\prefs.json`
- 登录令牌：`%LocalAppData%\AIStock4A\auth.json`
- WebView2 缓存：`%LocalAppData%\AIStock4A\WebView2\`
- 本地后端日志（本地模式）：`<项目目录>\backend\data\logs\server.log`
