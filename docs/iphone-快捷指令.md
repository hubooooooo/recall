# iPhone 快捷指令：分享到 Recall

在抖音、B 站、YouTube、小宇宙、X 或 Safari 里点「分享」，选「存到 Recall」，链接就会发到家里的 Mac，几分钟后在 Recall 里能看到摘要和关联。

## 安装（推荐，一分钟）

1. Mac 上 `.env` 已设置 `RECALL_PUBLIC_URL`（对外访问地址，见 [腾讯云中转](腾讯云中转.md)），并运行 `python scripts/recall_shortcut.py`。
   它会生成签好名的 `~/RecallData/存到 Recall.shortcut`，快捷指令里已写入一个设备令牌（以 `rcl_` 开头，库里只存哈希，可随时撤销）。
2. 在 iPhone 上打开 Recall →「设置」→ 点「安装「存到 Recall」」，下载后点「添加快捷指令」。iPhone 和 Mac 用不同的 Apple ID 也没关系。
3. 第一次分享时，iPhone 会问是否允许连接到你的域名，选「始终允许」。

换了地址（`RECALL_PUBLIC_URL`）后重新运行 `recall_shortcut.py` 并重新安装；每次重新生成都会换一个新的设备令牌并作废旧的。

## 手动创建（不生成快捷指令文件时）

1. 在 Recall 网页的「设置 → 快捷指令设备令牌」里生成一个令牌（以 `rcl_` 开头）。**令牌只显示一次**，先复制下来。
2. 打开「快捷指令」App，点右上角「＋」，把名字改成「存到 Recall」；点 ⓘ，打开「在共享表单中显示」，接收类型只勾选「URL」和「文本」。
3. 添加操作「获取 URL 内容」：URL 填 `https://你的域名/api/brain/inbox`，方法 `POST`，头部加 `Authorization` = `Bearer rcl_你的令牌`，请求体选 `JSON`，加一个「文本」字段，键 `text`，值选「快捷指令输入」。
4. 添加操作「获取词典值」，键填 `message`；再添加「显示通知」，内容选「词典值」。

完成后，在任意 App 里分享一个链接，选「存到 Recall」，会弹出「已收到，正在处理」或「这条之前已经收藏过了」。

## 可选：走 Tailscale 免设备令牌

老的 Tailscale 方式保留可用：`.env` 里设 `RECALL_TAILSCALE_LOGIN`（你的 Tailscale 登录名），iPhone 开着 Tailscale 分享时就不需要设备令牌（`tailscale serve` 会替你证明身份）。快捷指令仍带令牌也无妨，两种凭据都有效。

## 常见问题

- **提示连接失败**：域名没打通或手机网络不通。先在 Mac 上跑 `python scripts/recall_doctor.py` 看「对外访问」一行；走 Tailscale 的话检查 iPhone 的 Tailscale 是否连上（iPhone 同时只能开一个 VPN，开着 Shadowrocket 等代理时 Tailscale 会断开）。
- **提示「需要设备令牌」**：快捷指令里没有令牌。重新运行 `python scripts/recall_shortcut.py` 生成并重新安装，或按上面「手动创建」加上 Authorization 头。
- **提示「设备令牌无效或已撤销」**：令牌被撤销了，或者复制时少了字符。到设置里重新生成。
- **提示「没有在分享内容里找到链接」**：这个 App 分享出来的只有文字。复制链接后在 Recall 首页粘贴。
- **B 站、抖音的内容处理失败，提示需要登录**：在 Mac 上运行 `python scripts/recall_login.py`，在弹出的采集浏览器里登录，然后在 Recall 里点「重试」。
- 令牌只能用来**提交链接**，不能读取你的任何收藏。丢失手机时在设置里撤销即可。
