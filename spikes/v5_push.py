"""V5 spike: Web Push to an iPhone home-screen web app (PWA).

Run with the project venv (needs pywebpush):
  .venv/bin/python spikes/v5_push.py            # serves http://127.0.0.1:8765
  tailscale serve --bg 8765                      # HTTPS at https://<mac>.<tailnet>.ts.net/

On the iPhone (Safari, signed in to the same tailnet): open the HTTPS address,
Share -> Add to Home Screen, open it from the home screen, tap the subscribe
button and allow notifications. Then send a test push from the Mac:
  curl -X POST http://127.0.0.1:8765/send

Keys and subscriptions live in ~/RecallData/v5/ (delete after the spike).
Self-check without a phone:  .venv/bin/python spikes/v5_push.py --selftest
Not production code.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from py_vapid import Vapid
from pywebpush import WebPushException, webpush

HOME = Path.home() / "RecallData" / "v5"
KEY = HOME / "vapid_private.pem"
SUBS = HOME / "subscriptions.json"
# VAPID 'sub' claim. Apple's push service rejects unreachable contacts such as mailto:…@localhost
# with 403 BadJwtToken (V5), so use an https URL; set RECALL_PUSH_CONTACT to this machine's HTTPS address.
CONTACT = os.getenv("RECALL_PUSH_CONTACT", "https://example.com")  # no path: py_vapid rejects one


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def vapid() -> Vapid:
    HOME.mkdir(parents=True, exist_ok=True)
    if not KEY.exists():
        v = Vapid()
        v.generate_keys()
        v.save_key(str(KEY))
    return Vapid.from_file(str(KEY))


def public_key(v: Vapid) -> str:
    raw = v.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return b64url(raw)


def load_subs() -> list[dict]:
    return json.loads(SUBS.read_text()) if SUBS.exists() else []


def send_all(payload: dict, subs: list[dict] | None = None) -> list[dict]:
    results = []
    for sub in subs if subs is not None else load_subs():
        t0 = time.perf_counter()
        try:
            r = webpush(sub, json.dumps(payload, ensure_ascii=False), vapid_private_key=str(KEY),
                        vapid_claims={"sub": CONTACT, "exp": int(time.time()) + 3600}, ttl=3600)
            results.append({"endpoint": sub["endpoint"][:60], "status": r.status_code,
                            "ms": round((time.perf_counter() - t0) * 1000)})
        except WebPushException as exc:
            results.append({"endpoint": sub["endpoint"][:60], "error": str(exc)[:200],
                            "status": getattr(exc.response, "status_code", None)})
    return results


PAGE = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="manifest" href="/manifest.webmanifest"><meta name="apple-mobile-web-app-capable" content="yes">
<title>Recall 推送测试</title>
<style>body{font:17px -apple-system,sans-serif;margin:2rem;line-height:1.5}button{font-size:17px;padding:.7em 1.2em}</style>
</head><body><h1>Recall 推送测试</h1>
<p id="mode"></p><button id="b">开启通知</button><pre id="log"></pre>
<script>
const KEY="__KEY__", log=t=>document.getElementById('log').textContent+=t+"\\n";
document.getElementById('mode').textContent = navigator.standalone || matchMedia('(display-mode: standalone)').matches
  ? '已从主屏幕打开 ✓' : '请先用 Safari 的「分享 → 添加到主屏幕」，再从主屏幕图标打开。';
const u8=s=>{s=s.replace(/-/g,'+').replace(/_/g,'/');s+='='.repeat((4-s.length%4)%4);return Uint8Array.from(atob(s),c=>c.charCodeAt(0))};
document.getElementById('b').onclick = async () => {
  try {
    if (!('serviceWorker' in navigator) || !('PushManager' in window)) return log('此浏览器不支持 Web Push（iPhone 需 iOS 16.4+ 且从主屏幕打开）');
    const reg = await navigator.serviceWorker.register('/sw.js');
    const perm = await Notification.requestPermission(); log('通知权限：' + perm);
    if (perm !== 'granted') return;
    const sub = await reg.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: u8(KEY)});
    const r = await fetch('/subscribe', {method:'POST', headers:{'content-type':'application/json'}, body: JSON.stringify(sub)});
    log('已订阅：' + (await r.text()));
  } catch (e) { log('失败：' + e) }
};
</script></body></html>"""

SW = """self.addEventListener('push', e => {
  const d = e.data ? e.data.json() : {title: 'Recall', body: '(空消息)'};
  e.waitUntil(self.registration.showNotification(d.title, {body: d.body, data: {url: d.url || '/'}}));
});
self.addEventListener('notificationclick', e => { e.notification.close(); e.waitUntil(clients.openWindow(e.notification.data.url)); });
"""

MANIFEST = {"name": "Recall 推送测试", "short_name": "Recall", "start_url": "/", "display": "standalone",
            "background_color": "#ffffff", "theme_color": "#4f46e5"}

app = FastAPI()


@app.get("/", response_class=HTMLResponse)
def index():
    return PAGE.replace("__KEY__", public_key(vapid()))


@app.get("/sw.js")
def sw():
    return Response(SW, media_type="text/javascript")


@app.get("/manifest.webmanifest")
def manifest():
    return JSONResponse(MANIFEST, media_type="application/manifest+json")


@app.post("/subscribe")
async def subscribe(req: Request):
    sub = await req.json()
    subs = [s for s in load_subs() if s["endpoint"] != sub["endpoint"]] + [sub]
    SUBS.write_text(json.dumps(subs))
    return {"ok": True, "count": len(subs), "push_service": sub["endpoint"].split("/")[2]}


@app.post("/send")
def send():
    return send_all({"title": "Recall 测试推送", "body": f"发送时间 {time.strftime('%H:%M:%S')}，点开回到页面", "url": "/"})


def selftest() -> None:
    """Encrypt and sign a push for a fake browser key pair and deliver it to a local mock push service."""
    import threading

    import uvicorn

    mock = FastAPI()
    got: dict = {}

    @mock.post("/push/{token}")
    async def receive(token: str, req: Request):
        got.update(headers=dict(req.headers), size=len(await req.body()))
        return Response(status_code=201)

    threading.Thread(target=uvicorn.run, args=(mock,), kwargs={"port": 8766, "log_level": "error"}, daemon=True).start()
    time.sleep(3)
    browser = ec.generate_private_key(ec.SECP256R1())
    p256dh = browser.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    vapid()
    sub = {"endpoint": "http://127.0.0.1:8766/push/abc", "keys": {"p256dh": b64url(p256dh), "auth": b64url(b"0123456789abcdef")}}
    print("public key length:", len(public_key(vapid())))
    print("send:", send_all({"title": "t", "body": "中文正文"}, [sub]))
    h = got.get("headers", {})
    print("mock got: content-encoding=%s, ttl=%s, auth=%s..., body=%s bytes" % (
        h.get("content-encoding"), h.get("ttl"), h.get("authorization", "")[:12], got.get("size")))


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        import uvicorn

        uvicorn.run(app, host="127.0.0.1", port=8765)
