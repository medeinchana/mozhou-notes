# 墨舟远程连接

电脑负责处理链接、转写和生成笔记。外出时让它保持联网、唤醒并运行墨舟。安卓手机与平板使用同一款[墨舟 Android 1.3.3](../android/README.md)。

| 方式 | 适用情况 | 启用方法 |
| --- | --- | --- |
| 墨舟中继 | 手机用流量或外地 Wi-Fi，希望只装墨舟 | 电脑连上自己的 Cloudflare Worker 后，点「用中继配对」 |
| Tailscale 直连 | 已有 Tailscale 网络，想让设备在组网内直连 | 两端加入同一网络，电脑开启 Tailscale 直连后，点「用 Tailscale 配对」 |
| 局域网直连 | 需发送本地音视频文件、删除电脑任务或让电脑导出 Obsidian | 接入相同的可信 Wi-Fi 或热点，单独开启局域网连接并使用该栏的配对码 |

在电脑「设置 → 多端互联」选择线路。在安卓墨舟「设置 → 电脑工作台互联」点「扫码连接」，核对地址后确认。相机画面在手机本地识别，也能粘贴配对码。每个远程码仅限一台设备、5 分钟有效。手机和平板请分别生成。重新生成、关掉二维码或切换线路开关都会作废旧码。

每个码最多带两个地址。配好第二个中继入口后，选「用中继配对」会优先走 Pages，失败后再试原 Worker。只配置了一个中继时，另一条已就绪的 Tailscale 线路可作为备用。选「用 Tailscale 配对」会优先直连，在线的中继可作备用。单用 Tailscale 无须部署中继。

配对、读取笔记和带请求编号的链接投递遇到连接失败时，手机会尝试备用地址。换了入口或端口后需要重新扫码，已保存的地址不会自动更新。

已配对设备可以读取笔记、保存配图、投递链接、提问和同步修改。在电脑设备列表中点击「移除 → 确认撤销访问」，即可单独取消设备的远程权限。若该设备还持有旧的局域网配对码，请同时重置局域网令牌。撤销权限会保留设备的离线副本。

## 首次部署自己的中继

已经显示「电脑端已在线」的电脑跳过本节。以下命令适用于 Windows 源码工作区、PowerShell 7、Node.js 24 和已配置的后端 Python 环境。先在 Cloudflare 的 Workers & Pages 里启用 workers.dev 子域名。部署使用一个名为 `mozhou-relay` 的 Worker 和一个 SQLite Durable Object，请先确认账号计划及[免费额度](https://developers.cloudflare.com/durable-objects/platform/pricing/)。

1. 在没有生成任务时退出工作台，在项目根目录运行下列命令。若桌面资料库使用了自选目录，把 `SHIZHI_DATA_ROOT` 指向该资料库根目录。
2. 按 Wrangler 的提示在浏览器中登录，检查账号和权限后再执行部署。多个账号时用 `CLOUDFLARE_ACCOUNT_ID` 明确选择目标。

```powershell
$env:SHIZHI_DATA_ROOT = (Resolve-Path -LiteralPath 'backend').Path
$env:npm_config_prefix = (Resolve-Path -LiteralPath 'relay').Path
Push-Location relay
npm.cmd ci
npm.cmd test
npm.cmd install --no-save --ignore-scripts @napi-rs/keyring@1.3.0
node node_modules/wrangler/wrangler-dist/cli.js login --device --browser=false --use-keyring --scopes account:read user:read workers_scripts:write
Pop-Location
.\backend\.venv\Scripts\python.exe -B -X utf8 relay/setup.py
```

3. 重启电脑工作台，打开「设置 → 多端互联」。中继显示「电脑端已在线」即可配对。根地址不会展示网页，直接访问出现 404 属于预期行为。

## 给手机增加第二个中继入口

如果电脑已在线，但手机在外网连不上原中继，可以给同一个 Worker 增加一个 Pages 地址。两个入口共用电脑连接和设备授权。电脑离线或原 Worker 停止服务时，两边都无法连接。Pages Functions 会使用账号现有的 [Workers 请求额度](https://developers.cloudflare.com/pages/functions/pricing/)。

1. 在同一 Cloudflare 账号新建 Pages 项目，用[直接上传](https://developers.cloudflare.com/pages/get-started/direct-upload/)部署本目录下的 `pages`。压缩包根目录应只有 `_worker.js` 和 `404.html`，请勿上传工作台配置、笔记或密钥。
2. 在 Pages 项目的生产环境添加[服务绑定](https://developers.cloudflare.com/pages/functions/bindings/#service-bindings)，变量名填 `RELAY`，目标选择已有的 `mozhou-relay` Worker。保存后重新部署同一份文件。无需把 Worker 的密钥复制到 Pages。
3. 等电脑上的任务结束，退出工作台。在资料库的 `config/remote_link.json` 原有对象中加入字段 `"mobile_url": "https://your-relay.pages.dev"`，将示例替换为自己的 Pages 生产根地址。保留 `url` 和其他字段原值。源码默认资料库在 `backend`。
4. 重新启动工作台。在「多端互联」看到两个中继入口的说明后，点「用中继配对」，用手机流量扫码确认并打开笔记目录。浏览器直接打开 Pages 根地址或 `/host` 显示 404 是正常的，只有 `POST /api/companion/link` 会转给原中继。

恢复单入口时，在工作台退出后移除 `mobile_url` 字段，重启并重新配对。手机端的错误提示见[扫码后无法连接](../android/README.md#扫码后无法连接)。

## 数据和故障排查

- 中继使用电脑主动建立的 WebSocket 连接，无需把工作台管理页面或端口开放到公网。手机只发送带设备凭证的加密请求。中继可见设备路由标识、网络地址、流量和时间等元数据，转发的笔记、图片与提问使用设备独立的 AES-GCM 密钥加密。中继代码不将笔记写入存储。电脑调用的模型或转写服务仍受工作台原有设置控制。
- 电脑的 `config/remote_link.json` 包含中继凭据和设备密钥。请私密保存，切勿分享、提交或打进安装包。安卓设备密钥存入 Android Keystore。无需把 Cloudflare 账号或令牌填到手机。
- 每个中继对应一台工作电脑。最多配对 16 台设备。加密请求上限 2 MiB，响应上限 8 MiB，单张配图上限 7 MiB。网络断开时可阅读本机已保存内容，重连后打开应用即可补收。
- Tailscale 显示「待登录」时请先登录并刷新。电脑检测到地址后，还需确保设备在同一组网中，且组网策略和系统防火墙允许访问墨舟端口。中继反复重连时检查电脑网络、Worker 状态和账号额度。配对码失效时核对手机和电脑的系统时间，再生成一次新码。
