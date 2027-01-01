# 模型网关（`app/gateway/`）

Recall 的所有模型调用都走 `app.gateway.core.complete`，大脑任务通过 `app.brain.llm.run` 进入。

```
task ──▶ 有序模型链 [m1, m2, ...]
          │  每个模型：账号级限流 → 调用 → 失败/超时/429/空 → 下一个
          └─ 记录每次上游调用：模型、耗时、排队、token、估算费用
```

| 模块 | 作用 |
| --- | --- |
| `config.py` | 模型注册表 + tier 链 + task→链；合并 env / 配置文件；`RECALL_*` 开关 |
| `providers.py` | 协议：OpenAI 兼容 `/chat/completions`、Anthropic `/v1/messages`（边写边收）、命令行 Agent（`claude_cli.py` / `agent_cli.py`）；按 (base_url,key) 复用 httpx 连接池 |
| `claude_cli.py` | `claude_cli` 协议的兼容层：用本机 Claude 订阅跑 `claude -p`，转发到通用运行器 |
| `agent_cli.py` + `agents/` | 通用命令行 Agent 运行器和每工具一份的配置（Gemini / MIMO / Kimi 模板） |
| `limiter.py` | 按上游账号的自适应并发窗口（429 收缩、成功回升）+ 可选 RPM |
| `core.py` | 链执行：重试、Retry-After、总截止时间、降级、空内容换下一个、按 Schema 校验输出 |
| `usage.py` | 调用记录：`llm.usage` 日志 JSON 行（失败记 WARNING）、内存环形缓冲、可选 JSONL 文件 |
| `embeddings.py` | 向量：`embed_for_task(text, "brain_embed")`，1024 维 |

## 大脑任务的路由

推荐用**中转站模式**：一个 OpenAI 兼容的中转站配齐聊天和向量。把 [`llm_models.relay.example.json`](llm_models.relay.example.json) 复制一份、按中转站的模型目录改 `model` 名，然后 `.env` 里设 `LLM_CONFIG_FILE` 指向它、填 `RELAY_API_KEY`。
配置文件里 `task_chains` 的 `brain_*` 任务直接指向中转站聊天模型（先 strong 后 fast 兜底），`embedding_tasks.brain_embed` 指向 1024 维向量模型（如 `bge-m3`）。
读收藏（`brain_extract`）和找关联（`brain_link`）每条收藏都要跑，用量最大，可以单独指向便宜的模型；本机用的 `config/llm_models.aihubmix.json` 就把这两个任务、本机转写的纠错（`brain_correct`）和主题页（`brain_topic_page`）给了 Claude Haiku 5.5，问答、日报等仍用 Sonnet（2026-12-28：20 条旧收藏对比，关联数量相同，费用约为 1/19）。纠错和主题页用低推理强度（`output_config.effort: low`），写得快些（2026-12-29：3 个主题对比，中小主题质量相近，大主题 Haiku 写得简略些，费用约为 1/25）。
中转站上的 Claude 模型用原生接口（模型上写 `"protocol": "anthropic"`），不要用 OpenAI 格式：本机的代理会切断 30 秒没有数据的连接，而原生接口边写边收，模型思考时约每 15 秒有一次心跳；OpenAI 格式没有心跳，思考超过 30 秒就断，边写边收也一样（2027-01-01 实测：之前 5 天断了 888 次；两个总是写不成的主题页改后一次写完）。推理强度在原生接口里写成 `"params": {"output_config": {"effort": "low"}}`。
不设 `RECALL_LLM_CLAUDE_CLI` 也能跑通全部大脑任务；配置文件的声明覆盖 `RECALL_*` 开关的默认值。
需要结构化输出的任务，网关把 JSON Schema 附在系统提示词末尾（各中转站对 `response_format` 的支持不一，所以不依赖它），返回后本地校验，不合格重试一次再换链里的下一个模型。

可选的本机通道（旧路径，保留作兜底）：

`RECALL_LLM_CLAUDE_CLI=1` 时，所有大脑任务（`brain_extract`、`brain_answer`、`brain_digest` 等）的链是
`[claude-cli-sonnet, strong]`：先用本机 Claude Code 的 Sonnet，失败（额度用完、超时、报错）时换 STRONG 档。
带输出格式（JSON Schema）的调用允许 3 轮，用来让命令行交出结构化结果。

`RECALL_EMBED_OLLAMA=1` 时，`brain_embed` 用本机 Ollama 的 `bge-m3`（`http://127.0.0.1:11434/v1`，不走系统代理，不需要 key）。
不启用时 `brain_embed` 走配置文件里的向量模型（`embedding_tasks`），没有配置文件则回退到 `memory_embed` 的配置（默认 SiliconFlow `BAAI/bge-m3`，读 `SILICONFLOW_API_KEY`）。

### 换向量模型时要一起换的距离

「够不够相近」靠余弦距离判断，而每个向量模型的距离分布不同。默认值按 bge-m3 校准；用 `text-embedding-3-small` 时，同样的内容距离大约大 0.1–0.2，沿用默认值会漏掉大部分该连上的内容。在 `.env` 里设：

| 变量 | 用在哪里 | 默认（bge-m3） | `text-embedding-3-small` |
|---|---|---|---|
| `RECALL_LINK_MAX_DISTANCE` | 找关联候选，之后由模型逐条判断 | 0.50 | 0.60 |
| `RECALL_TOPIC_MERGE_DISTANCE` | 新主题并入同大类的已有主题 | 0.22 | 0.38 |
| `RECALL_CONCEPT_MERGE_DISTANCE` | 新概念并入已有概念 | 0.15 | 0（不按距离合并） |
| `RECALL_TOPIC_MATCH_DISTANCE` | 问题命中主题 | 0.40 | 0.55 |
| `RECALL_DEEP_QUESTION_DISTANCE` | 和最近提问相关的旧收藏先精读 | 0.45 | 0.65 |
| `RECALL_TRAIL_NEAR` | 没精读的收藏挂到脉络：离一条精读内容这么近就挂 | 0.30 | 0.42 |
| `RECALL_TRAIL_PAIR_NEAR` / `RECALL_TRAIL_PAIR_SECOND` | 同上：离一条、同时离另一条这么近也挂 | 0.35 / 0.40 | 0.47 / 0.52 |

- 右边一列 2026-12-27 用 36 条模型写的测试收藏、56 个问题、68 对名称测得，数量少，有了几百条真实收藏后应该再测一次，尤其是脉络那三项。
- 概念不按距离合并，是因为 GPT-4 / GPT-5、公域流量 / 私域流量这类不同概念，比很多真正的同义词还近。同名和别名仍然会合并。
- 问答去掉无关片段的距离（`retrieval.FAR`，0.75）用 `text-embedding-3-small` 测过也合适，没有做成设置。
- 换模型后，库里旧的向量和新的不能混着比较，要重新计算。

STRONG 档沿用 env：`LLM_STRONG_BASE_URL` / `LLM_STRONG_API_KEY` / `LLM_STRONG_MODEL`，`LLM_STRONG_FALLBACK_MODEL` 作为链里的第二个模型；
附加请求字段用 `LLM_STRONG_PARAMS`（JSON 对象）。没有 key 的模型在链中自动跳过。

## 声明多个模型

三种方式，后者覆盖前者：

1. `LLM_CONFIG_FILE=/path/llm_models.json`（`.toml` 亦可）
2. `LLM_CONFIG_JSON='{"models":{...},"tiers":{...}}'`
3. `LLM_STRONG_CHAIN=kimi-k3,kimi-k2.6`（只改顺序，id 须已声明）；单个任务用 `LLM_<TASK>_CHAIN`，例如 `LLM_BRAIN_ANSWER_CHAIN`

示例见 [`llm_models.example.json`](llm_models.example.json)（价格为占位）；一个中转站配齐聊天和向量的最小示例见 [`llm_models.relay.example.json`](llm_models.relay.example.json)。模型字段：`provider`、`protocol`（`openai`|`anthropic`）、
`base_url`、`api_key_env`（逗号分隔多个 env 名，按序取第一个非空）、`model`、`price.input/output`（每百万 token）、
`price.currency`、`timeout`、`max_tokens`、`params`（原样并入请求体）、`max_concurrency` / `rpm` / `limit_group`。
provider 上的字段被模型继承，模型可覆盖。向量模型在 `"embedding_tasks": {"brain_embed": "模型 id"}` 里指定。

## 命令行 Agent（`agent_cli` 协议）

本机的命令行编码 Agent（Claude Code、Gemini CLI、MIMO CLI、Kimi CLI…）可以当模型用：用各自的订阅/登录态，不走 API 计费。
每个工具一份配置，在 `app/gateway/agents/` 下注册；新增一个工具只加一份配置，不改运行器和主流程。

- **快速开关**：`.env` 里 `RECALL_LLM_AGENT=gemini`，大脑任务链切到该 Agent（和 `RECALL_LLM_CLAUDE_CLI=1` 等价，只是换成任意工具）。
- **配置文件声明**：`{"models": {"gemini-pro": {"protocol": "agent_cli", "agent": "gemini", "model": "sonnet"}}}`，
  `model` 是别名，经该 Agent 配置里的 `models` 映射到目标 CLI 的模型名（如 `sonnet` → `gemini-2.5-pro`）。
- **安全约束与 Claude 一致**：空临时工作目录、剥离模型 API key（各配置的 `strip_env`）、调用时不给任何工具。
- **结构化输出**：配置声明 `native_json_schema` 的 Agent 才把 JSON Schema 作为命令行参数传入；其余 Agent 把 Schema 附在提示词里，网关本地校验，解析失败重试一次后换链里的下一个模型。`response_model` 校验始终不绕过。
- **参数模板**：内置的 Gemini / MIMO / Kimi 模板标注了 `needs_help_check`（参数未按该工具 `--help` 核对过）。自检会提示验证方法；用之前先跑 `--help` 确认或修改模板里的 `args`。

Claude 的调用方式保持原样（`claude_cli` 兼容层转发到通用运行器），固定安全参数见 `app/gateway/agents/claude.py`。

## 稳定性参数

| env | 默认 | 说明 |
| --- | --- | --- |
| `LLM_MAX_CONCURRENCY` | 8 | 每个上游账号的并发上限（Claude 命令行固定 2） |
| `LLM_RPM` | 0 | 每账号每分钟请求数，0 = 不限 |
| `LLM_QUEUE_TIMEOUT` | 10 | 本地排队最长秒数，超时视为 busy → 换下一个模型 |
| `LLM_MAX_RETRIES` | 2 | 同一模型对 5xx/连接错误的重试次数 |
| `LLM_MAX_RETRIES_RATE_LIMITED` | 4 | 同一模型对 429 的重试次数（指数退避 + Retry-After，封顶 `LLM_RETRY_AFTER_MAX`=5s） |
| `LLM_RETRY_ON_TIMEOUT` | 0 | 超时默认不重试同模型，直接降级 |
| `LLM_DEADLINE_FACTOR` | 2.0 | 单次调用总耗时上限 = 单次超时 × 系数（含重试、降级、排队） |
| `LLM_HTTP_MAX_CONNECTIONS` / `LLM_HTTP_MAX_KEEPALIVE` | 32 / 16 | httpx 连接池 |
| `LLM_USAGE_LOG` | 空 | 设为路径则把每次调用追加写入 JSONL |

401/403/400 不重试，直接换下一个模型。余额不足（402，或 403 且正文写着 balance is insufficient）也不原地重试，但算作限流：后台任务等半小时左右再试，不判失败，充值后自动继续。

## 观测

日志 logger `llm.usage`，每次上游尝试一行 JSON：`request_id, task, tier, model_id, model, attempt, ok, error, status, latency_ms, queue_ms, prompt_tokens, completion_tokens, cost, currency`。
失败的尝试记为 WARNING，出现在 `~/RecallData/logs/com.recall.web.log` 和 `com.recall.worker.log` 里。每天各通道的调用次数在「洞察」页的模型用量图里。
