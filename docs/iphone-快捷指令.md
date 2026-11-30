# iPhone 快捷指令：分享到 Recall

在抖音、B 站、YouTube、小宇宙、X 或 Safari 里点「分享」，选「存到 Recall」，链接就会发到家里的 Mac，几分钟后在 Recall 里能看到摘要和关联。

## 安装（推荐，一分钟）

1. Mac 上 `.env` 已设置 `RECALL_TAILSCALE_LOGIN`（你的 Tailscale 登录名），并运行过一次 `python scripts/recall_shortcut.py`，它会生成签好名的 `~/RecallData/存到 Recall.shortcut`。
2. iPhone 打开 Tailscale，保持连接。
3. 在 iPhone 上打开 Recall →「设置」→ 点「安装「存到 Recall」」，下载后点「添加快捷指令」。iPhone 和 Mac 用不同的 Apple ID 也没关系。
4. 第一次分享时，iPhone 会问是否允许连接到 `…ts.net`，选「始终允许」。

快捷指令里没有任何密钥：Mac 靠 Tailscale 认出请求来自你本人。换了地址（`RECALL_PUBLIC_URL`）后重新运行 `recall_shortcut.py` 并重新安装。

## 手动创建（不经过 Tailscale 时）

1. 在 Recall 网页的「设置 → 快捷指令设备令牌」里生成一个令牌（以 `rcl_` 开头）。**令牌只显示一次**，先复制下来。
2. 打开「快捷指令」App，点右上角「＋」，把名字改成「存到 Recall」；点 ⓘ，打开「在共享表单中显示」，接收类型只勾选「URL」和「文本」。
3. 添加操作「获取 URL 内容」：URL 填 `https://你的地址.ts.net/api/brain/inbox`，方法 `POST`，头部加 `Authorization` = `Bearer rcl_你的令牌`，请求体选 `JSON`，加一个「文本」字段，键 `text`，值选「快捷指令输入」。
4. 添加操作「获取词典值」，键填 `message`；再添加「显示通知」，内容选「词典值」。

完成后，在任意 App 里分享一个链接，选「存到 Recall」，会弹出「已收到，正在处理」或「这条之前已经收藏过了」。

## 常见问题

- **提示连接失败**：iPhone 的 Tailscale 没连上。iPhone 同时只能开一个 VPN，开着 Shadowrocket 等代理时 Tailscale 会断开，切回 Tailscale 再分享。
- **提示「需要设备令牌」**：请求没有经过 Tailscale，或 `.env` 里的 `RECALL_TAILSCALE_LOGIN` 和 Tailscale 登录名不一致。
- **提示「设备令牌无效或已撤销」**：令牌被撤销了，或者复制时少了字符。到设置里重新生成。
- **提示「没有在分享内容里找到链接」**：这个 App 分享出来的只有文字。复制链接后在 Recall 首页粘贴。
- **B 站、抖音的内容处理失败，提示需要登录**：在 Mac 上运行 `python scripts/recall_login.py`，在弹出的采集浏览器里登录，然后在 Recall 里点「重试」。
- 令牌只能用来**提交链接**，不能读取你的任何收藏。丢失手机时在设置里撤销即可。
