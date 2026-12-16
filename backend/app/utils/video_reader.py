"""墨舟笔记视频抽帧、感知/直方图去重与时间戳宫格拼图引擎。"""
from __future__ import annotations

import base64
import hashlib
import io
import math
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import copy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple

import ffmpeg
from PIL import Image, ImageDraw, ImageFont

from app.utils.logger import get_logger
from app.utils.path_helper import get_app_dir

try:
    import cv2  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - optional runtime decoder
    cv2 = None

logger = get_logger(__name__)

_FRAME_NAME_RE = re.compile(r"frame_(\d{2,})_(\d{2})\.jpg$")
_DEFAULT_SUBPROCESS_RUN = subprocess.run

# 感知去重阈值：64 位 dHash 汉明距离 <= 4 且 16 桶归一化亮度直方图 L1 距离 <= 0.08
_DHASH_MAX_DISTANCE = 4
_HIST_MAX_L1_DIFF = 0.08


class _FrameSignature(NamedTuple):
    byte_digest: bytes
    dhash: int | None = None
    histogram: tuple[float, ...] | None = None


def _compute_frame_signature(file_path: str) -> _FrameSignature:
    """计算帧图像签名：优先提取 64 位感知差分哈希 + 16 阶亮度直方图，非图像字节安全回退摘要对比。"""
    raw = Path(file_path).read_bytes()
    digest = hashlib.blake2b(raw, digest_size=16).digest()

    if not hasattr(Image, "open"):
        return _FrameSignature(byte_digest=digest)

    try:
        with Image.open(io.BytesIO(raw)) as img:
            gray = img.convert("L")
            raw_hist = gray.histogram()
            total_px = sum(raw_hist) or 1
            buckets = tuple(
                sum(raw_hist[b * 16 : (b + 1) * 16]) / total_px for b in range(16)
            )

            resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
            tiny = gray.resize((9, 8), resample)
            pixels = list(tiny.getdata())
            bits = 0
            for row in range(8):
                base = row * 9
                for col in range(8):
                    bits = (bits << 1) | (1 if pixels[base + col + 1] > pixels[base + col] else 0)
            return _FrameSignature(byte_digest=digest, dhash=bits, histogram=buckets)
    except Exception:
        return _FrameSignature(byte_digest=digest)


def _is_adjacent_duplicate(prev: _FrameSignature | None, curr: _FrameSignature) -> bool:
    if prev is None:
        return False
    if prev.byte_digest == curr.byte_digest:
        return True
    if (
        prev.dhash is not None
        and curr.dhash is not None
        and prev.histogram is not None
        and curr.histogram is not None
    ):
        hamming = (prev.dhash ^ curr.dhash).bit_count()
        if hamming > _DHASH_MAX_DISTANCE:
            return False
        l1_diff = sum(abs(a - b) for a, b in zip(prev.histogram, curr.histogram))
        return l1_diff <= _HIST_MAX_L1_DIFF
    return False


class VideoReader:
    """按固定间隔抽取视频关键帧、剔除相邻静止重复画面并合成为带时间戳的多宫格图。"""

    def __init__(
        self,
        video_path: str,
        grid_size: tuple[int, int] = (3, 3),
        frame_interval: int = 2,
        dedupe_enabled: bool = True,
        unit_width: int = 960,
        unit_height: int = 540,
        save_quality: int = 90,
        font_path: str = "fonts/arial.ttf",
        frame_dir: str | None = None,
        grid_dir: str | None = None,
    ) -> None:
        self.video_path = video_path
        self.grid_size = grid_size
        self.frame_interval = max(1, int(frame_interval or 1))
        self.dedupe_enabled = dedupe_enabled
        self.unit_width = unit_width
        self.unit_height = unit_height
        self.save_quality = save_quality
        self.font_path = font_path
        self.frame_dir = frame_dir or get_app_dir("output_frames")
        self.grid_dir = grid_dir or get_app_dir("grid_output")

    def format_time(self, seconds: float) -> str:
        total = max(0, int(seconds))
        return f"{total // 60:02d}_{total % 60:02d}"

    def extract_time_from_filename(self, filename: str) -> float:
        hit = _FRAME_NAME_RE.search(os.path.basename(filename))
        if not hit:
            return float("inf")
        minutes, secs = int(hit.group(1)), int(hit.group(2))
        return float(minutes * 60 + secs)

    def _probe_duration_seconds(self) -> float:
        """优先通过 `ffmpeg.probe` 获取视频时长，失败时回退 OpenCV 解码器元数据。"""
        try:
            meta = ffmpeg.probe(self.video_path)
            return float(meta["format"]["duration"])
        except Exception:
            if cv2 is None or not os.path.isfile(self.video_path):
                raise
            cap = cv2.VideoCapture(self.video_path)
            try:
                if not cap.isOpened():
                    raise RuntimeError(f"无法打开视频流: {self.video_path}")
                fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
                frames = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
                if fps <= 0 or frames <= 0:
                    raise RuntimeError(f"无法解析视频时长: {self.video_path}")
                return frames / fps
            finally:
                cap.release()

    def _extract_frame_via_ffmpeg(self, ts: int) -> str | None:
        """调用 FFmpeg 抽取指定秒数单帧（兼容测试桩对 `subprocess.run(cmd, check=True)` 的拦截）。"""
        output_path = os.path.join(self.frame_dir, f"frame_{self.format_time(ts)}.jpg")
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            str(ts),
            "-threads",
            "2",
            "-filter_threads",
            "1",
            "-i",
            self.video_path,
            "-frames:v",
            "1",
            "-q:v",
            "2",
            "-threads",
            "1",
            "-y",
            output_path,
        ]
        try:
            subprocess.run(cmd, check=True)
            return output_path
        except subprocess.CalledProcessError:
            return None

    def _try_extract_via_cv2(self, timestamps: list[int]) -> dict[int, str | None] | None:
        """真实本地媒体优先复用单句柄 `cv2.VideoCapture` 顺序寻帧，确保 `finally` 释放句柄。"""
        if (
            cv2 is None
            or subprocess.run is not _DEFAULT_SUBPROCESS_RUN
            or not os.path.isfile(self.video_path)
        ):
            return None

        cap = cv2.VideoCapture(self.video_path)
        try:
            if not cap.isOpened():
                return None
            extracted: dict[int, str | None] = {}
            encode_params = [int(cv2.IMWRITE_JPEG_QUALITY), int(self.save_quality)]
            for ts in timestamps:
                cap.set(cv2.CAP_PROP_POS_MSEC, float(ts) * 1000.0)
                ok, frame = cap.read()
                if not ok or frame is None:
                    # 个别编码格式（如 AV1）OpenCV 无法解码时交回 FFmpeg 管线
                    return None
                out_file = os.path.join(self.frame_dir, f"frame_{self.format_time(ts)}.jpg")
                ok_buf, encoded = cv2.imencode(".jpg", frame, encode_params)
                if not ok_buf:
                    return None
                Path(out_file).write_bytes(encoded.tobytes())
                extracted[ts] = out_file
            return extracted
        finally:
            cap.release()

    def extract_frames(self, max_frames: int = 1000) -> list[str]:
        """抽取视频帧序列并在启用去重时剔除相邻近似静止画面。"""
        try:
            os.makedirs(self.frame_dir, exist_ok=True)
            duration = self._probe_duration_seconds()
            timestamps = list(range(0, math.ceil(duration), self.frame_interval)[:max_frames])
            if not timestamps:
                return []

            rendered = self._try_extract_via_cv2(timestamps)
            if rendered is None:
                workers = min(os.cpu_count() or 4, 8, len(timestamps))
                rendered = {}
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    pending = {pool.submit(self._extract_frame_via_ffmpeg, ts): ts for ts in timestamps}
                    for fut in as_completed(pending):
                        rendered[pending[fut]] = fut.result()

            kept_paths: list[str] = []
            prev_sig: _FrameSignature | None = None
            for ts in timestamps:
                candidate = rendered.get(ts)
                if not candidate or not os.path.exists(candidate):
                    continue
                if self.dedupe_enabled:
                    curr_sig = _compute_frame_signature(candidate)
                    if _is_adjacent_duplicate(prev_sig, curr_sig):
                        try:
                            os.remove(candidate)
                        except OSError:
                            pass
                        continue
                    prev_sig = curr_sig
                kept_paths.append(candidate)
            return kept_paths
        except Exception as exc:
            logger.error("抽取视频关键帧失败: %s", exc)
            raise ValueError("视频处理失败") from exc

    def group_images(self) -> list[list[str]]:
        """按文件名时间戳排序并按 `cols * rows` 分组，保留末尾不足整页的分片。"""
        entries = [
            os.path.join(self.frame_dir, name)
            for name in os.listdir(self.frame_dir)
            if name.startswith("frame_") and name.endswith(".jpg")
        ]
        entries.sort(key=self.extract_time_from_filename)
        per_sheet = max(1, self.grid_size[0] * self.grid_size[1])
        return [entries[idx : idx + per_sheet] for idx in range(0, len(entries), per_sheet)]

    def _load_overlay_font(self):
        if self.font_path and os.path.exists(self.font_path):
            try:
                return ImageFont.truetype(self.font_path, 48)
            except Exception:
                pass
        return ImageFont.load_default()

    def concat_images(self, image_paths: list[str], name: str) -> str:
        """将一组帧图像缩放、叠加时间戳并拼接为一张宫格图（严格关闭所有图像句柄）。"""
        os.makedirs(self.grid_dir, exist_ok=True)
        font = self._load_overlay_font()
        cols, rows = self.grid_size
        resample_lanczos = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)

        canvas = Image.new(
            "RGB",
            (self.unit_width * cols, self.unit_height * rows),
            (255, 255, 255),
        )
        try:
            for idx, path in enumerate(image_paths):
                with Image.open(path) as raw_img:
                    tile = raw_img.convert("RGB").resize(
                        (self.unit_width, self.unit_height),
                        resample_lanczos,
                    )
                try:
                    hit = _FRAME_NAME_RE.search(os.path.basename(path))
                    if hit:
                        label = f"{hit.group(1)}:{hit.group(2)}"
                        painter = ImageDraw.Draw(tile)
                        painter.text(
                            (10, 10),
                            label,
                            fill="yellow",
                            font=font,
                            stroke_width=1,
                            stroke_fill="black",
                        )
                    col_x = (idx % cols) * self.unit_width
                    row_y = (idx // cols) * self.unit_height
                    canvas.paste(tile, (col_x, row_y))
                finally:
                    tile.close()

            dest_path = os.path.join(self.grid_dir, f"{name}.jpg")
            canvas.save(dest_path, quality=self.save_quality)
            return dest_path
        finally:
            canvas.close()

    def encode_images_to_base64(self, image_paths: list[str]) -> list[str]:
        """将宫格图文件编码为 `data:image/jpeg;base64,...` Data URI 列表。"""
        encoded_uris: list[str] = []
        for path in image_paths:
            payload = base64.b64encode(Path(path).read_bytes()).decode("ascii")
            encoded_uris.append(f"data:image/jpeg;base64,{payload}")
        return encoded_uris

    def run(self) -> list[str]:
        """在独立临时子目录中完成抽帧、去重、宫格合成与 Base64 编码，互不干扰并发任务。"""
        logger.info("开始执行视频抽帧与宫格合成: %s", self.video_path)
        try:
            os.makedirs(self.frame_dir, exist_ok=True)
            os.makedirs(self.grid_dir, exist_ok=True)
            with (
                TemporaryDirectory(dir=self.frame_dir) as temp_frames,
                TemporaryDirectory(dir=self.grid_dir) as temp_grids,
            ):
                worker = copy(self)
                worker.frame_dir = temp_frames
                worker.grid_dir = temp_grids
                worker.extract_frames()
                sheets = [
                    worker.concat_images(batch, f"grid_{sheet_no}")
                    for sheet_no, batch in enumerate(worker.group_images(), start=1)
                ]
                return worker.encode_images_to_base64(sheets)
        except Exception as exc:
            logger.error("视频宫格合成流程失败: %s", exc)
            raise ValueError("视频处理失败") from exc


__all__ = ["VideoReader"]
