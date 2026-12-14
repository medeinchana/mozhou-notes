package cn.mozhou.notes;

import java.io.File;
import java.io.IOException;
import java.nio.file.Files;

/** 仅用于释放旧版在应用私有目录中展开的语音模型和媒体临时文件。 */
final class SpeechFiles {
    static final String MODEL = "vosk-model-small-cn-0.22";

    static long modelBytes(File root, boolean remove) throws IOException {
        File directory = new File(root, MODEL);
        if (!directory.exists()) return 0;
        if (Files.isSymbolicLink(directory.toPath())) throw new IOException("模型目录无效");
        return visit(directory, remove);
    }

    private static long visit(File file, boolean remove) throws IOException {
        if (Files.isSymbolicLink(file.toPath())) throw new IOException("模型目录内存在无效链接");
        long bytes = 0;
        if (file.isDirectory()) {
            File[] children = file.listFiles();
            if (children == null) throw new IOException("无法读取模型目录");
            for (File child : children) bytes += visit(child, remove);
        } else bytes = file.length();
        if (remove && !file.delete()) throw new IOException("模型正在使用，请稍后重试");
        return bytes;
    }

    static long temporaryBytes(File cache, boolean remove, long before) {
        long bytes = 0;
        File[] children = cache.listFiles();
        if (children != null) for (File file : children) {
            if (!file.isFile() || file.lastModified() > before || !file.getName().matches("media--?[0-9]+\\.tmp")) continue;
            if (!remove || !file.delete()) bytes += file.length();
        }
        return bytes;
    }
}
