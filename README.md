<div align="center">

<img src="docs/assets/logo.svg" width="96" alt="Recall 像素猫标志">

# Recall

**个人第二大脑**<br>
把散落在抖音、B 站、X、YouTube、小宇宙的收藏，串成可回忆、可输出的知识体系。

[![Tests](https://github.com/hubooooooo/recall/actions/workflows/tests.yml/badge.svg)](https://github.com/hubooooooo/recall/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![React](https://img.shields.io/badge/React-19-149ECA?logo=react&logoColor=white)
![macOS](https://img.shields.io/badge/运行在-macOS-1D1C1A?logo=apple&logoColor=white)
[![License: MIT](https://img.shields.io/badge/License-MIT-2F3AAE)](LICENSE)

[能做什么](#能做什么) · [怎么运转](#怎么运转) · [边界](#边界做什么不做什么) · [安装](#安装) · [开发](#开发) · [文档](#文档)

</div>

---

收藏的时候觉得「以后一定有用」，真要用时却想不起在哪、说了什么。Recall 在后台把这些收藏读一遍：转写、总结、归类，再和你以前看过的东西连起来。之后你可以直接问它「我对 X 知道些什么」，答案每一句都标着出自哪条收藏、视频第几秒。

> **状态**：五期全部完成，2026-11-30 起在本机正式运行。

## 能做什么

<table>
<tr>
<td width="50%" valign="top">

### 📥 照常收藏，自动入库
- B 站收藏夹、YouTube 点赞、X 自己的帖子和转推每 1–2 小时同步一次，抖音收藏每天 4 次
- iPhone 分享链接即收录：B 站、YouTube、抖音、小宇宙、X、网页
- 几千条旧收藏先按标题和简介入库，马上能搜；之后每天精读 60 条，问到时立即精读

</td>
<td width="50%" valign="top">

### 🧠 读懂每一条
- 有字幕用字幕，没有就转写：装了 whisper.cpp 先在本机做，否则走云端；音频用完即删
- 中文摘要、关键观点、金句、可做的事
- 四大类 + 细分主题，并标出内容的时效

</td>
</tr>
<tr>
<td valign="top">

### 🔗 串成脉络
- 自动找出和旧收藏的关系：印证、补充、冲突、更新
- 入库时提醒「你之前看过」；旧内容被推翻时标为「可能已过时」
- 脉络按真实时间把收藏连成线；知识地图（大类 → 主题 → 概念）和主题页（共识、分歧、时间线、我的观点）

</td>
<td valign="top">

### 💬 随时问，随时追问
- 回答只依据你的收藏，每句标出处，引用可跳到视频对应秒数
- 问「我对 X 知道些什么」，按主题给出观点和时间线
- 对话存在这台 Mac 上，手机和电脑看到的是同一份

</td>
</tr>
<tr>
<td valign="top">

### ✍️ 帮你输出
- 写作、课件、讨论、复盘四种草稿
- 草稿只在网页上修改和定稿，不会被发出去

</td>
<td valign="top">

### 🔔 该提醒时才提醒
- 推送到 iPhone：新关联日报、每周总结、行动提醒
- 采集出故障时推送原因和修复建议
- 没有内容就不推，也不逐条推

</td>
</tr>
</table>

## 怎么运转

```mermaid
flowchart TB
    A1["B 站 · YouTube · X · 抖音<br/>定时同步收藏"] --> PIPE
    A2["iPhone 分享<br/>链接即收录"] --> PIPE
    subgraph PIPE [处理流水线]
        direction LR
        F["抓取<br/>元数据 · 字幕"] --> T["转写<br/>云端或本地 ASR"]
        T --> U["理解<br/>大模型摘要 · 分类"]
        U --> E["索引<br/>向量 · 全文"]
        E --> L["串联<br/>关联旧收藏"]
    end
    PIPE --> DB[("SQLite 本机内容库")]
    DB --> W["网页 /brain<br/>对话 · 脉络 · 图谱 · 输出"]
    DB --> P["iPhone 推送<br/>日报 · 周报 · 提醒"]
```

平时只在自己的 Mac 上用：双击 Recall 应用就开始，点「抓取一下」读新收藏，退出就停，电脑不用一直开着。
需要手机访问或全天自动同步时，再改用常开方式（由 launchd 托管，崩溃自动重启）。

- **AI**：聊天、向量、语音转写默认走一个中转站（OpenAI 兼容，配 `LLM_CONFIG_FILE` 和 `RELAY_API_KEY` 即可）；每天上限新内容 300 次、旧收藏 200 次（可在 `.env` 调）
- **可选本地通道**：Claude Code 订阅（理解、问答）、Ollama bge-m3（向量）、whisper.cpp（转写，装了就优先用，省掉转写费用），不装也能用
- **访问**：手机走腾讯云中转（HTTPS 域名 + 隧道）或 Tailscale；Mac 侧只监听 127.0.0.1
- **备份**：每晚 2 点备份数据库到 `~/RecallData/backups`，保留 14 天，失败会推送通知
- 每一步失败都会自动重试，仍失败时网页上会显示原因和「重试」按钮

## 边界：做什么，不做什么

| 原则 | 具体做法 |
|---|---|
| 🔒 **只读** | 不替你点赞、收藏、发帖、关注。测试会扫描采集器代码，确保里面没有写操作 |
| 🙅 **不伪造** | 不计算或伪造平台的签名、指纹、令牌，只读取平台页面自己加载的数据 |
| 🏠 **数据留在本机** | 不把收藏上传到第三方存储；只有理解、问答和输出时把内容发给 Claude |
| 📎 **不编造** | 问答和输出只依据你的收藏，每句标出处，资料不足就直说 |
| ✋ **你说了算** | 主题合并、改名只给建议，你采纳才执行；采集故障的修复方案要你确认后才执行 |
| 🌐 **访问只走你的通道** | 走你自己的域名（腾讯云中转）或 Tailscale 网络；Mac 侧只监听本机，鉴权靠会话和设备令牌 |

小宇宙暂不支持自动同步：网页版看不到个人收藏，只能分享单集链接。

<details>
<summary><b>关于登录</b></summary>

<br>

底座的原则是 Agent 不登录任何网站。Recall 的采集器需要读取你自己账号的收藏，所以单独运行在 Agent 之外：

- **B 站**用一个单独的采集浏览器，在里面登录一次；
- **YouTube、X、抖音**用你在 ego lite 里的登录状态：Recall 只打开这些平台自己的页面、读页面加载的数据，不读取 Cookie（ego lite 0.6.4 起也不允许脚本读取）。少数需要登录才能下载的视频，用采集浏览器里的登录（`recall_login.py`）。

Agent 本身的只读和确认原则不变。

</details>

## 网页

打开 `/brain`（主屏幕图标、通知、配对链接都指向它）。

| 电脑 | 手机 |
|---|---|
| 左侧导航：对话、知识库、脉络、知识图谱、洞察、日报和周报、行动、输出、采集状态、设置；⌘K 全局搜索 | 底部标签栏；可「添加到主屏幕」当 App 用，接收推送 |

## 安装

需要一台 Apple 芯片的 Mac。全程不需要 Homebrew 和管理员密码。

```bash
bash scripts/recall_setup.sh                 # Python 依赖、采集浏览器、ffmpeg；本地转写可选加 --with-local-whisper
cp .env.example .env                         # 然后编辑 .env：配中转站的地址和 key
python scripts/recall_pair.py --init         # 生成主人身份，打印配对链接
python scripts/recall_login.py               # 在采集浏览器里登录 B 站和抖音
python scripts/recall_doctor.py              # 自检
python scripts/recall_app.py install         # 生成 Recall 应用，双击打开，退出即停止
```

以后想用手机访问，可以走腾讯云中转（[docs/腾讯云中转.md](docs/腾讯云中转.md)），老的 Tailscale 方式仍可用：`tailscale serve --bg 8787`。

配置项、日常运维、备份恢复见 [安装与运维](docs/recall-安装.md)；iPhone 上的「存到 Recall」见 [快捷指令](docs/iphone-快捷指令.md)。

## 开发

| | |
|---|---|
| 后端 | Python 3.12 · FastAPI · SQLAlchemy · SQLite + sqlite-vec · yt-dlp · Playwright |
| 前端 | React 19 · Vite · Tailwind CSS · assistant-ui · 3d-force-graph，源码在 `web/` |
| 模型 | 中转站（OpenAI 兼容）：理解、串联、问答、向量、转写全走 API；可选本机 Claude Code CLI、Ollama bge-m3、whisper.cpp |

**前端**：打包结果在 `static/app/`，随代码一起提交，所以运行时不需要 Node。改了 `web/` 之后：

```bash
cd web && npm install && npm run build
```

**测试**：永远是 mock 模式。`tests/conftest.py` 会删掉环境里所有 `*_API_KEY` 并禁止加载 `.env`，本地有 Key 也不会花额度。

```bash
pip install -r requirements-dev.txt -c requirements.lock
python -m pytest -q
```

## 文档

| 文档 | 内容 |
|---|---|
| [需求](docs/第二大脑-需求.md) | 背景、范围、各平台的采集方式 |
| [技术设计](docs/第二大脑-技术设计.md) | 选型、运行环境、总体架构 |
| [验证报告](docs/第二大脑-验证报告.md) | 开工前的技术验证（模型调用、本地转写等） |
| [前端改版需求](docs/第二大脑-前端改版需求.md) | 网页的界面、视觉约定和技术方案 |
| [安装与运维](docs/recall-安装.md) | 安装、配置、运维、备份恢复 |
| [iPhone 快捷指令](docs/iphone-快捷指令.md) | 分享即收录 |

## 来源与许可

本项目复制自 [Personal-Agent](https://github.com/hubooooooo/Personal-Agent) 0.8.2 底座，此后独立演进。

[MIT](LICENSE)
