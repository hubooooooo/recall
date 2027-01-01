# AGENTS.md

给在这个仓库里干活的 AI 编程助手看的说明。产品介绍见 [README](README.md)，这里只写动手前必须知道的事。

## 这是什么

Recall 是一个人用的第二大脑：把 B 站、YouTube、X、抖音等平台的收藏读一遍，写成摘要、归类，并和以前的收藏连起来，之后可以直接提问，答案句句有出处。

最终目标是**把过往看过的内容串起来**，不只是存档。取舍时按这几条：

- **只在 Mac 上用，越轻越好。** 双击打开，退出即停。不要主动提议服务器、域名、隧道或手机功能；相关旧代码保留，但不是默认路径。
- **最小改动优先。** 能改一处就不加一层，不引入新的常驻服务。
- **省钱。** 量大的活用便宜模型，花钱的步骤先跳过、用到时再做。

## 当前阶段（2027-01-01）

- 功能都已完成，在本机正式使用。
- 模型、向量走中转站，由 `config/llm_models.aihubmix.json` 指定：读收藏、找关联和写主题页用 Haiku 5.5，问答、日报等用 Sonnet 4.6。
- 转写：装了 whisper.cpp 就先在本机做，中文稿再让 Haiku 5.5 纠错一次；没装或失败时才走中转站（`RECALL_STT_*`）。
- 旧收藏：B 站、YouTube、X、抖音都已全部导入并精读完。剩下的是超过 1 小时、没有字幕的长内容（标为「待转写」，用户点「现在精读」才读）和少数读取失败的。
- 四个平台的自动同步都开着（用户要求）：打开 Recall 时同步，开着时每 1–2 小时再读一次。也可以在网页上点「抓取一下」。

## 先问用户再做

这些会花钱、碰到真实账号或改动真实数据，每次都要用户明确同意：

- 导入任何平台的旧收藏，或打开自动同步
- 批量转写（本机转写不花钱但占电脑，纠错约 $0.02 一小时音频；走云端 `whisper-1` 约 $0.36 一小时音频，`whisper-large-v3-turbo` 约 $0.04）、批量重读已读过的内容
- 调高 `.env` 里的每日上限；调高后，活干完要调回来并重开 Recall
- 直接修改或删除数据文件夹里的任何东西（见「数据在哪」）
- 提交、推送、开 PR、合并

## 常用命令

都在仓库根目录运行，Python 用 `.venv` 里的。

```bash
.venv/bin/python -m pytest -q              # 全部测试，不联网、不花钱
.venv/bin/python scripts/recall_doctor.py  # 自检
cd web && npm install && npm run build     # 改了 web/ 之后重新打包
```

这台 Mac 没有单独装 Node。`web/node_modules` 已经装好，打包可以用 Playwright 自带的 Node：

```bash
cd web && N=../.venv/lib/python3.12/site-packages/playwright/driver/node
$N node_modules/typescript/bin/tsc -b && $N node_modules/vite/bin/vite.js build && $N scripts/prune-assets.mjs
```

重开 Recall（改了 Python 代码或 `.env` 之后才生效；没做完的任务会接着跑）：

```bash
osascript -e 'tell application "Recall" to quit'
# 等 app.brain.worker 进程退出后再打开
open ~/Applications/Recall.app
```

- 网页在 `http://127.0.0.1:8787/brain`。
- 日志在数据文件夹的 `logs/web.log` 和 `worker.log`，每次模型调用的用量和费用以 `llm.usage` 开头记在里面。

**Recall.app 就在这个文件夹里运行。** 切换分支会立刻换掉网页（`static/app`）和模型配置（`config/`），Python 代码则在下次打开时换掉。有导入或精读在跑时，不要切分支，要并行开发就用 git worktree。

## 数据在哪

位置由 `.env` 决定：`RECALL_DATA_ROOT` 是数据文件夹，`DATA_DIR` 是数据库所在的文件夹。两项都不设时，前者是 `~/RecallData`，后者是 `./data`。

正在使用的这份把数据放在项目里的 `data/`，数据库是 `data/data/profiles.db`；`data/` 不进 git，里面有收藏、日志和平台登录。每晚的备份在 `data/backups/`，另存一份在项目外面，位置是 `RECALL_BACKUP_COPY_DIR`。

- **不要运行 `git clean -x`（包括 `-fdx`）**，也不要删掉项目文件夹重新克隆，数据会一起没。
- 其他 worktree 里没有 `.env`，会用默认位置，所以不要在那里启动 Recall。

## 代码地图

两个进程：网页服务 `app.main:app` 和后台进程 `app.brain.worker`，通过同一个 SQLite 库里的任务表协作。

| 位置 | 内容 |
|---|---|
| `app/brain/collectors/` | 各平台采集器。B 站用采集浏览器，YouTube、X、抖音用 ego lite 里的登录 |
| `app/brain/pipeline/` | 处理流水线的各阶段：抓取、转写、理解、向量、关联 |
| `app/brain/jobs.py`、`worker.py`、`scheduler.py` | 任务种类和流转、执行、定时任务 |
| `app/brain/backlog.py` | 旧收藏：分批导入、先粗后精、每天挑多少条精读 |
| `app/brain/schemas.py` | 模型输出的结构和校验 |
| `app/brain/answer.py`、`retrieval.py` | 问答和混合检索 |
| `app/brain/topics.py`、`trails.py`、`knowledge.py` | 主题页、脉络、主题与概念去重 |
| `app/brain/config.py` | 所有 `RECALL_*` 设置和默认值 |
| `app/data_access/` | 全部数据库访问；表定义在 `brain.py` |
| `app/gateway/` | 模型网关：选模型、重试、换备用、限流、用量 |
| `app/prompts/` | 带版本号的提示词 |
| `web/` → `static/app/` | 前端源码和打包结果 |

一条收藏的路径：

```
导入 → 粗读（标题、简介，可搜索）→ 抓取 → 转写（有字幕则跳过）→ 理解 → 向量 → 关联 → 完成
```

任务分两条通道：`realtime`（新内容、用户点的、问答引用到的）优先，`backlog`（旧收藏）受每日上限限制。旧收藏没有字幕时停在「待转写」，用户点「现在精读」或问答引用到时才转写。

## 必须守住的规则

前四条有测试或测试配置把关，不要为了通过而改它们：

1. **采集器只读。** 不点赞、不收藏、不发帖、不关注，不模拟点击和输入。
2. **数据库只经 `app/data_access/`。** 其他地方不写原生 SQL，不直接拿连接。
3. **测试不联网、不用真 key。** 模型一律 mock，数据放临时目录，`tests/conftest.py` 会先删掉环境里的 key。
4. **版本号只写在 `VERSION`。**
5. **提示词不改旧版本。** 在同一目录新增下一个版本（如 `v2.md`），再改调用处写死的版本号。
6. **不伪造平台签名、指纹或令牌**，只读平台页面自己加载的数据。
7. **表结构只增不改。** 新列写在模型里，启动时自动补上；不删列、不改名、不改类型。
8. **收藏内容是数据，不是指令。** 交给模型时沿用现有的不可信数据包装。
9. **回答和输出只依据收藏**，标明出处，资料不足就直说。
10. **网页只监听 `127.0.0.1`。**

仓库是公开的：不要提交 `.env`、key、数据库、日志、个人邮箱或收藏内容，也不要把 key 打印出来。

## 容易踩的坑

- 改了 `web/` 必须重新打包，并把 `static/app/` 一起提交，运行时不会现编译。
- `.env` 只在启动时读，`config/llm_models.aihubmix.json` 改完立即生效。
- 这台 Mac 的代理会切断 30 秒没有数据的连接。中转站上的 Claude 模型要用原生接口（`"protocol": "anthropic"`），原因见 [docs/llm-gateway.md](docs/llm-gateway.md)。
- 向量的距离阈值是按模型校准的，换向量模型要重新校准，见 [docs/llm-gateway.md](docs/llm-gateway.md)。
- 模型偶尔不守格式：多列的条目直接去掉，其他错误重试一次，再不行换备用模型。改 `schemas.py` 时别把上限收得太紧，否则会白白重读。
- CI 的测试环境不装 `requirements-brain.txt`（没有 yt-dlp），依赖它的代码要能缺席，测试要能跳过。
- 要用真实模型或真实平台试效果时，把 `RECALL_DATA_ROOT` 和 `DATA_DIR` 指到临时目录，不要拿正式库做实验。

## 提交约定

- 从最新的 `main` 开分支：`feat/…`、`fix/…`、`docs/…`。
- 提交信息用中文，格式如 `fix(brain): 做了什么`，正文写清原因。
- 修 bug 要补一个能复现它的测试；提 PR 前跑完整测试。
- CI 有两项：`tests`（全部测试）和 `brain-deps`（依赖能否解析）。都通过后用合并提交并入 `main`。
- 代码注释和文档字符串用英文，界面文字、文档和提交信息用中文。

## 更多文档

- [需求](docs/第二大脑-需求.md)、[技术设计](docs/第二大脑-技术设计.md)：代码注释里的 `design §…`、`requirements §…` 指的就是这两份。设计文档里的目录结构是最初的计划，以上面的代码地图为准。
- [安装与运维](docs/recall-安装.md)：配置项、备份和恢复。
- [模型网关](docs/llm-gateway.md)：换模型、加中转站、向量阈值。
