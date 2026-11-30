"""Build the "存到 Recall" iPhone/Mac Shortcut and sign it for import.

    python scripts/recall_shortcut.py            # writes ~/RecallData/存到 Recall.shortcut

The iPhone downloads it from Recall's Settings page («安装快捷指令»), so it works even
when the phone and this Mac use different Apple IDs; it is signed for anyone to import.

The Shortcut appears in the share sheet for links and text, posts what was shared
to RECALL_PUBLIC_URL/api/brain/inbox, and shows the server's "message" as a
notification. It holds no secret: the server recognises the owner by the Tailscale
identity that ``tailscale serve`` attaches (RECALL_TAILSCALE_LOGIN).
"""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "存到 Recall"


def _text(string: str, attachments: dict | None = None) -> dict:
    return {"Value": {"string": string, "attachmentsByRange": attachments or {}},
            "WFSerializationType": "WFTextTokenString"}


def workflow(public_url: str) -> dict:
    request_id, value_id = str(uuid.uuid4()).upper(), str(uuid.uuid4()).upper()
    shared = _text("￼", {"{0, 1}": {"Type": "ExtensionInput"}})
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
             "WFWorkflowActionParameters": {
                 "UUID": request_id,
                 "WFURL": public_url.rstrip("/") + "/api/brain/inbox",
                 "WFHTTPMethod": "POST",
                 "WFHTTPBodyType": "JSON",
                 "WFJSONValues": {"Value": {"WFDictionaryFieldValueItems": [
                     {"WFItemType": 0, "WFKey": _text("text"), "WFValue": shared},
                 ]}, "WFSerializationType": "WFDictionaryFieldValue"},
             }},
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


def main() -> int:
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    public_url = (os.getenv("RECALL_PUBLIC_URL") or "").strip()
    if not public_url.startswith("https://"):
        print("需要先在 .env 里设置 RECALL_PUBLIC_URL（https://…ts.net）", file=sys.stderr)
        return 1
    data_root = Path(os.getenv("RECALL_DATA_ROOT") or Path.home() / "RecallData").expanduser()
    out = data_root / f"{NAME}.shortcut"
    with tempfile.TemporaryDirectory() as tmp:
        unsigned = Path(tmp) / "unsigned.shortcut"
        unsigned.write_bytes(plistlib.dumps(workflow(public_url), fmt=plistlib.FMT_BINARY))
        result = subprocess.run(["shortcuts", "sign", "--mode", "anyone",
                                 "--input", str(unsigned), "--output", str(out)], capture_output=True, text=True)
    if result.returncode != 0 or not out.exists():
        print(f"签名失败：{(result.stderr or result.stdout).strip()}", file=sys.stderr)
        return 1
    print(f"已生成：{out}\n在 iPhone 上打开 Recall →「设置」→「安装快捷指令」即可导入。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
