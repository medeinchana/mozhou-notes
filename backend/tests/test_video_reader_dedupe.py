"""墨舟笔记 `VideoReader` 抽帧分片、并发目录隔离与感知/字节双重去重单元测试。"""
from __future__ import annotations

import io
from pathlib import Path
import re
from unittest.mock import patch

from PIL import Image, ImageDraw
import pytest

from app.utils import video_reader as vr_mod
from app.utils.video_reader import VideoReader


def _build_mock_ffmpeg_writer(payloads_by_sec: dict[int, bytes]):
    def _fake_run(cmd: list[str], check: bool = True) -> int:
        _ = check
        jpg_arg = next((token for token in cmd if isinstance(token, str) and token.endswith(".jpg")), None)
        assert jpg_arg is not None, f"FFmpeg 命令缺少 .jpg 输出路径: {cmd}"
        hit = re.search(r"frame_(\d{2,})_(\d{2})\.jpg$", jpg_arg)
        assert hit is not None, f"非预期的帧文件名: {jpg_arg}"
        sec = int(hit.group(1)) * 60 + int(hit.group(2))
        Path(jpg_arg).write_bytes(payloads_by_sec[sec])
        return 0

    return _fake_run


def _render_slide_jpeg(bg_rgb: tuple[int, int, int], box_rgb: tuple[int, int, int], quality: int = 92) -> bytes:
    img = Image.new("RGB", (160, 90), bg_rgb)
    try:
        draw = ImageDraw.Draw(img)
        draw.rectangle((24, 18, 136, 72), fill=box_rgb)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        return buf.getvalue()
    finally:
        img.close()


def test_run_isolates_temp_workspaces_and_keeps_partial_last_grid(tmp_path: Path) -> None:
    reader = VideoReader(
        "lecture.mp4",
        grid_size=(2, 2),
        frame_interval=1,
        frame_dir=str(tmp_path),
        grid_dir=str(tmp_path),
    )
    unrelated_frame = tmp_path / "frame_00_00.jpg"
    unrelated_grid = tmp_path / "grid_1.jpg"
    unrelated_frame.write_bytes(b"other-task-frame")
    unrelated_grid.write_bytes(b"other-task-grid")

    frame_bytes = {sec: bytes([sec]) for sec in range(5)}
    with (
        patch.object(vr_mod.ffmpeg, "probe", return_value={"format": {"duration": "5"}}),
        patch.object(vr_mod.subprocess, "run", side_effect=_build_mock_ffmpeg_writer(frame_bytes)),
        patch.object(VideoReader, "concat_images", side_effect=lambda batch, _name: len(batch)),
        patch.object(VideoReader, "encode_images_to_base64", side_effect=lambda sheets: sheets),
    ):
        assert reader.run() == [4, 1]

    assert unrelated_frame.read_bytes() == b"other-task-frame"
    assert unrelated_grid.read_bytes() == b"other-task-grid"
    assert sorted(tmp_path.iterdir()) == sorted([unrelated_frame, unrelated_grid])


def test_long_duration_minute_parsing_and_subsecond_clip_extraction(tmp_path: Path) -> None:
    reader = VideoReader("short_clip.mp4", frame_dir=str(tmp_path), grid_dir=str(tmp_path))
    assert reader.extract_time_from_filename("frame_105_03.jpg") == 6303.0

    with (
        patch.object(vr_mod.ffmpeg, "probe", return_value={"format": {"duration": "0.7"}}),
        patch.object(vr_mod.subprocess, "run", side_effect=_build_mock_ffmpeg_writer({0: b"single"})),
    ):
        extracted = reader.extract_frames()
    assert len(extracted) == 1


def test_extract_frames_removes_adjacent_identical_payloads(tmp_path: Path) -> None:
    frames_out = tmp_path / "frames"
    grids_out = tmp_path / "grids"
    reader = VideoReader(
        video_path="synthetic.mp4",
        frame_interval=1,
        frame_dir=str(frames_out),
        grid_dir=str(grids_out),
    )
    payloads = {
        0: b"slide-1",
        1: b"slide-1",
        2: b"slide-2",
        3: b"slide-2",
    }
    with (
        patch.object(vr_mod.ffmpeg, "probe", return_value={"format": {"duration": "4"}}),
        patch.object(vr_mod.subprocess, "run", side_effect=_build_mock_ffmpeg_writer(payloads)),
    ):
        kept = reader.extract_frames(max_frames=10)

    assert [Path(p).name for p in kept] == ["frame_00_00.jpg", "frame_00_02.jpg"]


def test_perceptual_dhash_and_histogram_deduplicates_noisy_static_slides(tmp_path: Path) -> None:
    """同一页静态课件在不同 JPEG 量化质量下字节摘要不同，但感知哈希与直方图能准确识别去重。"""
    slide_a_q95 = _render_slide_jpeg((245, 246, 250), (35, 90, 210), quality=95)
    slide_a_q75 = _render_slide_jpeg((244, 246, 249), (36, 91, 209), quality=75)
    slide_b_new = _render_slide_jpeg((25, 28, 34), (240, 180, 40), quality=90)
    assert slide_a_q95 != slide_a_q75

    reader = VideoReader(
        video_path="course_slides.mp4",
        frame_interval=1,
        frame_dir=str(tmp_path / "frames"),
        grid_dir=str(tmp_path / "grids"),
    )
    payloads = {0: slide_a_q95, 1: slide_a_q75, 2: slide_b_new}
    with (
        patch.object(vr_mod.ffmpeg, "probe", return_value={"format": {"duration": "3"}}),
        patch.object(vr_mod.subprocess, "run", side_effect=_build_mock_ffmpeg_writer(payloads)),
    ):
        kept = reader.extract_frames(max_frames=10)

    assert [Path(p).name for p in kept] == ["frame_00_00.jpg", "frame_00_02.jpg"]
