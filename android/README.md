# 墨舟笔记 Android

APK 离线内置 Vue 手机界面、中文转写模型、Vosk 与 JNA。手机不需要 Windows 服务，应用内页面只从已打入包的资源加载。新装时手机笔记库为空。

## 本地构建

在 Windows 项目根目录使用 PowerShell 7。需要 Node.js 与 npm、JDK 17、Android SDK Platform 34、Build Tools 34.0.0。可用 JAVA_HOME 与 ANDROID_HOME 指定位置。

```powershell
Set-Location BillNote_frontend_vue
npm ci
node --experimental-strip-types --test mobile/notebook.test.mjs
npm run build:android
Set-Location ..
pwsh -NoProfile -File .\android\build.ps1
```

测试命令使用 Node 24。网页构建目录为 `output/android-build/web`，打包时使用 `android/src`、`android/res` 和此目录。首次打包会下载转写组件与 D8 并校验 SHA-256，之后可使用本地缓存。APK 位于 `output/Mozhou-Android.apk`。

## 更新

首次构建生成 `android/.signing/`，内含签名私钥和随机密码。整个目录需单独私密备份，不能提交或发送给其他人。发布更新时沿用该目录、包名和签名，并提高 AndroidManifest.xml 的 versionCode。丢失签名将无法覆盖更新原包。

## 验收

- 断开网络后启动应用，写一篇有专题的笔记，关闭再打开，确认能搜索、编辑和阅读。
- 在系统文件选择器中选择一段有普通话音轨的本机视频。首次运行需约 65 MiB 模型展开空间。保持应用在前台，检查转写、画面、重点摘录和校对功能。
- 从 Windows 版的专题导出 ZIP，再从手机的「导入笔记」选择该文件，检查专题和内容。新装前可用「设置」导出 Markdown，压缩包较大时可在笔记库按专题或关键词分批导出。
- 仅在需要联网精读时填入兼容 Chat Completions 的 HTTPS 接口根地址、模型名与密钥。按「发送文字并生成」会向所选服务发送转写或正文，精读版另存。密钥仅在当前应用会话内使用。

