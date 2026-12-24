"""Build the "存到 Recall" iPhone/Mac Shortcut and sign it for import.

    python scripts/recall_shortcut.py            # writes ~/RecallData/存到 Recall.shortcut

The iPhone downloads it from Recall's Settings page («安装快捷指令»), so it works even
when the phone and this Mac use different Apple IDs; it is signed for anyone to import.

The Shortcut appears in the share sheet for links and text, posts what was shared
to RECALL_PUBLIC_URL/api/brain/inbox with a device token (rcl_…) in the Authorization
header, and shows the server's "message" as a notification. The token is the default
authentications since the Tencent Cloud relay rework: it works through any reverse
proxy and needs no Tailscale. (The legacy no-token path still exists: requests that
``tailscale serve`` forwards with the owner's verified login are accepted too when
RECALL_TAILSCALE_LOGIN is set.)

Each run mints a fresh token and revokes earlier ones for this same Shortcut, so a
regenerated file never leaves stale tokens behind.
"""
from __future__ import annotations

import os
import plistlib
import secrets
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "存到 Recall"
TOKEN_NAME = "存到 Recall（快捷指令）"


def _text(string: str, attachments: dict | None = None) -> dict:
    return {"Value": {"string": string, "attachmentsByRange": attachments or {}},
            "WFSerializationType": "WFTextTokenString"}


def _dict(items: list[tuple[str, dict]]) -> dict:
    return {"Value": {"WFDictionaryFieldValueItems": [
        {"WFItemType": 0, "WFKey": _text(key), "WFValue": value} for key, value in items
    ]}, "WFSerializationType": "WFDictionaryFieldValue"}


def workflow(public_url: str, token: str = "") -> dict:
    request_id, value_id = str(uuid.uuid4()).upper(), str(uuid.uuid4()).upper()
    shared = _text("￼", {"{0, 1}": {"Type": "ExtensionInput"}})
    request: dict = {
        "UUID": request_id,
        "WFURL": public_url.rstrip("/") + "/api/brain/inbox",
        "WFHTTPMethod": "POST",
        "WFHTTPBodyType": "JSON",
        "WFJSONValues": _dict([("text", shared)]),
    }
    if token:  # the device token authenticates the Shortcut through any reverse proxy
        request["WFHTTPHeaders"] = _dict([("Authorization", _text(f"Bearer {token}"))])
    return {
        "WFWorkflowClientVersion": "2302.0.4",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": 463140863, "WFWorkflowIconGlyphNumber": 59511},
        "WFWorkflowImportQuestions": [],
        "WFWorkflowTypes": ["ActionExtension"],
        "WFWorkflowInputContentItemClasses": ["WFURLContentItem", "WFStringContentItem"],
        "WFWorkflowHasShortcutInputVariables": True,
        "WFWorkflowActions": [
            {"WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
             "WFWorkflowActionParameters": request},
            {"WFWorkflowActionIdentifier": "is.workflow.actions.getvalueforkey",
             "WFWorkflowActionParameters": {
                 "UUID": value_id,
                 "WFGetDictionaryValueType": "Value",
                 "WFDictionaryKey": "message",
                 "WFInput": {"Value": {"Type": "ActionOutput", "OutputUUID": request_id, "OutputName": "URL 的内容"},
                             "WFSerializationType": "WFTextTokenAttachment"},
             }},
            {"WFWorkflowActionIdentifier": "is.workflow.actions.notification",
             "WFWorkflowActionParameters": {
                 "WFNotificationActionTitle": "Recall",
                 "WFNotificationActionBody": _text("￼", {"{0, 1}": {
                     "Type": "ActionOutput", "OutputUUID": value_id, "OutputName": "词典值"}}),
                 "WFNotificationActionSound": False,
             }},
        ],
    }


def mint_device_token() -> str:
    """A fresh rcl_ token for this Shortcut; earlier ones for the same Shortcut go away."""
    from app import db
    from app.brain import config as brain_config
    from app.data_access import brain, user_scope

    db.init_db()
    owner = brain_config.owner_id()
    if not owner:
        raise RuntimeError("还没有主人身份：先运行 python scripts/recall_pair.py --init")
    with user_scope(owner):
        for row in brain.list_device_tokens():
            if row.get("device_name") == TOKEN_NAME:
                brain.revoke_device_token(row["id"])
        token = "rcl_" + secrets.token_urlsafe(24)
        brain.add_device_token(token, TOKEN_NAME)
    return token


def main() -> int:
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    public_url = (os.getenv("RECALL_PUBLIC_URL") or "").strip()
    if not public_url.startswith("https://"):
        print("需要先在 .env 里设置 RECALL_PUBLIC_URL（对外访问地址，例如 https://你的域名）", file=sys.stderr)
        return 1
    try:
        token = mint_device_token()
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    data_root = Path(os.getenv("RECALL_DATA_ROOT") or Path.home() / "RecallData").expanduser()
    out = data_root / f"{NAME}.shortcut"
    with tempfile.TemporaryDirectory() as tmp:
        unsigned = Path(tmp) / "unsigned.shortcut"
        unsigned.write_bytes(plistlib.dumps(workflow(public_url, token), fmt=plistlib.FMT_BINARY))
        result = subprocess.run(["shortcuts", "sign", "--mode", "anyone",
                                 "--input", str(unsigned), "--output", str(out)], capture_output=True, text=True)
    if result.returncode != 0 or not out.exists():
        print(f"签名失败：{(result.stderr or result.stdout).strip()}", file=sys.stderr)
        return 1
    print(f"已生成：{out}\n设备令牌已写入快捷指令（只存了哈希，可以随时在设置里撤销）。\n"
          f"在 iPhone 上打开 Recall →「设置」→「安装快捷指令」即可导入。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
