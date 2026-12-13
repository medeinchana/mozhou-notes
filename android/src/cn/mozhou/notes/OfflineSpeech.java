package cn.mozhou.notes;

import android.content.Context;
import android.content.res.AssetManager;
import android.media.AudioFormat;
import android.media.MediaCodec;
import android.media.MediaExtractor;
import android.media.MediaFormat;
import android.net.Uri;

import org.json.JSONObject;
import org.vosk.Model;
import org.vosk.Recognizer;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;

final class OfflineSpeech {
    interface Progress { void update(int percent); }

    private static final String MODEL = "vosk-model-small-cn-0.22";
    private static final int RATE = 16000;

    // Vosk needs real files. Mark a complete copy only after all streams have closed.
    private static synchronized String modelPath(Context context) throws IOException {
        File root = context.getNoBackupFilesDir();
        File dir = new File(root, MODEL);
        File complete = new File(dir, ".complete");
        if (!complete.isFile()) {
            copyModel(context.getAssets(), root, MODEL, new byte[65536]);
            if (!complete.createNewFile()) throw new IOException("无法初始化中文语音模型");
        }
        return dir.getAbsolutePath();
    }

    private static void copyModel(AssetManager assets, File root, String path, byte[] buffer) throws IOException {
        String[] children = assets.list(path);
        File file = new File(root, path);
        if (children != null && children.length > 0) {
            if (!file.isDirectory() && !file.mkdirs()) throw new IOException("无法创建语音模型目录");
            for (String child : children) copyModel(assets, root, path + "/" + child, buffer);
        } else {
            try (InputStream in = assets.open(path, AssetManager.ACCESS_STREAMING);
                 FileOutputStream out = new FileOutputStream(file)) {
                int n;
                while ((n = in.read(buffer)) != -1) out.write(buffer, 0, n);
            }
        }
    }

    static String transcribe(Context context, Uri uri, Progress progress) throws Exception {
        progress.update(0);
        MediaExtractor media = new MediaExtractor();
        try {
            media.setDataSource(context, uri, null);
            for (int i = 0; i < media.getTrackCount(); i++) {
                MediaFormat track = media.getTrackFormat(i);
                String mime = track.getString(MediaFormat.KEY_MIME);
                if (mime == null || !mime.startsWith("audio/")) continue;
                media.selectTrack(i);
                try (Model model = new Model(modelPath(context));
                     Recognizer recognizer = new Recognizer(model, RATE)) {
                    MediaCodec decoder = MediaCodec.createDecoderByType(mime);
                    try {
                        decoder.configure(track, null, null, 0);
                        decoder.start();
                        SpeechStream speech = new SpeechStream(recognizer);
                        decode(media, track, decoder, speech, progress);
                        String text = speech.finish();
                        if (text.isEmpty()) throw new IOException("未识别到中文语音，请检查音量和内容");
                        progress.update(100);
                        return text;
                    } finally {
                        decoder.release();
                    }
                }
            }
            throw new IOException("文件中没有可识别的音轨");
        } finally {
            media.release();
        }
    }

    private static void decode(MediaExtractor media, MediaFormat format, MediaCodec decoder,
                               SpeechStream speech, Progress progress) throws Exception {
        MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
        long duration = format.containsKey(MediaFormat.KEY_DURATION) ? format.getLong(MediaFormat.KEY_DURATION) : 0;
        int lastPercent = 0;
        boolean inputDone = false;
        while (true) {
            if (Thread.interrupted()) throw new InterruptedException("转写已停止");
            if (!inputDone) {
                int index = decoder.dequeueInputBuffer(5000);
                if (index >= 0) {
                    int bytes = media.readSampleData(decoder.getInputBuffer(index), 0);
                    if (bytes < 0) {
                        decoder.queueInputBuffer(index, 0, 0, 0, MediaCodec.BUFFER_FLAG_END_OF_STREAM);
                        inputDone = true;
                    } else {
                        decoder.queueInputBuffer(index, 0, bytes, media.getSampleTime(), 0);
                        media.advance();
                    }
                }
            }
            int index = decoder.dequeueOutputBuffer(info, 10000);
            if (index == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                format = decoder.getOutputFormat();
            } else if (index >= 0) {
                if (info.size > 0) {
                    ByteBuffer data = decoder.getOutputBuffer(index).order(ByteOrder.LITTLE_ENDIAN);
                    int encoding = format.containsKey(MediaFormat.KEY_PCM_ENCODING)
                            ? format.getInteger(MediaFormat.KEY_PCM_ENCODING) : AudioFormat.ENCODING_PCM_16BIT;
                    speech.accept(data, format.getInteger(MediaFormat.KEY_SAMPLE_RATE),
                            format.getInteger(MediaFormat.KEY_CHANNEL_COUNT), encoding);
                    int percent = duration > 0 ? (int) Math.min(99, info.presentationTimeUs * 100 / duration) : 0;
                    if (percent > lastPercent) progress.update(lastPercent = percent);
                }
                decoder.releaseOutputBuffer(index, false);
                if ((info.flags & MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0) break;
            }
        }
    }

    // Integrate the mono signal over each 16 kHz interval, carrying fractional
    // samples across decoder buffers (including 44.1 kHz input).
    static final class SpeechStream {
        private final Recognizer recognizer;
        private final short[] pcm = new short[RATE / 5];
        private final StringBuilder text = new StringBuilder();
        private int used, phase, sincePause;
        private long sum;

        SpeechStream(Recognizer recognizer) { this.recognizer = recognizer; }

        void accept(ByteBuffer data, int rate, int channels, int encoding) throws Exception {
            if (channels <= 0 || rate <= 0) throw new IOException("无效的音频采样格式");
            while (data.hasRemaining()) {
                int mono = 0;
                for (int c = 0; c < channels; c++) {
                    switch (encoding) {
                        case AudioFormat.ENCODING_PCM_16BIT: mono += data.getShort(); break;
                        case AudioFormat.ENCODING_PCM_FLOAT: mono += (int) (32767 * Math.max(-1, Math.min(1, data.getFloat()))); break;
                        case AudioFormat.ENCODING_PCM_8BIT: mono += ((data.get() & 255) - 128) << 8; break;
                        case AudioFormat.ENCODING_PCM_24BIT_PACKED: data.get(); mono += data.getShort(); break;
                        case AudioFormat.ENCODING_PCM_32BIT: mono += data.getInt() >> 16; break;
                        default: throw new IOException("当前设备不支持该音频采样格式");
                    }
                }
                mono /= channels;
                int left = RATE;
                while (left > 0) {
                    int weight = Math.min(left, rate - phase);
                    sum += (long) mono * weight;
                    phase += weight;
                    left -= weight;
                    if (phase == rate) {
                        pcm[used++] = (short) (sum / rate);
                        sum = 0;
                        phase = 0;
                        if (used == pcm.length) flush();
                    }
                }
            }
        }

        private void flush() throws Exception {
            sincePause += used;
            if (recognizer.acceptWaveForm(pcm, used) || sincePause >= RATE * 30) {
                append(recognizer.getResult());
                sincePause = 0;
            }
            used = 0;
        }

        private void append(String result) throws Exception {
            String words = new JSONObject(result).optString("text").replace(" ", "").trim();
            if (!words.isEmpty()) {
                if (text.length() > 0) text.append('\n');
                text.append(words);
            }
        }

        String finish() throws Exception {
            if (used > 0) flush();
            append(recognizer.getFinalResult());
            return text.toString();
        }
    }
}
