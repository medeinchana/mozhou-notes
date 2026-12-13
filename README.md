# 墨舟笔记 · Mozhou Notes

墨舟帮你把视频、录音、文章和图片整理成笔记。粘贴链接或导入本地文件，选好风格，就能在笔记库里随时回顾重点。

![墨舟工作台与课程图文识别](docs/workspace.png)

*截图使用模拟课程。工作台是本地应用，仓库中不含个人笔记或预设账号。*

## 墨舟能帮你记下什么？

- **上网课**　把课堂重点和例题整理在一起，复习时可以一步步回顾老师的解题思路。
- **看教程**　把演示过程拆成步骤。比如跟着视频学剪辑，忘了怎么加字幕，翻到那一步就能接着做。
- **听播客**　按话题整理嘉宾的观点和例子，想重听时可以根据时间标记找到原话。
- **整理会议录音**　列出会上做了哪些决定、还有哪些问题要讨论，以及接下来谁负责什么。
- **读长文和图文帖**　把段落里的观点和配图放在一起，也可以一次导入多张截图，整理成一篇笔记。

有些细节只出现在画面里。开启**图文笔记**，墨舟还会挑出关键截图，把板书、图表和操作步骤配在对应的讲解旁边。

整理好后，你可以用思维导图快速回顾，针对笔记内容提问，一键导入本地 Obsidian 知识库（自动同步 YAML 属性与高清配图附件），或导出 PDF 方便打印。

## 如何删除任务和文件夹

在「任务」页点每行右侧的「删除」，或点「批量删除」后勾选多条任务。「全选本页」只选当前页，勾选文件夹可跨页选择。批量删除默认保留文件夹，整组选中后可以勾选同时删除文件夹。也可以直接点文件夹右侧的「删除文件夹」。

**确认后无法撤销。** 对应笔记、转写和任务缓存会一起删除，原始音视频会保留。排队中和进行中的任务不能删除。删除整个文件夹前，请核对确认框里的任务总数和标题。

## 如何整理文章和图片

在首页粘贴微信公众号文章、X 长文、小红书或抖音图文帖的链接。也可以点「本地导入」，一次选中多张 JPG、PNG 或 WebP 图片。任务页会按内容类型显示进度，重试时会复用可用的正文或图片缓存。

解析 X 链接时，工作台会优先将帖子编号发给第三方服务 FxTwitter 查询公开内容。使用远程模型时，正文或所选图片会发送给相应的模型服务商。请仅处理有权分享的内容。

## 视频选哪种识别方式

在「设置与下载」中打开「图文笔记」。处理范围可以留空，系统会在整段视频里自动挑重点。

- **智能识别**为默认图文方式。FFmpeg 在本机查找画面变化，筛掉重复或模糊画面。先让视觉模型阅读带时间的画面概览，再把局部改动、密集文字或有疑问的内容送回高清原帧核对。每次最多选 40 帧，其中最多 8 帧做高清复核。使用远程模型时会发送图片，复核可能产生额外费用。
- **自动选段**适合连续演示。LongCat 结合带时间戳的转写和画面变化选择起止时间，最多 4 段，合计不超过 3 分钟。每段最多 90 秒，优先保留关键步骤。分析后再按操作时间从本机原视频取回截图。启用前需明确同意将转写发给 LongCat，并将选出的含音轨片段上传至 Uguu 公网临时空间。链接可公开访问，应用无法提前删除。敏感课程请勿使用此方式。
- **关闭图文笔记**时按字幕或语音转写整理。系统优先复用已有转写与平台原生字幕；缺少字幕时按所选转写引擎处理完整音轨（支持必剪、阿里云百炼、Groq 在线识别及本地 FunASR 离线识别，可按需开启备用服务与断点续传）。公开视频可先直接尝试，平台要求登录时才考虑配置自己账号的 Cookie。请仅处理有权使用的资料。

已生成的文字笔记也可以在「图文笔记」页选择识别方式。已有同一方式的可用结果时，重写可直接复用。

采样有可能错过短暂变化，尤其在长视频里。源视频本身模糊时，仍需回到对应时间检查小数点、正负号和运算符。

<details>
<summary>查看自动选段和授权界面</summary>

![深色模式下的自动选段](docs/clips.png)

</details>

## 在 Windows 运行

开发环境使用 Python 3.12、Node.js 24、npm、FFmpeg 和 ffprobe。先确保两个媒体命令可以在终端运行，或将它们放入 `tools/ffmpeg/bin/`。

在 PowerShell 中运行

```powershell
git clone https://github.com/medeinchana/mozhou-notes.git
Set-Location mozhou-notes
py -3.12 -m venv backend\.venv
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-funasr.txt
npm.cmd --prefix BillNote_frontend_vue ci
.\start_local.bat
```

首次安装包含 PyTorch 等较大的依赖。使用 NVIDIA 显卡时可先安装与驱动匹配的 torch 和 torchaudio，版本见 [requirements-funasr.txt](backend/requirements-funasr.txt)。本地 FunASR 的语音模型需在首次使用时下载。

1. 打开工作台后，在设置中配置用于撰写笔记的模型。可使用已有的模型 API 或已安装并登录的受支持 CLI。
2. 需要看画面时，在「画面识别」里选一个支持图片的模型。仅使用智能识别时无需配置 LongCat。
3. 粘贴课程链接，选择风格和专题，按需开启图文笔记，然后点击「生成笔记」。

启动脚本优先复用本机已运行的工作台。独立开发模式使用前端 `http://localhost:3017` 和后端 `http://127.0.0.1:8484`。请勿把开发服务直接暴露在公网。音视频、笔记数据库、模型权重和配置均不随源码分发。

## 通过对话助手使用

[shizhi Skill](skills/shizhi/SKILL.md) 将链接、风格选择、下载转写、查看画面、撰写和入库串起来。连接后可以直接发课程链接，由助手询问风格并完成笔记。工作台也可以独立使用。

```powershell
# 查看可用命令
.\backend\.venv\Scripts\python.exe backend\app\cli\__main__.py --help

# 可选，安装当前用户的 shizhi 命令和助手 Skill
.\backend\.venv\Scripts\python.exe backend\app\cli\__main__.py install-skills
```

安装后可用 `shizhi status` 检查状态，或以 `shizhi mcp --stdio` 启动 MCP。若终端找不到命令，请将用户目录下的 `.local\bin` 加入 PATH。Skill 与 CLI 是可选入口，无需另外安装宿主工作台插件。

## 源码与验证

| 路径 | 内容 |
| --- | --- |
| [BillNote_frontend_vue](BillNote_frontend_vue) | Vue 3 工作台、笔记阅读与移动端页面 |
| [backend/app](backend/app) | FastAPI、下载、转写、视觉识别、生成与索引 |
| [backend/skills](backend/skills) · [风格模板](backend/app/gpt/style_prompts.py) | 课程笔记规则和内置风格 |
| [desktop](desktop) · [android](android/README.md) | Windows 桌面外壳和 Android 构建说明 |

```powershell
npm.cmd --prefix BillNote_frontend_vue run build
npm.cmd --prefix BillNote_frontend_vue run build:android
.\backend\.venv\Scripts\python.exe -m pip install pytest
Set-Location backend
.\.venv\Scripts\python.exe -X utf8 -m pytest -q tests
```

可选的 YuNet 人脸检测权重放在 `backend/app/resources/models/face_detection_yunet_2023mar.onnx`。未配置时仍支持画面变化检测、去重和复核。

## 许可

本项目采用 [MIT 许可证](LICENSE)。
