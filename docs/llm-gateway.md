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
| `providers.py` | 协议：OpenAI 兼容 `/chat/completions`、Anthropic `/v1/messages`、本机 Claude Code 命令行（`claude_cli.py`）；按 (base_url,key) 复用 httpx 连接池 |
| `claude_cli.py` | 用本机 Claude 订阅跑 `claude -p`：不带任何工具、MCP 和用户设置，空的临时目录，去掉 `ANTHROPIC_API_KEY` |
| `limiter.py` | 按上游账号的自适应并发窗口（429 收缩、成功回升）+ 可选 RPM |
| `core.py` | 链执行：重试、Retry-After、总截止时间、降级、空内容换下一个、按 Schema 校验输出 |
| `usage.py` | 调用记录：`llm.usage` 日志 JSON 行（失败记 WARNING）、内存环形缓冲、可选 JSONL 文件 |
| `embeddings.py` | 向量：`embed_for_task(text, "brain_embed")`，1024 维 |

## 大脑任务的路由

推荐用**中转站模式**：一个 OpenAI 兼容的中转站配齐聊天和向量。把 [`llm_models.relay.example.json`](llm_models.relay.example.json) 复制一份、按中转站的模型目录改 `model` 名，然后 `.env` 里设 `LLM_CONFIG_FILE` 指向它、填 `RELAY_API_KEY`。
配置文件里 `task_chains` 的 `brain_*` 任务直接指向中转站聊天模型（先 strong 后 fast 兜底），`embedding_tasks.brain_embed` 指向 1024 维向量模型（如 `bge-m3`）。
不设 `RECALL_LLM_CLAUDE_CLI` 也能跑通全部大脑任务；配置文件的声明覆盖 `RECALL_*` 开关的默认值。

可选的本机通道（旧路径，保留作兜底）：

`RECALL_LLM_CLAUDE_CLI=1` 时，所有大脑任务（`brain_extract`、`brain_answer`、`brain_digest` 等）的链是
`[claude-cli-sonnet, strong]`：先用本机 Claude Code 的 Sonnet，失败（额度用完、超时、报错）时换 STRONG 档。
带输出格式（JSON Schema）的调用允许 3 轮，用来让命令行交出结构化结果。

`RECALL_EMBED_OLLAMA=1` 时，`brain_embed` 用本机 Ollama 的 `bge-m3`（`http://127.0.0.1:11434/v1`，不走系统代理，不需要 key）。
不启用时 `brain_embed` 走配置文件里的向量模型（`embedding_tasks`），没有配置文件则回退到 `memory_embed` 的配置（默认 SiliconFlow `BAAI/bge-m3`，读 `SILICONFLOW_API_KEY`）。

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

401/403/400 不重试，直接换下一个模型。

## 观测

日志 logger `llm.usage`，每次上游尝试一行 JSON：`request_id, task, tier, model_id, model, attempt, ok, error, status, latency_ms, queue_ms, prompt_tokens, completion_tokens, cost, currency`。
失败的尝试记为 WARNING，出现在 `~/RecallData/logs/com.recall.web.log` 和 `com.recall.worker.log` 里。每天各通道的调用次数在「洞察」页的模型用量图里。
