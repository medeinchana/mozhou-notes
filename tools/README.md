# 本机媒体工具

系统路径中需要能运行 `ffmpeg` 和 `ffprobe`。也可以将两者放在本目录下的 `ffmpeg/bin/`，或将 `FFMPEG_BIN_PATH` 指向所在目录。可执行文件、Python 安装包和模型权重不随源码分发。

默认安装命令见[工作台说明](../README.md)。使用 NVIDIA GPU 时先按本机驱动选择匹配的 PyTorch 和 torchaudio，再安装 `backend/requirements-funasr.txt`。
