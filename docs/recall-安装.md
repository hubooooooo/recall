# Recall 安装与运维

在一台 Apple 芯片的 Mac 上运行。全部安装都不需要 Homebrew 和管理员密码。设计细节见 [技术设计](第二大脑-技术设计.md)，验证数据见 [验证报告](第二大脑-验证报告.md)。

## 第一次安装

```bash
bash scripts/recall_setup.sh                 # Python 依赖、采集浏览器、ffmpeg；本地转写可选：--with-local-whisper
cp .env.example .env                         # 然后编辑 .env：配中转站的地址和 key，见下文「配置」
python scripts/recall_pair.py --init         # 生成主人身份，打印本机的配对链接
python scripts/recall_login.py               # 在采集浏览器里登录 B 站和抖音（YouTube 可选）
python scripts/recall_doctor.py              # 自检，按提示补齐
python scripts/recall_app.py install         # 生成「应用程序」里的 Recall，双击打开，退出即停止
```

第一次打开 Recall 应用时，macOS 会问能不能访问代码所在的文件夹，选「允许」。没处理完的内容留在队列里，下次打开接着做；错过的备份、日报也会补上。

想全天自动同步或用手机访问，就不用应用，改成常开的后台服务：`python scripts/recall_launchd.py install`（登录后自动运行、崩溃自动重启）。两种方式选一种。

默认安装不再下载 whisper.cpp 和 Ollama：聊天、向量、语音转写都走中转站 API。
没有字幕的视频多时，建议装本地转写：`bash scripts/recall_setup.sh --with-local-whisper`（编译 whisper.cpp，下载约 600 MB 的模型，要有 Xcode 命令行工具）。装好后重开 Recall，就先在本机转写，不花 API 费用；本机失败时才用云端转写（批量精读除外，它只在本机重试，不会自动花钱）。转写前会从全片五处取样判断语言；结果陷入重复时自动重转一次，仍几乎全是重复就当作没人说话，不会存进收藏。中文稿转好后，再用便宜的模型改一遍听错的词，一小时音频约 $0.02，计入每日调用上限。删掉数据文件夹里的 `bin/whisper-cli` 就回到云端转写。
连本地向量也要时改用 `--with-local-models`（再装 Ollama 和 bge-m3，共约 1.8 GB）。

手机从外面访问走腾讯云中转（域名 + 隧道，手机不装软件），配置见 [腾讯云中转](腾讯云中转.md)；老的 Tailscale 方式仍可用：`tailscale serve --bg 8787`（官网下载的 Tailscale 没有把命令装进 PATH 时，用 `/Applications/Tailscale.app/Contents/MacOS/Tailscale serve --bg 8787`）。

官网下载的 Tailscale 没有把命令装进 PATH 时，用 `/Applications/Tailscale.app/Contents/MacOS/Tailscale serve --bg 8787`。

之后：

1. 在 Mac 上打开配对链接（`python scripts/recall_pair.py` 可随时重新生成）。
2. 在网页的「设置 → 配对其他设备」生成链接，隔空投送到 iPhone，用 Safari 打开，再「分享 → 添加到主屏幕」。
3. 按 [iPhone 快捷指令](iphone-快捷指令.md) 设置「存到 Recall」。

## 配置（.env）

| 变量 | 说明 |
|---|---|
| `AUTH_SECRET` | 必填，网页会话签名用的随机长字符串 |
| `RECALL_OWNER_USER_ID` | 主人身份，`recall_pair.py --init` 自动写入 |
| `RECALL_TAILSCALE_LOGIN` | 可选（旧方式）：你的 Tailscale 登录名，设置后走 Tailscale 分享不需要设备令牌；默认用快捷指令里的设备令牌，不需要此项 |
| `RECALL_PUBLIC_URL` | 对外访问地址（如 `https://recall.你的域名`），配对链接和快捷指令用它。手机从外面访问的配置见 [腾讯云中转](腾讯云中转.md) |
| `LLM_CONFIG_FILE` | 推荐：模型配置文件。把 `docs/llm_models.relay.example.json` 复制一份改模型名后指向它，聊天和向量全走中转站，见 [模型网关](llm-gateway.md) |
| `RELAY_API_KEY` | 推荐：中转站的 key，配合上面的配置文件用 |
| `RECALL_LLM_CLAUDE_CLI=1` | 可选：AI 理解、串联、问答走本机 Claude Code（订阅额度），不用中转站时启用 |
| `RECALL_EMBED_OLLAMA=1` | 可选：向量走本机 Ollama 的 bge-m3，中转站已配向量时不需要 |
| `RECALL_STT_BASE_URL` / `RECALL_STT_API_KEY` | 无字幕视频的云端转写接口（OpenAI 兼容的 `/audio/transcriptions`）。装了本地 whisper 时只在本机转写失败时用。中转站模式下填同一地址，key 不填则用 `RELAY_API_KEY`；没装 whisper 时必须配它 |
| `RECALL_STT_MODEL` | 云端转写模型名，默认 `whisper-1` |
| `RECALL_STT_CHUNK_SECONDS` | 云端转写每段的秒数，默认 300（5 分钟）。更长的音频切成小段依次上传，因为中转站会断开等太久的请求；仍然断开就调小 |
| `RECALL_DEEP_PER_DAY` / `RECALL_DEEP_TRANSCRIBE` | 每天精读多少条旧收藏（默认 60）；批量精读时是否也转写没有字幕的（默认 0：标成「待转写」先跳过） |
| `RECALL_DEEP_TRANSCRIBE_MAX_MINUTES` | 批量精读最长转写多少分钟的内容，默认 60，更长的继续标成「待转写」；0 为不限。点「现在精读」不受限制 |
| `RECALL_QUOTA_REALTIME` / `RECALL_QUOTA_BACKLOG` | 每天模型调用上限：新分享 300、旧收藏 200（默认） |
| `RECALL_BACKUP_KEEP_DAYS` | 每晚 2 点的数据库备份保留天数，默认 14；备份在 `~/RecallData/backups/profiles-nightly-*.db` |
| `RECALL_BACKUP_COPY_DIR` | 每份夜间备份再存一份到这个文件夹，保留天数相同；默认不存。和数据在同一块磁盘时不多占空间 |
| `RECALL_CONCURRENCY_TRANSCRIBE` 等 | 各阶段并发，默认转写 1、其余 2 |
| `RECALL_LINK_MAX_DISTANCE` | 关联召回的最大余弦距离，默认 0.5，越小越严格 |
| `RECALL_TOPIC_MERGE_DISTANCE` 等 7 项 | 主题合并、概念合并、问题命中主题、提问带动精读、脉络挂靠的距离。默认值适合 bge-m3，用别的向量模型时要换，见 [模型网关](llm-gateway.md#换向量模型时要一起换的距离) |
| `RECALL_DATA_ROOT` | 数据文件夹：日志、封面、备份、采集浏览器和本地工具，默认 `~/RecallData`。想全放进项目文件夹，见[把数据放进项目文件夹](#把数据放进项目文件夹) |
| `HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY` | 这台 Mac 访问境外网站（X、YouTube、苹果推送）要走本地代理时填上，例如 `http://127.0.0.1:1082`；`NO_PROXY` 写 `localhost,127.0.0.1,::1`。后台服务不会继承终端里的代理设置 |
| `DATA_DIR` | 内容库目录，默认 `./data`；建议设为数据文件夹里的 `data`，例如 `~/RecallData/data`（写绝对路径） |

内容库在 `DATA_DIR/profiles.db`（默认 `./data`），SQLite WAL 模式，网页和工作进程共用。

## 日常运维

| 要做什么 | 命令 |
|---|---|
| 看是否一切正常 | `python scripts/recall_doctor.py` |
| 看服务状态 | `python scripts/recall_launchd.py status` |
| 看日志 | `tail -f ~/RecallData/logs/com.recall.worker.log` |
| 平台登录失效 | `python scripts/recall_login.py bilibili` |
| Claude 登录快过期 | 在终端运行 `claude` 重新登录（自检会提前 7 天提醒） |
| 更新代码后 | `git pull && python scripts/recall_launchd.py install`；`requirements*.txt` 有变化时，中间加一步 `bash scripts/recall_setup.sh`（装新依赖，已装的会跳过） |
| 改了前端（`web/`）后 | `cd web && npm install && npm run build`（打包到 `static/app`，再提交；只更新代码时不需要） |
| 停止并移除服务 | `python scripts/recall_launchd.py uninstall`（数据保留） |

### 备份与恢复

后台每晚 2 点把数据库在线备份到 `~/RecallData/backups/profiles-nightly-日期-时间.db`，保留 14 天；部署后第一次检查时会先备份一次。备份失败会推送通知。整个 `~/RecallData` 再交给 Time Machine。

从备份恢复：

```bash
python scripts/recall_launchd.py uninstall
cd ~/RecallData/data
mv profiles.db profiles.db.broken
rm -f profiles.db-wal profiles.db-shm
cp ~/RecallData/backups/profiles-nightly-20261201-020000.db profiles.db
cd ~/code/recall && python scripts/recall_launchd.py install
```

把文件名换成要恢复的那一份。

数据文件夹和 `.env` 一起丢了时，用 `RECALL_BACKUP_COPY_DIR` 里的备份恢复：重新安装后，把库里原来的主人编号填回 `.env` 的 `RECALL_OWNER_USER_ID`，否则看不到原来的收藏。编号这样查：

```bash
sqlite3 备份文件.db "select distinct user_id from brain_items"
```

### 把数据放进项目文件夹

默认数据在 `~/RecallData`，和代码分开。想只留一个文件夹时，退出 Recall，把它整个移成项目里的 `data/`（git 不会提交它），再改 `.env`，路径都写绝对路径：

```
RECALL_DATA_ROOT=/项目文件夹/data
DATA_DIR=/项目文件夹/data/data
RECALL_BACKUP_COPY_DIR=/项目文件夹以外的地方
```

`data/bin/` 里的链接记着旧位置，删掉失效的 `ffmpeg` 和 `data/tools-venv`，再运行 `bash scripts/recall_setup.sh` 重新装一遍，然后重开 Recall。这样放以后，删掉项目文件夹或运行 `git clean -x` 会连数据一起删掉。

## 保持常开

MacBook 合盖默认会睡眠：接电源，在「系统设置 → 电池 → 选项」里打开「使用电源适配器时防止自动进入睡眠」。工作进程运行在 `caffeinate -i` 下，空闲时不会睡眠；合盖使用需要外接显示器。

## 一条内容怎么被处理

分享 → `fetch`（元数据、平台字幕）→ `transcribe`（没有字幕时转写）→ `understand`（大模型：摘要、观点、分类、主题）→ `embed`（切片、向量、全文索引）→ `link`（找相关的旧收藏，大模型判断关系）。每一步失败会自动重试，仍失败时在网页上显示原因和「重试」按钮。
