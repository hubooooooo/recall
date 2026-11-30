"""Print a one-time link that pairs a browser (Mac or iPhone) with the Recall owner.

    python scripts/recall_pair.py            # link valid for 10 minutes
    python scripts/recall_pair.py --init     # first run: also create RECALL_OWNER_USER_ID in .env

Open the link on the device to pair; afterwards that browser is the owner for 30
days and renews itself on every visit. Needs AUTH_SECRET and RECALL_PUBLIC_URL
(e.g. https://mac.tailnet.ts.net) in the environment or .env.
"""
from __future__ import annotations

import os
import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(ROOT / ".env")


def _init_owner() -> str:
    env = ROOT / ".env"
    text = env.read_text(encoding="utf-8") if env.exists() else ""
    found = re.search(r"^\s*RECALL_OWNER_USER_ID=(\S+)", text, re.M)  # commented-out lines do not count
    if found:
        os.environ["RECALL_OWNER_USER_ID"] = found.group(1)
        return found.group(1)
    owner = "owner_" + secrets.token_hex(8)
    env.write_text(text.rstrip("\n") + ("\n" if text else "") + f"RECALL_OWNER_USER_ID={owner}\n", encoding="utf-8")
    os.environ["RECALL_OWNER_USER_ID"] = owner
    print(f"已在 .env 写入 RECALL_OWNER_USER_ID={owner}")
    return owner


def main() -> int:
    _load_env()
    if "--init" in sys.argv:
        _init_owner()
    from app.brain import owner

    try:
        url = owner.pairing_url()
    except RuntimeError as exc:
        print(f"无法生成配对链接：{exc}。首次使用请加 --init。", file=sys.stderr)
        return 1
    print("在要配对的设备上打开下面的链接（10 分钟内有效）：\n")
    print(url + "\n")
    try:
        import qrcode

        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.print_ascii(invert=True)
        print("\n也可以用 iPhone 相机扫上面的二维码。")
    except ImportError:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
