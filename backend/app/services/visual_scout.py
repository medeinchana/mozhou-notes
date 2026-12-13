"""内置本地视觉侦察管线（QinLei 风格并行抽帧 + 去重去糊 + YuNet 人脸降权 + 2×2 高清时间戳拼图）。"""
from __future__ import annotations

import concurrent.futures
import glob
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from filelock import FileLock
from PIL import Image, ImageDraw, ImageFont, ImageOps

from app.services.material_cache import atomic_json, digest, file_signature
from app.utils.logger import get_logger

logger = get_logger(__name__)

YUNET_MODEL_PATH = Path(__file__).resolve().parents[1] / "resources" / "models" / "face_detection_yunet_2023mar.onnx"
CHANGE_RE = re.compile(r"pts_time:([\d.e+-]+)[^\n]*\n(?:lavfi\.bbox\.[xy][12]=\d+\n){4}lavfi\.bbox\.w=(\d+)\nlavfi\.bbox\.h=(\d+)")

# 2×2 拼图，课程模式保留抽帧的 1280×720 细节。
SHEET_COLS = 2
SHEET_ROWS = 2
CELL_W = 640
CELL_H = 360

# 过滤阈值
ANALYSIS_W = 640
ANALYSIS_H = 360
STATIC_DIFF_THRESHOLD = 3.2
BLANK_MEAN_MAX = 12.0
BLANK_STD_MAX = 10.0
SOLID_STD_MAX = 4.5
MIN_ABS_SHARPNESS = 18.0
MAX_BLUR_CUTOFF = 120.0
RELATIVE_SHARPNESS_RATIO = 0.25


def _windows_hkcu_path() -> str:
    if sys.platform != "win32":
        return ""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as registry:
            value, _ = winreg.QueryValueEx(registry, "Path")
            return os.path.expandvars(str(value or ""))
    except OSError:
        return ""


def find_media_tool(name: str) -> Optional[str]:
    """查找 ffmpeg / ffprobe：优先 FFMPEG_BIN_PATH -> 项目内置 tools/ffmpeg/bin -> PATH / WinGet。"""
    exe_names = (f"{name}.exe", name) if sys.platform == "win32" else (name,)

    # 1. 显式环境变量 FFMPEG_BIN_PATH
    env_bin = os.getenv("FFMPEG_BIN_PATH", "").strip()
    if env_bin:
        env_path = Path(env_bin)
        if env_path.is_file() and env_path.stem.lower() == name.lower():
            return str(env_path)
        for exe in exe_names:
            candidate = env_path / exe
            if candidate.is_file():
                return str(candidate)

    # 2. 仓库/后端内置 tools/ffmpeg/bin
    backend_root = Path(__file__).resolve().parents[2]
    for base in (backend_root, backend_root.parent):
        for exe in exe_names:
            candidate = base / "tools" / "ffmpeg" / "bin" / exe
            if candidate.is_file():
                return str(candidate)

    # 3. 当前 PATH + Windows HKCU Path
    search_path = os.environ.get("PATH", "")
    extra_path = _windows_hkcu_path()
    if extra_path:
        search_path = search_path + os.pathsep + extra_path
    found = shutil.which(name, path=search_path)
    if found:
        return found

    # 4. Windows WinGet 常见路径兜底
    if sys.platform == "win32":
        hits = glob.glob(
            os.path.expandvars(
                rf"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*\*\bin\{name}.exe"
            )
        )
        if hits:
            return hits[0]

    return None


def probe_duration(video_path: Path, ffprobe_bin: Optional[str] = None) -> float:
    """使用 ffprobe 获取本地视频时长（秒）。"""
    ffprobe = ffprobe_bin or find_media_tool("ffprobe")
    if not ffprobe:
        raise RuntimeError("未找到 ffprobe，无法探测视频时长。")
    try:
        completed = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "json",
                str(video_path),
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("ffprobe 探测视频时长超时。") from exc
    if completed.returncode != 0:
        raise RuntimeError(f"ffprobe 探测失败: {completed.stderr.strip()}")
    try:
        payload = json.loads(completed.stdout or "{}")
        duration = float((payload.get("format") or {}).get("duration"))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError("无法解析视频时长。") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise RuntimeError("视频时长无效（<= 0）。")
    return duration


def probe_video_info(video_path: Path, ffprobe_bin: Optional[str] = None) -> Dict[str, Any]:
    """探测视频基本参数（时长、文件大小、是否含音轨），用于精选片段校验。"""
    ffprobe = ffprobe_bin or find_media_tool("ffprobe")
    size_bytes = video_path.stat().st_size if video_path.is_file() else 0
    if not ffprobe:
        return {"size_bytes": size_bytes, "duration_seconds": 0.0, "has_audio": False}
    try:
        completed = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration:stream=codec_type",
                "-of",
                "json",
                str(video_path),
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            return {"size_bytes": size_bytes, "duration_seconds": 0.0, "has_audio": False}
        payload = json.loads(completed.stdout or "{}")
        duration = float((payload.get("format") or {}).get("duration") or 0.0)
        streams = payload.get("streams") or []
        has_audio = any(s.get("codec_type") == "audio" for s in streams if isinstance(s, dict))
        return {
            "size_bytes": size_bytes,
            "duration_seconds": duration if math.isfinite(duration) and duration > 0 else 0.0,
            "has_audio": has_audio,
        }
    except Exception:
        return {"size_bytes": size_bytes, "duration_seconds": 0.0, "has_audio": False}


def adaptive_max_frames(duration: float) -> int:
    """按视频时长自适应决定有效关键帧上限（12–40 帧）。"""
    return min(40, max(12, int(duration / 45.0) + 12))


def compute_candidate_timestamps(
    duration: float,
    max_frames: Optional[int] = None,
    *,
    course_detail: bool = False,
    segments: Optional[List[Dict[str, Any]]] = None,
    changes: Optional[List[float]] = None,
) -> Tuple[List[float], int]:
    """根据视频时长生成自适应候选抽帧时间点列表与目标关键帧上限。"""
    if duration <= 0:
        raise ValueError("视频时长必须大于 0。")
    target = int(max_frames) if max_frames and max_frames > 0 else adaptive_max_frames(duration)
    target = max(1, min(40, target))

    # 短片避免重复抽帧。课程可多取本地候选帧，送入视觉模型的总帧数上限不变。
    if duration <= 12.0:
        n_candidates = max(3, min(24, int(round(duration * 2.0))))
        target = min(target, n_candidates)
    else:
        n_candidates = min(90, max(24, int(round(target * 2.2))))
        if course_detail:
            n_candidates = max(n_candidates, min(160, math.ceil(duration / 5)))

    margin = min(0.5, duration * 0.05)
    t0 = max(0.0, margin)
    t1 = max(t0, duration - margin)
    if n_candidates == 1 or abs(t1 - t0) < 0.05:
        return [round(duration * 0.5, 3)], min(target, 1)

    step = (t1 - t0) / (n_candidates - 1)
    times: List[float] = []
    seen = set()
    for i in range(n_candidates):
        ts = round(min(duration - 0.02, max(0.0, t0 + i * step)), 3)
        if ts not in seen:
            seen.add(ts)
            times.append(ts)
    if changes:
        times = _focus_timestamps(times, changes)
    if course_detail and segments:
        # 标注、打字和修改参数往往发生在两个句子之间。填补均匀采样遗漏的停顿。
        gaps = []
        last_end = 0.0
        for segment in segments:
            try:
                start, end = float(segment["start"]), float(segment["end"])
            except (TypeError, ValueError, KeyError):
                continue
            if not 0 <= start < end or start > duration:
                continue
            if start - last_end >= 3 and not any(last_end < t < start for t in times):
                gaps.append((start - last_end, round((last_end + start) / 2, 3)))
            last_end = max(last_end, end)
        times = sorted(set(times).union(t for _, t in sorted(gaps, reverse=True)[:40]))
    return times, target


def format_timestamp_label(timestamp_ms: int) -> str:
    """格式化时间戳徽章：不足 1 小时用 MM:SS，满 1 小时用 H:MM:SS。"""
    total_seconds = max(0, int(round(timestamp_ms / 1000.0)))
    hours, rem = divmod(total_seconds, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def _focus_timestamps(times: List[float], changes: List[float]) -> List[float]:
    """用一部分均匀采样名额检查变化点，保留首尾和其他时段的覆盖。"""
    if len(times) < 3:
        return times
    budget = len(times) // 2
    count = min(len(changes), budget)
    focus = [changes[i] for i in np.linspace(0, len(changes) - 1, count, dtype=int)]
    # 变化不密集时补采操作前的状态，便于核对改动前后的数值或运算符。
    before = [round(t - 0.4, 3) for t in focus if t >= 0.4]
    focus.extend(before[i] for i in np.linspace(0, len(before) - 1, min(len(before), budget - count), dtype=int))
    remaining = len(times) - len(focus)
    anchors = [times[i] for i in np.linspace(0, len(times) - 1, remaining, dtype=int)]
    # 低帧率录屏向前寻帧时可能直接读到下一状态，邻近的普通采样让位于实际变化点。
    anchors = [t for t in anchors if t in (times[0], times[-1]) or all(abs(t - c) >= 0.2 for c in focus)]
    return sorted(set(focus + anchors))


def _try_import_cv2():
    try:
        import cv2  # type: ignore

        return cv2
    except Exception:
        return None


class _OptionalYuNetDetector:
    """OpenCV YuNet 人脸检测器（字节流加载，免疫 Windows 非 ASCII 路径；缺失时优雅降级）。"""

    def __init__(self, width: int = ANALYSIS_W, height: int = ANALYSIS_H, score: float = 0.60):
        self.available = False
        self.width = width
        self.height = height
        self._det = None
        cv2 = _try_import_cv2()
        if cv2 is None or not YUNET_MODEL_PATH.is_file():
            return
        try:
            buf = np.fromfile(str(YUNET_MODEL_PATH), dtype=np.uint8)
            self._det = cv2.FaceDetectorYN.create(
                "onnx",
                buf,
                np.array([], dtype=np.uint8),
                (width, height),
                score,
                0.3,
                50,
            )
            self.available = True
        except Exception as exc:
            logger.debug(f"YuNet 人脸检测初始化跳过: {exc}")
            self.available = False

    def detect(self, rgb_array: np.ndarray) -> List[Tuple[int, int, int, int, float]]:
        if not self.available or self._det is None:
            return []
        try:
            h, w = rgb_array.shape[:2]
            if w != self.width or h != self.height:
                self._det.setInputSize((w, h))
                self.width, self.height = w, h
            bgr = np.ascontiguousarray(rgb_array[:, :, ::-1])
            _, faces = self._det.detect(bgr)
            if faces is None:
                return []
            boxes: List[Tuple[int, int, int, int, float]] = []
            for row in faces:
                x, y, fw, fh, sc = int(row[0]), int(row[1]), int(row[2]), int(row[3]), float(row[-1])
                if fw > 0 and fh > 0:
                    boxes.append((x, y, fw, fh, sc))
            return boxes
        except Exception:
            return []


def compute_frame_metrics(
    rgb_array: np.ndarray,
    face_boxes: Optional[List[Tuple[int, int, int, int, float]]] = None,
    cv2_module: Any = None,
) -> Dict[str, Any]:
    """零成本本地像素分析：明暗/空白检测、拉普拉斯清晰度、非人脸区文字/边缘密度。"""
    h, w = rgb_array.shape[:2]
    gray = (
        0.299 * rgb_array[:, :, 0].astype(np.float32)
        + 0.587 * rgb_array[:, :, 1].astype(np.float32)
        + 0.114 * rgb_array[:, :, 2].astype(np.float32)
    )
    mean_luma = float(np.mean(gray))
    std_luma = float(np.std(gray))
    is_blank = (mean_luma < BLANK_MEAN_MAX and std_luma < BLANK_STD_MAX) or (std_luma < SOLID_STD_MAX)

    # 拉普拉斯清晰度（与 QinLei qa_check.py 一致的 5 点拉普拉斯核，cv2 可用时亦兼容）
    if cv2_module is not None:
        try:
            gray_u8 = np.clip(gray, 0, 255).astype(np.uint8)
            sharpness = float(cv2_module.Laplacian(gray_u8, cv2_module.CV_64F).var())
        except Exception:
            lap = (
                -4.0 * gray[1:-1, 1:-1]
                + gray[:-2, 1:-1]
                + gray[2:, 1:-1]
                + gray[1:-1, :-2]
                + gray[1:-1, 2:]
            )
            sharpness = float(np.var(lap))
    else:
        lap = (
            -4.0 * gray[1:-1, 1:-1]
            + gray[:-2, 1:-1]
            + gray[2:, 1:-1]
            + gray[1:-1, :-2]
            + gray[1:-1, 2:]
        )
        sharpness = float(np.var(lap))

    # 计算人脸占比与非人脸区高对比边缘/文字密度（PPT/代码/公式/白板特征显著高于纯口播背景）
    boxes = face_boxes or []
    face_mask = np.zeros((h, w), dtype=bool)
    for fx, fy, fw, fh, _ in boxes:
        x0 = max(0, fx)
        y0 = max(0, fy)
        x1 = min(w, fx + fw)
        y1 = min(h, fy + fh)
        if x1 > x0 and y1 > y0:
            face_mask[y0:y1, x0:x1] = True
    face_area_ratio = float(np.mean(face_mask)) if boxes else 0.0

    gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
    gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :]))
    edges = (gx + gy) > 25.0
    non_face_mask = ~face_mask
    non_face_pixels = int(np.sum(non_face_mask))
    if non_face_pixels > 0:
        non_face_edge_density = float(np.sum(edges & non_face_mask) / non_face_pixels)
    else:
        non_face_edge_density = 0.0

    # 纯人像口播判定：人脸占比明显且非人脸区缺乏高密度文字/图表边缘
    is_talking_head = face_area_ratio >= 0.04 and non_face_edge_density < 0.06

    return {
        "mean_luma": round(mean_luma, 2),
        "std_luma": round(std_luma, 2),
        "is_blank": is_blank,
        "sharpness": round(sharpness, 2),
        "face_area_ratio": round(face_area_ratio, 4),
        "non_face_edge_density": round(non_face_edge_density, 4),
        "is_talking_head": is_talking_head,
        # 保留分析图的字形细节，使用有符号整数避免计算帧差时下溢。
        "thumb": gray.astype(np.int16),
    }


def filter_and_select_candidates(
    candidates: List[Dict[str, Any]],
    target_frames: int,
    static_diff_threshold: float = STATIC_DIFF_THRESHOLD,
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """执行本地像素过滤：去黑屏/空白 -> 相对清晰度去糊 -> 帧差去重 -> YuNet 人脸降权 -> 时域均衡选帧。"""
    stats = {
        "blank_dropped": 0,
        "blur_dropped": 0,
        "static_dropped": 0,
        "talking_head_downweighted": 0,
    }
    if not candidates:
        return [], stats

    # 1. 黑屏/纯色空白帧过滤（若全片皆空白则兜底保留）
    non_blank = [c for c in candidates if not c["metrics"]["is_blank"]]
    if non_blank:
        stats["blank_dropped"] = len(candidates) - len(non_blank)
        pool = non_blank
    else:
        pool = list(candidates)

    # 2. 相对清晰度去糊（上限封顶避免高锐度录屏 PPT 误杀正常实拍/板书镜头）
    sharp_values = [c["metrics"]["sharpness"] for c in pool]
    median_sharp = float(np.median(sharp_values)) if sharp_values else 0.0
    blur_cutoff = max(MIN_ABS_SHARPNESS, min(MAX_BLUR_CUTOFF, median_sharp * RELATIVE_SHARPNESS_RATIO))
    crisp = [c for c in pool if c["metrics"]["sharpness"] >= blur_cutoff]
    if len(crisp) >= min(len(pool), max(3, target_frames // 3)):
        stats["blur_dropped"] = len(pool) - len(crisp)
        pool = crisp

    # 3. 相邻静态/重复帧去重（PPT 长时间停留在同一页或主播静止口播时去重；遇到更清晰帧则替换）
    deduped: List[Dict[str, Any]] = []
    for cand in pool:
        if not deduped:
            cand["change_score"] = 15.0
            deduped.append(cand)
            continue
        prev = deduped[-1]
        t_cur = cand["metrics"]["thumb"]
        t_prv = prev["metrics"]["thumb"]
        min_h = min(t_cur.shape[0], t_prv.shape[0])
        min_w = min(t_cur.shape[1], t_prv.shape[1])
        delta = np.abs(t_cur[:min_h, :min_w] - t_prv[:min_h, :min_w])
        diff = float(np.mean(delta))
        # 一行代码或属性值的改动会被全屏均值稀释。保留多行像素上有明显变化的内容，过滤细光标闪烁。
        changed = delta > 32
        screen_edit = (
            np.count_nonzero(changed) >= 9
            and np.count_nonzero(changed.any(axis=0)) >= 3
            and np.count_nonzero(changed.any(axis=1)) >= 3
        )
        if diff < static_diff_threshold and not screen_edit:
            stats["static_dropped"] += 1
            # 画面几乎一致时，如果当前帧显著更清晰，替换上一帧
            if cand["metrics"]["sharpness"] > prev["metrics"]["sharpness"] * 1.25:
                cand["change_score"] = prev.get("change_score", 10.0)
                if prev.get("detail_reason"):
                    cand["detail_reason"] = prev["detail_reason"]
                deduped[-1] = cand
            continue
        cand["change_score"] = diff
        if diff < static_diff_threshold and not cand["metrics"]["is_talking_head"]:
            cand["detail_reason"] = "局部变化"
        deduped.append(cand)

    # 4. 综合内容信息量评分（边缘/文字密度 + 清晰度 + 场景变化 - 纯口播人脸降权）
    sharp_norm_base = max(median_sharp, 50.0)
    for item in deduped:
        m = item["metrics"]
        sharp_norm = min(2.0, m["sharpness"] / sharp_norm_base)
        edge_boost = min(3.0, m["non_face_edge_density"] * 18.0)
        change_boost = 1.5 if item.get("detail_reason") else min(2.0, item.get("change_score", 10.0) / 15.0)
        score = 1.0 + edge_boost + 0.55 * sharp_norm + 0.45 * change_boost
        if m["is_talking_head"]:
            score *= 0.35
            stats["talking_head_downweighted"] += 1
        elif m["face_area_ratio"] >= 0.08:
            # 半屏人像 + 字幕/图表场景轻微降权，保留纯 PPT/代码优先权
            score *= 0.72
        item["priority_score"] = round(float(score), 4)

    # 5. 超出预算时做分桶优先挑选，兼顾全片时间覆盖与高信息量画面胜出
    if len(deduped) <= target_frames:
        selected = deduped
    elif target_frames == 1:
        selected = [max(deduped, key=lambda c: c["priority_score"])]
    else:
        selected = _stratified_select(deduped, target_frames)

    selected.sort(key=lambda c: c["timestamp_ms"])
    for index, item in enumerate(selected):
        if item["metrics"]["is_talking_head"]:
            continue
        if index + 1 < len(selected) and selected[index + 1].get("detail_reason") == "局部变化":
            item.setdefault("detail_reason", "变化前对照")
        if item["metrics"]["non_face_edge_density"] >= 0.10:
            item.setdefault("detail_reason", "密集图文")
    return selected, stats


def _stratified_select(items: List[Dict[str, Any]], target: int) -> List[Dict[str, Any]]:
    """将时间线切分为 target 个槽位，每槽选信息量最高帧，确保全片覆盖且 PPT/代码战胜口播。"""
    n = len(items)
    chosen_indices: List[int] = []
    for slot in range(target):
        lo = int(math.floor(slot * n / target))
        hi = int(math.floor((slot + 1) * n / target))
        hi = max(lo + 1, min(n, hi))
        best_idx = max(range(lo, hi), key=lambda idx: items[idx]["priority_score"])
        chosen_indices.append(best_idx)
    return [items[idx] for idx in sorted(set(chosen_indices))]


def _load_badge_font(size: int = 20) -> Any:
    font_candidates = (
        r"C:\Windows\Fonts\HarmonyOS_Sans_SC_Bold.ttf",
        r"C:\Windows\Fonts\NotoSansSC-Bold.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    )
    for fp in font_candidates:
        if os.path.isfile(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _fit_cell(image: Image.Image, cell_w: int = CELL_W, cell_h: int = CELL_H) -> Image.Image:
    """等比缩放进单元格并居中铺底，绝不裁切 PPT/代码边缘文字。"""
    src_w, src_h = image.size
    if src_w <= 0 or src_h <= 0:
        return Image.new("RGB", (cell_w, cell_h), (18, 18, 22))
    scale = min(cell_w / src_w, cell_h / src_h)
    new_w = max(1, int(round(src_w * scale)))
    new_h = max(1, int(round(src_h * scale)))
    resized = image.resize((new_w, new_h), Image.Resampling.LANCZOS)
    cell = Image.new("RGB", (cell_w, cell_h), (18, 18, 22))
    cell.paste(resized, ((cell_w - new_w) // 2, (cell_h - new_h) // 2))
    return cell


def build_contact_sheets(
    frames: List[Dict[str, Any]],
    sheets_dir: Path,
    output_root: Path,
    *,
    course_detail: bool = False,
) -> List[Dict[str, Any]]:
    """将关键帧打包为 2×2 拼图。课程模式将时间放在每格画面上方，保留文件名和首行代码。"""
    sheets_dir.mkdir(parents=True, exist_ok=True)
    cell_w, cell_h = (1280, 720) if course_detail else (CELL_W, CELL_H)
    header = 44 if course_detail else 0
    row_h = header + cell_h
    font = _load_badge_font(20)
    per_sheet = SHEET_COLS * SHEET_ROWS
    sheets: List[Dict[str, Any]] = []

    for sheet_idx, offset in enumerate(range(0, len(frames), per_sheet), start=1):
        group = frames[offset : offset + per_sheet]
        canvas = Image.new("RGB", (SHEET_COLS * cell_w, SHEET_ROWS * row_h), (18, 18, 22))
        draw = ImageDraw.Draw(canvas)

        for cell_idx, frame in enumerate(group):
            row, col = divmod(cell_idx, SHEET_COLS)
            x0, y0 = col * cell_w, row * row_h
            with Image.open(frame["path"]) as im:
                cell = _fit_cell(im.convert("RGB"), cell_w, cell_h)
            canvas.paste(cell, (x0, y0 + header))

            # 左上角高对比时间戳徽章（清晰标识 MM:SS，供多模态视觉模型精确对齐）
            badge_text = f"#{frame['index']} {frame['timestamp_label']}"
            try:
                bbox = draw.textbbox((0, 0), badge_text, font=font)
                tw = bbox[2] - bbox[0]
                th = bbox[3] - bbox[1]
            except Exception:
                tw, th = len(badge_text) * 11, 20
            pad_x, pad_y = 10, 6
            draw.rectangle(
                [x0 + 8, y0 + 8, x0 + 8 + tw + pad_x * 2, y0 + 8 + th + pad_y * 2],
                fill=(12, 14, 18),
                outline=(245, 205, 70),
                width=2,
            )
            draw.text(
                (x0 + 8 + pad_x, y0 + 8 + pad_y - 2),
                badge_text,
                fill=(255, 232, 96),
                font=font,
            )
            frame["sheet_index"] = sheet_idx
            frame["cell_index"] = cell_idx

        # 绘制细网格分割线，帮助视觉模型准确区隔四格画面
        draw.line([(cell_w, 0), (cell_w, canvas.height)], fill=(65, 70, 80), width=2)
        draw.line([(0, row_h), (canvas.width, row_h)], fill=(65, 70, 80), width=2)

        sheet_path = sheets_dir / f"sheet-{sheet_idx:03d}.jpg"
        canvas.save(sheet_path, format="JPEG", quality=88)
        sheets.append(
            {
                "index": sheet_idx,
                "path": str(sheet_path),
                "rel_path": sheet_path.resolve().relative_to(output_root.resolve()).as_posix(),
                "frames": list(group),
            }
        )

    return sheets


def extract_hd_frame(ffmpeg: str, video_path: Path, sec: float, dest: Path) -> bool:
    """按原视频时间抽取一张高清帧，限制并行任务的解码和编码线程。"""
    cmd = [
        ffmpeg, "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{sec:.3f}",
        "-threads", "2", "-filter_threads", "1", "-i", str(video_path), "-frames:v", "1",
        "-vf", "scale=w='min(3840,iw)':h='min(3840,ih)':force_original_aspect_ratio=decrease",
        "-q:v", "2", "-threads", "1", str(dest),
    ]
    try:
        proc = subprocess.run(cmd, check=False, capture_output=True, timeout=45)
    except subprocess.TimeoutExpired:
        return False
    return proc.returncode == 0 and dest.is_file() and dest.stat().st_size > 0


def _restore_scout(record: dict, target: Path) -> dict:
    # 不复用其他笔记的绝对路径。即使源笔记被清理，当前笔记的图片仍然可读。
    task = record["task"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", task):
        raise ValueError("无效来源任务")
    source = target.parent / task
    scout = record["scout"]
    frames = {f["id"]: f for f in scout["frames"]}
    for item in scout["frames"] + scout["sheets"]:
        rel = item["rel_path"]
        if not re.fullmatch(r"(frames/kf-[0-9-]+|sheets/sheet-[0-9]+)\.jpg", rel):
            raise ValueError("无效关键帧路径")
        data = (source / rel).read_bytes()
        if hashlib.sha256(data).hexdigest() != record["checksums"][rel]:
            raise ValueError("关键帧文件已变化")
        dest = target / rel
        if source != target:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        item["path"] = str(dest)
    for sheet in scout["sheets"]:
        sheet["frames"] = [frames[f["id"]] for f in sheet["frames"]]
    return scout


def scout_video(
    video_path: Path,
    output_dir: Path,
    *,
    max_frames: Optional[int] = None,
    workers: int = 6,
    course_detail: bool = False,
    segments: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    video, target = Path(video_path), Path(output_dir)
    options = dict(max_frames=max_frames, workers=workers, course_detail=course_detail, segments=segments)
    if target.parent.name != "vision" or not video.is_file():
        return _extract_scout(video, target, **options)
    bounds = [(s.get("start"), s.get("end")) for s in segments or [] if isinstance(s, dict)] if course_detail else []
    key = digest("scout-v1", str(target.parent.resolve()), file_signature(video), max_frames, course_detail, bounds)
    index = Path(os.getenv("NOTE_OUTPUT_DIR", "note_results")) / ".materials" / f"{key}.frames.json"
    index.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(index.with_suffix(".lock")):
        scout = None
        if index.is_file():
            try:
                record = json.loads(index.read_bytes())
                scout = _restore_scout(record, target)
                checksums = record["checksums"]
            except (OSError, TypeError, ValueError, KeyError):
                logger.info("关键帧缓存已失效，将重新抽帧")
        if scout is None:
            scout = _extract_scout(video, target, **options)
            if scout["stats"].get("scan_incomplete"):
                return scout
            checksums = {f["rel_path"]: hashlib.sha256(Path(f["path"]).read_bytes()).hexdigest()
                         for f in scout["frames"] + scout["sheets"]}
        scout["cache_key"] = digest(key, checksums)
        atomic_json(index, {"task": target.name, "scout": scout, "checksums": checksums})
        return scout


def _extract_scout(video_path, output_dir, *, max_frames, workers, course_detail, segments):
    """一站式本地视觉侦察：并行快抽 -> 去黑/去糊/去静帧/YuNet人脸降权 -> 保存单帧与 2×2 拼图。"""
    video_path = Path(video_path)
    output_dir = Path(output_dir)
    if not video_path.is_file():
        raise RuntimeError(f"视频文件不存在：{video_path}")

    ffmpeg = find_media_tool("ffmpeg")
    ffprobe = find_media_tool("ffprobe")
    if not ffmpeg or not ffprobe:
        missing = [t for t, p in (("ffmpeg", ffmpeg), ("ffprobe", ffprobe)) if not p]
        raise RuntimeError("缺少媒体工具：" + "、".join(missing))

    duration = probe_duration(video_path, ffprobe_bin=ffprobe)
    changes = detect_scene_timestamps(video_path, duration=duration)
    candidate_times, target_frames = compute_candidate_timestamps(
        duration, max_frames=max_frames, course_detail=course_detail, segments=segments, changes=changes,
    )

    frames_dir = output_dir / "frames"
    sheets_dir = output_dir / "sheets"
    # 正文可能仍引用旧帧。新一轮只按本次清单选图，不提前清空既有图库。
    for sub in (frames_dir, sheets_dir):
        sub.mkdir(parents=True, exist_ok=True)

    cv2_mod = _try_import_cv2()
    yunet = _OptionalYuNetDetector(width=ANALYSIS_W, height=ANALYSIS_H)

    with tempfile.TemporaryDirectory(prefix="shizhi_scout_") as tmp_dir:
        tmp_root = Path(tmp_dir)

        def _extract_one(item: Tuple[int, float]) -> Optional[Tuple[int, float, Path]]:
            idx, sec = item
            dest = tmp_root / f"cand-{idx:04d}.jpg"
            return (idx, sec, dest) if extract_hd_frame(ffmpeg, video_path, sec, dest) else None

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(workers, len(candidate_times)))) as pool:
            extracted = [res for res in pool.map(_extract_one, enumerate(candidate_times)) if res is not None]

        if not extracted:
            raise RuntimeError("FFmpeg 未能从视频中抽取到任何有效帧。")

        extracted.sort(key=lambda r: r[0])
        candidates: List[Dict[str, Any]] = []
        for idx, sec, jpg_path in extracted:
            try:
                with Image.open(jpg_path) as im:
                    im.draft("RGB", (ANALYSIS_W, ANALYSIS_H))
                    rgb_im = im.convert("RGB")
                    # 统一分析分辨率（等比缩放并补齐），用于快速像素统计和 YuNet 人脸检测
                    analysis_im = _fit_cell(rgb_im, ANALYSIS_W, ANALYSIS_H)
                    rgb_arr = np.asarray(analysis_im, dtype=np.uint8)
            except Exception:
                continue
            face_boxes = yunet.detect(rgb_arr) if yunet.available else []
            metrics = compute_frame_metrics(rgb_arr, face_boxes=face_boxes, cv2_module=cv2_mod)
            candidates.append(
                {
                    "timestamp_ms": int(round(sec * 1000)),
                    "timestamp_seconds": round(sec, 3),
                    "temp_path": jpg_path,
                    "metrics": metrics,
                }
            )

        selected, stats = filter_and_select_candidates(candidates, target_frames=target_frames)
        stats["change_points"] = len(changes or [])
        if changes is None:
            stats["scan_incomplete"] = True
        if not selected:
            raise RuntimeError("过滤后未保留有效关键帧。")

        final_frames: List[Dict[str, Any]] = []
        for index, item in enumerate(selected, start=1):
            ts_ms = item["timestamp_ms"]
            filename = f"kf-{index:04d}-{ts_ms:09d}.jpg"
            dest = frames_dir / filename
            shutil.copy2(item["temp_path"], dest)
            m = item["metrics"]
            final_frames.append(
                {
                    "id": f"kf-{index:04d}",
                    "index": index,
                    "timestamp_ms": ts_ms,
                    "timestamp_seconds": item["timestamp_seconds"],
                    "timestamp_label": format_timestamp_label(ts_ms),
                    "path": str(dest),
                    "rel_path": dest.resolve().relative_to(output_dir.resolve()).as_posix(),
                    "sharpness": m["sharpness"],
                    "face_area_ratio": m["face_area_ratio"],
                    "non_face_edge_density": m["non_face_edge_density"],
                    "is_talking_head": m["is_talking_head"],
                    "priority_score": item["priority_score"],
                    "detail_reason": item.get("detail_reason", ""),
                }
            )

        sheets = build_contact_sheets(final_frames, sheets_dir, output_dir, course_detail=course_detail)

    return {
        "duration_seconds": round(duration, 3),
        "candidate_count": len(candidates),
        "selected_count": len(final_frames),
        "sheet_count": len(sheets),
        "max_frames": target_frames,
        "yunet_used": yunet.available,
        "cv2_used": cv2_mod is not None,
        "stats": stats,
        "frames": final_frames,
        "sheets": sheets,
    }


def scout_gallery_images(
    image_paths: List[Path],
    output_dir: Path,
    *,
    captions: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """将图文帖子或长文插图标准化写入 `vision/{task_id}/frames/` 并打包高清 2×2 拼图供多模态直读。"""
    output_dir = Path(output_dir)
    frames_dir = output_dir / "frames"
    sheets_dir = output_dir / "sheets"
    for sub in (frames_dir, sheets_dir):
        sub.mkdir(parents=True, exist_ok=True)

    cv2_mod = _try_import_cv2()
    yunet = _OptionalYuNetDetector(width=ANALYSIS_W, height=ANALYSIS_H)
    final_frames: List[Dict[str, Any]] = []

    for raw_idx, raw_path in enumerate(image_paths, start=1):
        src = Path(raw_path)
        if not src.is_file() or src.stat().st_size <= 0:
            continue
        try:
            with Image.open(src) as im:
                transposed = ImageOps.exif_transpose(im)
                rgb_im = transposed.convert("RGB")
                w, h = rgb_im.size
                if max(w, h) > 3840:
                    scale = 3840.0 / float(max(w, h))
                    rgb_im = rgb_im.resize(
                        (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                        Image.Resampling.LANCZOS,
                    )
                index = len(final_frames) + 1
                filename = f"img-{index:04d}.jpg"
                dest = frames_dir / filename
                rgb_im.save(dest, format="JPEG", quality=92)

                analysis_im = _fit_cell(rgb_im, ANALYSIS_W, ANALYSIS_H)
                rgb_arr = np.asarray(analysis_im, dtype=np.uint8)
        except Exception as exc:
            logger.warning("标准化图集第 %d 张图片失败 (%s): %s", raw_idx, src, exc)
            continue

        face_boxes = yunet.detect(rgb_arr) if yunet.available else []
        m = compute_frame_metrics(rgb_arr, face_boxes=face_boxes, cv2_module=cv2_mod)
        ts_ms = index * 1000
        cap_hint = (
            str(captions[raw_idx - 1]).strip()
            if captions and (raw_idx - 1) < len(captions) and str(captions[raw_idx - 1] or "").strip()
            else f"图{index:02d}"
        )
        badge_label = f"图{index:02d}"
        # 文字边缘密集的知识卡/导图/表格自动标记 dense_text，触发单张原图高清复核
        detail_reason = "dense_text" if m["non_face_edge_density"] >= 0.075 else ""
        final_frames.append(
            {
                "id": f"img-{index:04d}",
                "index": index,
                "timestamp_ms": ts_ms,
                "timestamp_seconds": float(index),
                "timestamp_label": badge_label,
                "caption": cap_hint,
                "path": str(dest),
                "rel_path": dest.resolve().relative_to(output_dir.resolve()).as_posix(),
                "sharpness": m["sharpness"],
                "face_area_ratio": m["face_area_ratio"],
                "non_face_edge_density": m["non_face_edge_density"],
                "is_talking_head": m["is_talking_head"],
                "priority_score": 100.0,
                "detail_reason": detail_reason,
            }
        )

    if not final_frames:
        raise RuntimeError("未能从图文素材中加载任何有效图片。")

    sheets = build_contact_sheets(final_frames, sheets_dir, output_dir, course_detail=True)
    stats = {
        "blank_dropped": 0,
        "blur_dropped": 0,
        "static_dropped": 0,
        "talking_head_downweighted": sum(1 for f in final_frames if f["is_talking_head"]),
        "gallery_mode": 1,
    }
    return {
        "duration_seconds": 0.0,
        "candidate_count": len(image_paths),
        "selected_count": len(final_frames),
        "sheet_count": len(sheets),
        "max_frames": len(final_frames),
        "yunet_used": yunet.available,
        "cv2_used": cv2_mod is not None,
        "stats": stats,
        "frames": final_frames,
        "sheets": sheets,
    }


def detect_scene_timestamps(
    video_path: Path,
    *,
    duration: float,
    timeout: int = 45,
) -> Optional[List[float]]:
    """扫描失败返回 None，区别于成功扫描后没有画面变化。"""
    ffmpeg = find_media_tool("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("未找到 ffmpeg，无法检测场景切换。")
    # 长课只快扫编码关键帧。无可用变化时仍有均匀采样和静默段采样。
    interval = max(0.32, duration / 1800)
    # 在解码前丢弃非关键帧，避免部分 AV1 解码器仍逐帧解码整节课。
    fast_seek = ["-discard", "nokey"] if duration > 600 else []
    filters = (
        f"setpts=PTS-STARTPTS,select='isnan(prev_selected_t)+gte(t-prev_selected_t,{interval:.4f})',"
        "scale=640:360:flags=fast_bilinear,format=gray,tblend=all_mode=difference,"
        "bbox=min_val=32,metadata=mode=print:file=-"
    )
    try:
        completed = subprocess.run(
            [
                ffmpeg, "-nostdin", "-loglevel", "error", "-threads", "2", "-filter_threads", "1",
                *fast_seek, "-i", str(video_path), "-an", "-sn", "-vf", filters, "-f", "null", "-",
            ],
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        logger.warning("场景切换检测超时，跳过场景辅助时间戳。")
        return None
    if completed.returncode != 0:
        logger.warning(f"场景切换检测返回非零状态，跳过: {completed.stderr[:200]}")
        return None
    times = sorted({
        round(float(ts), 3) for ts, width, height in CHANGE_RE.findall(completed.stdout)
        if int(width) >= 3 and int(height) >= 3 and 0 < float(ts) < duration
    })
    if len(times) > 80:
        # 连续拖动、书写时优先保留停下来的状态，避免只把前几分钟送去选段。
        settled = [t for t, after in zip(times, times[1:] + [duration]) if after - t >= interval * 1.8]
        if len(settled) >= 8:
            times = settled
        times = [times[i] for i in np.linspace(0, len(times) - 1, min(len(times), 80), dtype=int)]
    return times


def cut_video_clips(
    video_path: Path,
    output_dir: Path,
    clips: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """使用内置 FFmpeg 裁切 720p H.264 精选视频片段供 LongCat-2.5 分析与本地预览。"""
    ffmpeg = find_media_tool("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("未找到 ffmpeg，无法裁切精选视频片段。")
    clips_dir = Path(output_dir) / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)

    results: List[Dict[str, Any]] = []
    for index, clip in enumerate(clips, start=1):
        start_ms = int(clip["start_ms"])
        end_ms = int(clip["end_ms"])
        if start_ms < 0 or end_ms <= start_ms:
            raise RuntimeError(f"精选片段时间区间非法: {start_ms}–{end_ms} ms")
        stable_id = str(clip.get("id") or f"clip-{index:03d}")
        destination = clips_dir / f"{stable_id}-{start_ms:09d}-{end_ms:09d}.mp4"
        if not destination.is_file() or destination.stat().st_size <= 0:
            temporary = destination.with_name(f".{destination.stem}-{uuid.uuid4().hex}.tmp.mp4")
            cmd = [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{start_ms / 1000.0:.3f}",
                "-i",
                str(video_path),
                "-t",
                f"{(end_ms - start_ms) / 1000.0:.3f}",
                "-map",
                "0:v:0",
                "-map",
                "0:a?",
                "-vf",
                "scale=w='min(1280,iw)':h='min(720,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,fps=12",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "26",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "64k",
                "-movflags",
                "+faststart",
                str(temporary),
            ]
            try:
                completed = subprocess.run(
                    cmd,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=900,
                )
            except subprocess.TimeoutExpired as exc:
                temporary.unlink(missing_ok=True)
                raise RuntimeError(f"裁切片段 {stable_id} 超时。") from exc
            if completed.returncode != 0 or not temporary.is_file() or temporary.stat().st_size <= 0:
                temporary.unlink(missing_ok=True)
                detail = (completed.stderr or completed.stdout or "").strip()[:300]
                raise RuntimeError(f"裁切片段 {stable_id} 失败: {detail}")
            temporary.replace(destination)

        info = probe_video_info(destination)
        results.append(
            {
                **clip,
                "id": stable_id,
                "path": str(destination),
                "rel_path": destination.resolve().relative_to(Path(output_dir).resolve()).as_posix(),
                "media_probe": info,
            }
        )
    return results
