# 墨舟笔记 · Mozhou Notes

把一段课整理成可以回看、搜索和复习的笔记。粘贴视频链接，或导入本地音视频，选择笔记风格和专题，生成后直接在笔记库阅读。

![墨舟工作台与课程图文识别](docs/workspace.png)

*截图使用模拟课程。工作台是本地应用，仓库中不含个人笔记或预设账号。*

## 老师没念出来的，也能回看

| 课堂 | 笔记重点 |
| --- | --- |
| Python 与计算机 | 对照修改前后的代码、缩进、条件和终端输出，区分 `<` 与 `<=` |
| 高等数学 | 按板书顺序整理推导、条件、上下标和积分限 |
| 通信工程 | 对照频谱图的横纵轴、单位和采样参数，解释波形变化 |
| PCB 设计 | 记录选中对象、网络、板层、属性值和单位，区分正在输入与已经应用 |

**课程笔记**适合跟着老师推导和做实验。还可选择深度精读、考前冲刺、费曼讲解、实操教程等风格，或自定义模板。笔记支持时间定位、公式、代码、思维导图、笔记问答和 Obsidian 导出。

## 选哪种识别方式

在「设置与下载」中打开「图文笔记」。处理范围可以留空，系统会在整段视频里自动挑重点。

- **智能识别**为默认图文方式。FFmpeg 在本机查找画面变化，筛掉重复或模糊画面。先让视觉模型阅读带时间的画面概览，再把局部改动、密集文字或有疑问的内容送回高清原帧核对。每次最多选 40 帧，其中最多 8 帧做高清复核。使用远程模型时会发送图片，复核可能产生额外费用。
- **自动选段**适合连续演示。LongCat 结合带时间戳的转写和画面变化选择起止时间，最多 4 段，合计不超过 3 分钟。每段最多 90 秒，优先保留关键步骤。分析后再按操作时间从本机原视频取回截图。启用前需明确同意将转写发给 LongCat，并将选出的含音轨片段上传至 Uguu 公网临时空间。链接可公开访问，应用无法提前删除。敏感课程请勿使用此方式。
- **关闭图文笔记**时按字幕或语音转写整理。文字模型与转写服务按所选配置处理内容。公开视频可先直接尝试，平台要求登录时才考虑配置自己账号的 Cookie。请仅处理有权使用的资料。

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

## 致谢

基于 [laobi-shike](https://github.com/wyj5114/laobi-shike) 和 [BiliNote](https://github.com/JefferyHcool/BiliNote) 继续开发。保留原项目的 [MIT 许可证](LICENSE) 和 [版权声明](NOTICE.md)。
