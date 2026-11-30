"""Log in to platforms in Recall's dedicated collection browser (design §5.2).

    python scripts/recall_login.py                 # B 站 and 抖音 (needed for downloads)
    python scripts/recall_login.py youtube x       # any of: bilibili douyin youtube x
    python scripts/recall_login.py --check         # show which platforms are logged in

A visible Chromium window opens with one tab per login page. Log in; the window
closes by itself once the login is detected. The login is stored in ~/RecallData/browser-profile (mode 700),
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
    print("在打开的窗口里登录。检测到登录成功后窗口会自动关闭（最多等 15 分钟）。", flush=True)
    print("如果后台正在同步，会先等它用完采集浏览器（通常几秒）。", flush=True)
    try:
        done = browser.login(platforms, on_login=lambda p: print(f"{NAMES[p]}：检测到登录 ✓", flush=True))
    except browser.BrowserBusy:
        print("采集浏览器一直被后台任务占用，请过几分钟再试。")
        return 1
    for platform in platforms:
        ok = done[platform] and browser.logged_in(platform)
        print(f"{NAMES[platform]:8} {'已登录并保存 ✓' if ok else '未检测到登录'}", flush=True)
    return 0 if all(done.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
