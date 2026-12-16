# 墨舟笔记 Android 1.4.6

[下载 Android 1.4.6 安装包](https://github.com/medeinchana/mozhou-notes/releases/download/android-v1.4.6/Mozhou-Android-1.4.6.apk) · [更新说明和 SHA-256 校验值](https://github.com/medeinchana/mozhou-notes/releases/tag/android-v1.4.6)

Android 8.0 及以上的手机和平板共用同一个安装包。电脑负责下载、转写、画面识别和生成，安卓设备负责投递、阅读与编辑。

**从旧版升级**　同一签名的旧版可直接覆盖安装。若系统提示签名不一致，请先从旧版导出本机笔记，卸载会删除应用内数据。要使用新版分享链接识别和备用中继入口，请同时更新并重启[电脑工作台](../README.md#快速开始)。

## 连接与阅读

首页和笔记库会标出多版本笔记。点开笔记，在标题下方直接点选已保存的风格；阅读专题课程时可通过标题上方的「选集」胶囊或正文底部的「上一篇 / 下一篇」卡片按课程集数连续阅读（自动跳过未完成任务并保持当前视图）。连接更新后的电脑工作台时，还可在手机「笔记库 → 电脑工作台」按专题文件夹或勾选范围批量转换笔记风格。勾选标记表示正在阅读的版本，「电脑当前」标明电脑上选中的版本。预览其他版本时，正文、思维导图和单篇导出一起切换，不会调用模型，也不会改动电脑当前版本。

<p align="center"><img src="../docs/android-versions.png" width="310" alt="在手机上预览墨舟课程笔记，电脑仍选中深度精读"></p>

Windows 1.4.1 安装包支持多版本阅读。只有一版的笔记需要本次更新的电脑端源码才能显示风格名。电脑端更新并重启后，可在「笔记版本」旁点「刷新」，只更新这一篇。本机有未同步修改时会暂时隐藏刷新入口，请先核对并同步这些修改。

离线保存会保留各版正文。断开电脑后，可从「笔记库 → 本机离线」打开并切换。本机副本的当前版本可以编辑，其他版本仅供阅读。

1. 在电脑上打开「设置 → 多端互联」。外出时可通过[自己的墨舟中继](../relay/README.md)连接，手机只需安装墨舟。使用 Tailscale 直连时，请先在电脑与手机安装 [Tailscale（官网下载）](https://tailscale.com/download)（无 Google Play 的安卓手机可直接从 [GitHub Releases](https://github.com/tailscale/tailscale-android/releases) 下载官方 APK）并登录同一账号加入同一网络。电脑需保持联网、唤醒和工作台运行。默认的源码启动脚本只监听本机，使用直连前请查看[源码版直连设置](../docs/guide.md#源码版直连)。
2. 点击「用中继配对」或「用 Tailscale 配对」。在安卓墨舟的「设置 → 电脑工作台互联」点「扫码连接」，核对地址后确认。扫码只在设备上处理画面，也可以粘贴配对码。远程码 5 分钟内有效，每台设备各用一个。重新生成、关掉配对码或切换连接开关后，旧码失效。配对后可以在电脑单独移除设备。
3. 如果电脑已配置[两个中继入口](../relay/README.md#给手机增加第二个中继入口)，点「用中继配对」会同时保存两个地址，首选入口连不上会自动尝试另一个。只有一个中继时，已就绪的 Tailscale 直连可作备用。点「用 Tailscale 配对」会优先直连，在线的中继可作备用。入口变更后请重新扫码。原始音视频文件上传、删除电脑任务和向电脑导出 Obsidian 请在可信网络里使用「局域网直连」。发送文件时保持应用在前台，电脑开始处理后即可离开。
4. 首次配对只读取已有笔记目录。之后完成的笔记默认接收正文和转写，断线或切后台期间错过的内容会在重新连接、打开应用或回到前台时补齐。前台有任务时约每 4 秒检查进度，空闲时约每 12 秒检查变化。可在「设置 → 笔记同步」暂停自动接收或立即同步。
5. 在「笔记库 → 电脑工作台」选择专题，点「离线保存当前列表」补存历史笔记。也可打开单篇，点「离线缓存」选择配图。断开电脑后在「本机离线」阅读。在「设置 → 手机直连 AI 问答」或阅读页「AI 问答 → 配置 API」填入 DeepSeek、LongCat、硅基流动、通义千问或 Gemini 的 API Key 后，手机可直接向大模型发起 SSE 流式问答（自动提取当前笔记正文与相关时间戳转写），无需等待电脑中转，离线阅读本机笔记也能随时提问；连接电脑时也可随时切换为「电脑端」知识索引问答。预览未保存的在线配图仍需连接电脑。

手机和平板可以直接粘贴完整分享文案。电脑会按工作台的规则识别第一条链接，包括 B 站短链、网页、图文、音视频直链和 M3U8 流。通过 Tailscale 或中继投递时，请使用电脑可访问的公网 HTTP 或 HTTPS 地址。发送本地文件请使用局域网直连。

打开「思维导图」后，表格每行会显示为一个要点。「知识精简」显示行名和首个有效值，普通列表每节最多预览四条。「完整细节」保留各列说明、长列表、续行公式和代码缩进。纯文本也可生成导图。已保存的笔记重新打开即可，无需再次导入。

导入支持 Markdown、TXT、SRT、VTT 文件和包含这些文件的 ZIP。若旧版导入 ZIP 时漏掉了字幕文件，单独导入缺少的字幕即可。

宽屏工作台和笔记库采用双栏，阅读时可在侧栏切换笔记。缩小分屏或旋转设备后按实际宽度重新排版。

### 扫码后无法连接

「电脑端已在线」表示电脑已连接中继。手机仍需能从自己的网络访问中继。从 1.3.1 起，墨舟会在配对窗口保留每条线路的失败原因。

- **域名解析失败、不可达或超时**　切换 Wi-Fi 和流量后点「重试连接」。只有 Tailscale 报错时，检查两端是否在同一组网里。
- **证书或安全连接异常**　检查手机系统时间和当前网络是否需要登录。请保留证书校验。
- **配对已失效**　检查两端时间。重启电脑服务、重新生成或用完配对码后，请在电脑上生成新码，在手机点「重新扫码」。
- **电脑上已有该设备，手机却未显示笔记**　先点「重新连接」。重新配对前，确认电脑设备列表里待移除的是本次未完成的设备。

## 数据与空间

- 自动接收只保存文字和转写。离线配图默认总上限 64 MB，单篇最多 8 MB，可调整总额或关闭新增。调低限额会保留已有图片。清理离线配图不会删除正文、转写或旧版影音笔记。
- 「设置 → 本机存储」展示安装包、文字、配图等占用。部分系统只返回估计值。旧版笔记再次保存后更新分类统计。若旧版展开过语音模型，可在这里单独释放。
- 自动上传默认关闭。开启后，新手记及关联笔记的标题、专题、正文修改会发回配对的电脑。旧版无版本记录的本机副本不会被自动覆盖。两端同时修改时保留本机内容，可核对后另存到电脑。
- 批量删除前会列出涉及的笔记。删除本机副本只影响当前设备。删除电脑任务会移除电脑上的对应笔记、转写及任务缓存，已经存到设备上的副本保留。处理中任务受保护。
- 卸载或换机前可导出 Markdown 或 ZIP。较大的笔记库请在笔记库按专题或搜索结果分批导出。

## 构建与测试

在 Windows 项目根目录使用 PowerShell 7、Node.js 24、JDK 17、Android SDK Platform 34 和 Build Tools 34.0.0。通过 `JAVA_HOME` 与 `ANDROID_HOME` 指定本机路径。

```powershell
Push-Location BillNote_frontend_vue
npm.cmd ci
node --experimental-strip-types --test mobile/*.test.mjs
npm.cmd run build:android
Pop-Location
.\android\build.ps1
```

构建将移动网页写入 `output/android-build/web`，使用 SDK 自带 D8 编译，输出 `output/Mozhou-Android.apk` 及同名的 `.sha256` 文件。首次构建会生成 `android/.signing/`。请私密备份该目录，不要提交或对外发送。更新沿用原签名与包名，并提高 `versionCode`。

使用 JDK 17 在本机回环地址测试传输与旧文件清理。测试仅操作新建的临时目录。

```powershell
$src = 'android/src/cn/mozhou/notes'
$test = 'output/android-build/transfer-tests'
javac -encoding UTF-8 -d $test "$src/MultipartUpload.java" "$src/SpeechFiles.java" "$src/LinkTransport.java" "$src/AiClient.java" android/tests/TransferTest.java android/tests/LinkTransportTest.java android/tests/AiClientTest.java
java -cp $test cn.mozhou.notes.TransferTest $test
java -cp $test cn.mozhou.notes.LinkTransportTest
java -cp $test cn.mozhou.notes.AiClientTest
```

