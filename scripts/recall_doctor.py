"""Check everything Recall needs on this Mac, in plain language.

    python scripts/recall_doctor.py

Each line is ✓ (ok), ! (works but needs attention) or ✗ (broken), with what to
do. Exit code 1 when anything is broken. Reads configuration from .env.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
results: list[tuple[str, str, str]] = []


def report(status: str, name: str, detail: str = "") -> None:
    results.append((status, name, detail))
    print(f" {status}  {name}" + (f" — {detail}" if detail else ""))


def check_env() -> None:
    for key, why in (("AUTH_SECRET", "网页会话签名"), ("RECALL_OWNER_USER_ID", "运行 scripts/recall_pair.py --init"),
                     ("RECALL_PUBLIC_URL", "对外访问地址（腾讯云中转域名或 tailnet 名）")):
        report("✓" if os.getenv(key) else ("!" if key == "RECALL_PUBLIC_URL" else "✗"), key,
               "" if os.getenv(key) else f"未设置（{why}）")
    report("✓" if os.getenv("RECALL_TAILSCALE_LOGIN") else "!", "RECALL_TAILSCALE_LOGIN",
           "" if os.getenv("RECALL_TAILSCALE_LOGIN") else "未设置（可选：走 Tailscale 免令牌分享才需要；默认用快捷指令里的设备令牌）")


def _flag_on(name: str) -> bool:
    return (os.getenv(name) or "").strip().lower() in ("1", "true", "yes")


def check_tools() -> None:
    from app.brain import config

    tool, hint = "ffmpeg", "scripts/recall_setup.sh 会安装"
    path = config.bin_path(tool)
    found = Path(path).exists() or shutil.which(path)
    report("✓" if found else "✗", tool, path if found else hint)


def check_transcribe() -> None:
    """Cloud STT or local whisper — either one is enough; show which is in use."""
    from app.brain import config
    from app.brain.pipeline import stt

    model, cli = config.whisper_model(), config.bin_path("whisper-cli")
    local = model.exists() and bool(Path(cli).exists() or shutil.which(cli))
    if stt.configured() and local:
        report("✓", "转写", f"云端 STT（{stt.describe()}），本地 whisper 兜底")
    elif stt.configured():
        report("✓", "转写", f"云端 STT（{stt.describe()}）")
    elif local:
        report("✓", "转写", "本地 whisper")
    else:
        report("✗", "转写", "云端转写和本地 whisper 都没配：设置 RECALL_STT_BASE_URL 和 RECALL_STT_API_KEY"
                          "（中转站模式下填同一地址和 RELAY_API_KEY），或运行 scripts/recall_setup.sh --with-local-models 安装本地 whisper")


def check_ollama() -> None:
    if not _flag_on("RECALL_EMBED_OLLAMA"):
        report("!", "Ollama", "未启用（可选：本机向量通道 RECALL_EMBED_OLLAMA=1）")
        return
    import httpx

    base = (os.getenv("RECALL_OLLAMA_URL") or "http://127.0.0.1:11434/v1").removesuffix("/v1")
    try:
        with httpx.Client(trust_env=False, timeout=5) as client:
            tags = client.get(f"{base}/api/tags").json()
        names = [m["name"] for m in tags.get("models", [])]
        has = any(n.startswith("bge-m3") for n in names)
        report("✓" if has else "✗", "Ollama + bge-m3", "运行中" if has else "运行中但没有 bge-m3：ollama pull bge-m3")
    except Exception as exc:  # noqa: BLE001
        report("✗", "Ollama", f"连不上 {base}（{type(exc).__name__}）：启动 ollama serve")


def check_embeddings() -> None:
    """The embedding model every import batch needs: configured, and answering a tiny call."""
    from app.gateway import embeddings, providers
    from app.gateway.config import ConfigError, get_config

    try:
        spec = get_config().embedding_model("brain_embed")
    except ConfigError as exc:
        report("✗", "向量模型", f"配置有误：{exc}")
        return
    if not spec.has_key():
        report("✗", "向量模型", "没有可用的 key：在模型配置文件里指定 brain_embed（docs/llm-gateway.md），"
                             "或设置 SILICONFLOW_API_KEY，或启用 RECALL_EMBED_OLLAMA=1")
        return
    try:
        embeddings.embed_for_task("自检", "brain_embed", timeout=15)
        report("✓", "向量模型", f"{spec.model}（{spec.base_url}）")
    except providers.ProviderError as exc:
        report("✗", "向量模型", f"{spec.model} 调用失败（{exc.kind}）：{exc}；检查服务是否在运行、地址和 key 是否正确")


def check_claude() -> None:
    if not _flag_on("RECALL_LLM_CLAUDE_CLI"):
        report("!", "Claude Code CLI", "未启用（可选：本机订阅通道 RECALL_LLM_CLAUDE_CLI=1）")
        return
    from app.gateway import claude_cli

    if not claude_cli.available():
        report("✗", "Claude Code CLI", "找不到 claude 命令")
        return
    try:
        out = subprocess.run([claude_cli.binary(), "auth", "status"], capture_output=True, text=True, timeout=20)
        data = json.loads(out.stdout or "{}")
    except Exception as exc:  # noqa: BLE001
        report("!", "Claude Code 登录", f"无法读取登录状态（{type(exc).__name__}）")
        return
    method = data.get("authMethod") or data.get("auth_method") or ""
    expires = data.get("loginExpiresAt") or data.get("expiresAt")
    detail = f"登录方式 {method or '未知'}"
    status = "✓" if data.get("loggedIn", True) else "✗"
    if expires:
        try:
            when = datetime.fromisoformat(str(expires).replace("Z", "+00:00"))
            days = (when - datetime.now(timezone.utc)).days
            detail += f"，{days} 天后过期"
            if days < 7:
                status = "!" if days >= 0 else "✗"
                detail += "：运行 claude 重新登录"
        except ValueError:
            pass
    if method and "api" in method.lower():
        status, detail = "!", detail + "（走 API 计费，不是订阅额度）"
    report(status, "Claude Code 登录", detail)


def check_agents() -> None:
    """CLI agents chosen by the model config: binary present, and each template's own caveat."""
    from app.gateway import agent_cli
    from app.gateway.agents import all_agents
    from app.gateway.config import PROTOCOL_AGENT_CLI, get_config

    used = {spec.agent for spec in get_config().models.values() if spec.protocol == PROTOCOL_AGENT_CLI}
    for name in sorted(used):
        agent = all_agents().get(name)
        if agent is None:
            report("✗", f"agent {name}", "配置引用了未注册的 agent：app/gateway/agents/")
            continue
        binary = agent_cli.binary(agent)
        if not binary:
            report("✗", f"agent {name}", f"找不到命令（{'、'.join(agent.binary_names)}）：{agent.verify_hint}")
            continue
        detail = binary
        if agent.needs_help_check:
            report("!", f"agent {name}", f"{detail}；参数模板未按 --help 核对：{agent.verify_hint}")
            continue
        try:
            out = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=15)
            first = (out.stdout or out.stderr or "").strip().splitlines()[:1]
            detail = f"{detail}；{first[0]}" if first else detail
        except Exception as exc:  # noqa: BLE001
            detail = f"{detail}；无法读取版本（{type(exc).__name__}）"
        report("✓", f"agent {name}", detail)


def check_chat() -> None:
    try:
        import ag_ui.core  # noqa: F401 - /api/brain/agui needs it (requirements.txt)
    except ImportError:
        report("✗", "对话接口", "缺少 ag-ui-protocol，提问会失败：bash scripts/recall_setup.sh")
        return
    report("✓", "对话接口", "ag-ui-protocol 已安装")


def check_browser() -> None:
    try:
        import playwright  # noqa: F401
    except ImportError:
        report("✗", "采集浏览器", "pip install -r requirements-brain.txt && python -m playwright install chromium")
        return
    from app.brain.collectors import browser

    if not browser.available():
        report("!", "采集浏览器", "还没登录过任何平台：python scripts/recall_login.py")
        return
    for platform, name in (("bilibili", "B 站"), ("douyin", "抖音"), ("youtube", "YouTube")):
        try:
            ok = browser.logged_in(platform)
        except Exception as exc:  # noqa: BLE001 - e.g. browser not installed
            report("✗", f"{name} 登录", f"无法启动采集浏览器（{type(exc).__name__}）：python -m playwright install chromium")
            return
        report("✓" if ok else "!", f"{name} 登录", "" if ok else f"未登录：python scripts/recall_login.py {platform}")


def check_relay() -> None:
    """Phone access through the relay: the public URL must resolve, speak HTTPS and be Recall."""
    import httpx

    public = (os.getenv("RECALL_PUBLIC_URL") or "").strip()
    if not public:
        report("!", "对外访问", "未设置 RECALL_PUBLIC_URL：手机只能在同一网络访问。腾讯云中转配置见 docs/腾讯云中转.md")
        return
    try:
        resp = httpx.get(public.rstrip("/") + "/health", timeout=15, follow_redirects=False)
        body = resp.json() if resp.status_code == 200 else {}
    except Exception as exc:  # noqa: BLE001
        report("✗", "对外访问", f"{public} 打不开（{type(exc).__name__}）：检查域名解析、中转服务和 Mac 侧隧道客户端")
        return
    if resp.status_code == 200 and body.get("service") == "recall":
        report("✓", "对外访问", f"{public} 正常（Recall {body.get('version', '')}）")
    else:
        report("✗", "对外访问", f"{public}/health 返回的不是 Recall（HTTP {resp.status_code}）：检查反向代理转发目标")


def check_tailscale() -> None:
    """Legacy access channel: informative only, the relay (check_relay) is the default."""
    cli = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    if not Path(cli).exists():
        report("!", "Tailscale", "未安装（可选：老的访问方式，走腾讯云中转不需要）")
        return
    try:
        serve = subprocess.run([cli, "serve", "status"], capture_output=True, text=True, timeout=15).stdout
    except Exception:  # noqa: BLE001
        serve = ""
    port = os.getenv("PORT", "8787")
    if f"127.0.0.1:{port}" in serve:
        report("✓", "tailscale serve", "已发布（可选的旧通道）")
    else:
        report("!", "tailscale serve", f"未发布（可选：不需要就不用管；需要时 tailscale serve --bg {port}）")


def check_database() -> None:
    from app import db
    from app.brain import config
    from app.data_access import brain, user_scope

    db.init_db()
    owner = config.owner_id()
    if not owner:
        return
    with user_scope(owner):
        stages = brain.stage_counts()
        usage = brain.usage_for_day()
    report("✓", "内容库", f"{db.DB_PATH}；已完成 {stages.get('done', 0)} 条，失败 {stages.get('failed', 0)} 条，"
                       f"今日模型调用 {sum(usage.values())} 次")


def main() -> int:
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    print("Recall 自检\n")
    for check in (check_env, check_tools, check_transcribe, check_ollama, check_embeddings, check_claude, check_agents,
                  check_chat, check_browser, check_relay, check_tailscale, check_database):
        try:
            check()
        except Exception as exc:  # noqa: BLE001 - one broken check must not hide the others
            report("✗", check.__name__.removeprefix("check_"), f"检查出错：{type(exc).__name__}: {exc}")
    broken = sum(1 for s, _, _ in results if s == "✗")
    print(f"\n{'全部正常' if not broken else f'{broken} 项需要处理'}")
    return 1 if broken else 0


if __name__ == "__main__":
    raise SystemExit(main())
