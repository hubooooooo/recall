"""Log in to platforms in Recall's dedicated collection browser (design §5.2).

    python scripts/recall_login.py                 # B 站 and 抖音 (needed for downloads)
    python scripts/recall_login.py youtube x       # any of: bilibili douyin youtube x
    python scripts/recall_login.py --check         # show which platforms are logged in

A visible Chromium window opens with one tab per login page. Log in, then close
the window. The login is stored in ~/RecallData/browser-profile (mode 700),
separate from your everyday browser; Recall only reads with it, never posts.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.brain.collectors import browser  # noqa: E402

NAMES = {"bilibili": "B 站", "douyin": "抖音", "youtube": "YouTube", "x": "X"}


def main(argv: list[str]) -> int:
    try:
        import playwright  # noqa: F401
    except ImportError:
        print("需要先安装 Playwright：pip install -r requirements-brain.txt && python -m playwright install chromium")
        return 1
    if "--check" in argv:
        for platform, name in NAMES.items():
            print(f"{name:8} {'已登录' if browser.logged_in(platform) else '未登录'}")
        return 0
    platforms = [a for a in argv if a in browser.LOGIN_PAGES] or ["bilibili", "douyin"]
    print("将打开采集浏览器：" + "、".join(NAMES[p] for p in platforms))
    print("在每个标签页里登录，全部完成后关闭浏览器窗口。")
    browser.login(platforms)
    for platform in platforms:
        print(f"{NAMES[platform]:8} {'已登录 ✓' if browser.logged_in(platform) else '未检测到登录'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
