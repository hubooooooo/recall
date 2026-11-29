# iPhone 快捷指令：分享到 Recall

在抖音、B 站、YouTube、小宇宙、X 或 Safari 里点「分享」，选「存到 Recall」，链接就会发到家里的 Mac，几分钟后在 Recall 里能看到摘要和关联。

## 准备

1. Mac 上的 Recall 已经在运行（`python scripts/recall_doctor.py` 全部正常），并且用 `tailscale serve` 发布了 HTTPS 地址，例如 `https://hubos-macbook-pro.tail053ff4.ts.net`。
2. iPhone 装了 Tailscale，登录和 Mac 同一个账号。
3. 在 Recall 网页的「设置 → 快捷指令设备令牌」里生成一个令牌（以 `rcl_` 开头）。**令牌只显示一次**，先复制下来。

## 创建快捷指令

1. 打开「快捷指令」App，点右上角「＋」，把名字改成「存到 Recall」。
2. 点底部的 ⓘ（详细信息），打开「在共享表单中显示」，接收类型只勾选「URL」和「文本」。
3. 添加操作「获取 URL 内容」，设置为：
   - URL：`https://你的地址.ts.net/api/brain/inbox`
   - 方法：`POST`
   - 头部：添加一项，键 `Authorization`，值 `Bearer rcl_你的令牌`
   - 请求体：`JSON`，添加一个「文本」字段，键 `text`，值选变量「快捷指令输入」
4. 添加操作「获取词典值」：获取 `data` 里的 `message`（直接选「获取 URL 内容」的结果，键填 `data.message` 即可）。
5. 添加操作「显示通知」，内容选上一步的「词典值」。

完成后，在任意 App 里分享一个链接，选「存到 Recall」，会弹出「已收到，正在处理」或「这条之前已经收藏过了」。

## 可选：带一句备注

在第 3 步的请求体里再加一个「文本」字段，键 `note`，值选「要求输入」。分享时会让你写一句「为什么收藏」，它会和内容一起交给 AI 理解。

## 常见问题

- **提示连接失败**：iPhone 的 Tailscale 没连上。iPhone 同时只能开一个 VPN，开着 Shadowrocket 等代理时 Tailscale 会断开，切回 Tailscale 再分享。
- **提示「设备令牌无效或已撤销」**：令牌被撤销了，或者复制时少了字符。到设置里重新生成。
- **提示「没有在分享内容里找到链接」**：这个 App 分享出来的只有文字。复制链接后在 Recall 首页粘贴。
- **B 站、抖音的内容处理失败，提示需要登录**：在 Mac 上运行 `python scripts/recall_login.py`，在弹出的采集浏览器里登录，然后在 Recall 里点「重试」。
- 令牌只能用来**提交链接**，不能读取你的任何收藏。丢失手机时在设置里撤销即可。
