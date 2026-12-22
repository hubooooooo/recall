# Recall 安装与运维（Windows）

在常开的 Windows 10 / 11 电脑上运行。全部安装都不需要管理员权限。设计细节见 [技术设计](第二大脑-技术设计.md)，macOS 指南见 [安装与运维](recall-安装.md)。

## 前置准备

- 安装 [uv](https://docs.astral.sh/uv/)（用于创建 Python 3.12 环境）
- 安装并登录 [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code)（原生 `claude.exe` 或 `npm install -g @anthropic-ai/claude-code` 均可，网关会自动解包 npm 的 `claude.cmd` 避免多行提示词被 `cmd.exe` 截断）
- 如需手机在外面访问，安装 [Tailscale Windows 客户端](https://tailscale.com/download/windows) 并在 Tailscale 后台开启 HTTPS

## 第一次安装

在 PowerShell 中运行：

```powershell
Copy-Item .env.example .env                                         # 先复制并编辑 .env（如需自定义 RECALL_DATA_ROOT 请先填好）
powershell -ExecutionPolicy Bypass -File scripts/recall_setup.ps1   # 依赖、采集浏览器、ffmpeg、whisper.cpp、Ollama 与模型
# 有 NVIDIA 显卡（CUDA 12）时可改用：
# powershell -ExecutionPolicy Bypass -File scripts/recall_setup.ps1 -WhisperBackend cuda

.\.venv\Scripts\python.exe scripts/recall_pair.py --init            # 生成主人身份，打印配对链接
.\.venv\Scripts\python.exe scripts/recall_login.py                  # 在采集浏览器里登录 B 站和抖音
.\.venv\Scripts\python.exe scripts/recall_winservice.py install     # 注册用户级开机自启后台任务（便携版 Ollama 由计划任务接管）
.\.venv\Scripts\python.exe scripts/recall_doctor.py                 # 自检，按提示补齐
tailscale serve --bg 8787                                           # 发布到你的 tailnet
```

如果系统里已经装过官方 Ollama 桌面版，安装脚本会直接复用它及其原有模型目录，不再重复注册 `RecallOllama` 任务；未安装系统版时，脚本会在 `RECALL_DATA_ROOT\opt\ollama` 放入便携版，并由 `recall_winservice.py` 统一托管。

## Windows 配置差异（`.env`）

大多数变量与 [macOS 配置表](recall-安装.md#配置env) 完全一致，Windows 上重点核对以下几项：

| 变量 | Windows 示例与说明 |
|---|---|
| `DATA_DIR` | 建议使用绝对路径，例如 `C:\Users\你的用户名\RecallData\data`（避免放在代码目录里） |
| `RECALL_DATA_ROOT` | 大文件根目录，默认 `~\RecallData`（即 `%USERPROFILE%\RecallData`）；空间在非系统盘时可改为 `D:\RecallData` |
| `RECALL_CLAUDE_BIN` | 通常留空（自动通过 `PATH` 查找 `claude.exe` / `claude.cmd`）；找不到时填完整路径，建议直接指向 `claude.exe` |
| `RECALL_EGO_PLATFORMS` | 默认 `youtube,x,douyin`。若本机未安装 Windows 版 `ego-browser`，设为留空 `RECALL_EGO_PLATFORMS=`，改由采集浏览器接管 |
| `RECALL_PREVENT_SLEEP` | 默认 `1`。后台工作进程运行时通过 Windows API（`SetThreadExecutionState`）防止空闲睡眠（等价于 macOS 的 `caffeinate -i`），设为 `0` 可关闭 |
| `HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY` | 需走本地代理访问 X / YouTube / 苹果推送时填写，例如 `http://127.0.0.1:1082`；`NO_PROXY` 必须写 `localhost,127.0.0.1,::1`，否则本地 Ollama 会超时 |

## 日常运维

| 要做什么 | PowerShell 命令 |
|---|---|
| 自检 | `.\.venv\Scripts\python.exe scripts/recall_doctor.py` |
| 看后台任务状态 | `.\.venv\Scripts\python.exe scripts/recall_winservice.py status` |
| 实时看日志 | `Get-Content -LiteralPath "$HOME\RecallData\logs\RecallWorker.log" -Wait -Tail 50` |
| 平台登录失效 | `.\.venv\Scripts\python.exe scripts/recall_login.py bilibili` |
| Claude 登录快过期 | 在终端运行 `claude` 重新登录（自检会提前 7 天提醒） |
| 更新代码后重启 | `git pull; .\.venv\Scripts\python.exe scripts/recall_winservice.py install`（依赖有变化时先重跑 `recall_setup.ps1`） |
| 停止并移除任务 | `.\.venv\Scripts\python.exe scripts/recall_winservice.py uninstall`（数据保留） |

### 备份与恢复

每晚 2 点同样会自动在线备份到 `~\RecallData\backups\profiles-nightly-日期-时间.db`，保留 14 天。恢复步骤：

```powershell
.\.venv\Scripts\python.exe scripts/recall_winservice.py uninstall
Set-Location "$HOME\RecallData\data"
Move-Item profiles.db profiles.db.broken
Remove-Item -ErrorAction SilentlyContinue profiles.db-wal, profiles.db-shm
Copy-Item "$HOME\RecallData\backups\profiles-nightly-20261201-020000.db" profiles.db
Set-Location E:\path\to\recall
.\.venv\Scripts\python.exe scripts/recall_winservice.py install
```

## 保持常开

- 在「设置 → 系统 → 电源和电池 → 屏幕和睡眠」里，将接通电源时的睡眠时间设为「从不」。
- 笔记本合盖运行需在「控制面板 → 电源选项 → 选择关闭盖子的功能」中，将接通电源时的合盖动作设为「不采取任何操作」。

## 与 macOS 的差异说明

| 能力 | Windows 现状与替代做法 |
|---|---|
| **后台保活** | 使用用户级计划任务（`scripts/recall_winservice.py`）+ `SetThreadExecutionState` 防空闲睡眠，替代 `launchd` + `caffeinate` |
| **本地转写** | `scripts/recall_setup.ps1` 下载 `whisper.cpp` 官方 Windows 预编译包（默认 CPU x64，加 `-WhisperBackend cuda` 用 CUDA 12 加速），无需本地 C++ 编译器 |
| **iPhone 快捷指令** | `scripts/recall_shortcut.py` 依赖 macOS 原生 `shortcuts sign` 命令，Windows 上无法生成签名文件；请按 [iPhone 快捷指令](iphone-快捷指令.md#手动创建不经过-tailscale-时) 手动创建（配了 `RECALL_TAILSCALE_LOGIN` 且走 Tailscale 时可省略 `Authorization` 头部） |
| **ego lite 采集器** | 如未安装 `ego-browser`，采集器会自动跳过 `ego lite`；B 站与抖音视频下载仍通过 `recall_login.py` 登录采集浏览器使用，YouTube 因 Google 限制在自动化浏览器登录，建议配合快捷指令手动分享 |
