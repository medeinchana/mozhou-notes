"""Comprehensive unit tests for FunASRTranscriber, TranscriberConfigManager, and config router."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import types
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import BackgroundTasks

from app.models.transcriber_model import TranscriptResult
from app.routers import config as config_router
from app.services.cookie_manager import CookieConfigManager
from app.services.transcriber_config_manager import TranscriberConfigManager
from app.transcriber import funasr_transcriber as ft
from app.transcriber import model_download_state as dl_state


@pytest.fixture(autouse=True)
def _clean_funasr_state():
    ft.reset_funasr_singleton()
    dl_state._status.clear()
    dl_state._errors.clear()
    yield
    ft.reset_funasr_singleton()
    dl_state._status.clear()
    dl_state._errors.clear()


def _create_ready_model_dirs(base_dir: Path, marker: str = "model.pt") -> None:
    for subdir, _repo_id in ft.FUNASR_MODEL_SPECS:
        d = base_dir / subdir
        d.mkdir(parents=True, exist_ok=True)
        (d / marker).write_bytes(b"weights")


# ---- Model presence & download helpers ----


def test_is_funasr_downloaded_requires_all_three_subdirs(tmp_path, monkeypatch):
    monkeypatch.setattr(ft, "get_model_dir", lambda _sub="funasr": str(tmp_path / "funasr"))
    base = tmp_path / "funasr"
    assert ft.is_funasr_downloaded() is False

    # Partial: only 2 of 3 subdirs
    (base / "seaco_paraformer").mkdir(parents=True)
    (base / "seaco_paraformer" / "model.pt").write_bytes(b"ok")
    (base / "fsmn_vad").mkdir(parents=True)
    (base / "fsmn_vad" / "model.pb").write_bytes(b"ok")
    assert ft.is_funasr_downloaded() is False

    # 3rd subdir has only readme (no weights) -> still False
    (base / "ct_punc").mkdir(parents=True)
    (base / "ct_punc" / "README.md").write_text("hi", encoding="utf-8")
    assert ft.is_funasr_downloaded() is False

    # Add weights to 3rd subdir -> True
    (base / "ct_punc" / "model.pt").write_bytes(b"ok")
    assert ft.is_funasr_downloaded() is True


def test_resolve_funasr_model_targets_prefers_local_offline_dirs(tmp_path, monkeypatch):
    base = tmp_path / "funasr"
    monkeypatch.setattr(ft, "get_model_dir", lambda _sub="funasr": str(base))

    # Before download: falls back to ModelScope repo IDs
    targets = ft.resolve_funasr_model_targets()
    assert targets["seaco_paraformer"] == "iic/speech_seaco_paraformer_large_asr_nat-zh-cn-16k-common-vocab8404-pytorch"
    assert targets["fsmn_vad"] == "iic/speech_fsmn_vad_zh-cn-16k-common-pytorch"
    assert targets["ct_punc"] == "iic/punc_ct-transformer_cn-en-common-vocab471067-large"

    # After download: resolves directly to local directories
    _create_ready_model_dirs(base)
    local_targets = ft.resolve_funasr_model_targets()
    assert local_targets["seaco_paraformer"] == str(base / "seaco_paraformer")
    assert local_targets["fsmn_vad"] == str(base / "fsmn_vad")
    assert local_targets["ct_punc"] == str(base / "ct_punc")


def test_download_funasr_models_downloads_missing_into_exact_local_dirs(tmp_path, monkeypatch):
    base = tmp_path / "funasr"
    monkeypatch.setattr(ft, "get_model_dir", lambda _sub="funasr": str(base))
    monkeypatch.delenv("MODELSCOPE_CACHE", raising=False)

    # Pre-seed fsmn_vad so it should be skipped
    (base / "fsmn_vad").mkdir(parents=True)
    (base / "fsmn_vad" / "model.pt").write_bytes(b"existing")

    calls = []

    def fake_snapshot_download(repo_id, local_dir=None, **_kwargs):
        calls.append((repo_id, local_dir))
        Path(local_dir).mkdir(parents=True, exist_ok=True)
        (Path(local_dir) / "model.pt").write_bytes(b"downloaded")
        return local_dir

    ms_mod = types.ModuleType("modelscope")
    ms_hub = types.ModuleType("modelscope.hub")
    ms_snap = types.ModuleType("modelscope.hub.snapshot_download")
    ms_snap.snapshot_download = fake_snapshot_download
    monkeypatch.setitem(sys.modules, "modelscope", ms_mod)
    monkeypatch.setitem(sys.modules, "modelscope.hub", ms_hub)
    monkeypatch.setitem(sys.modules, "modelscope.hub.snapshot_download", ms_snap)

    events = []
    paths = ft.download_funasr_models(progress_cb=lambda *a: events.append(a))

    assert len(calls) == 2
    assert calls[0] == (
        "iic/speech_seaco_paraformer_large_asr_nat-zh-cn-16k-common-vocab8404-pytorch",
        str(base / "seaco_paraformer"),
    )
    assert calls[1] == (
        "iic/punc_ct-transformer_cn-en-common-vocab471067-large",
        str(base / "ct_punc"),
    )
    assert Path(os.environ["MODELSCOPE_CACHE"]).is_dir()
    assert ft.is_funasr_downloaded() is True
    assert set(paths.keys()) == {"seaco_paraformer", "fsmn_vad", "ct_punc"}
    assert any(ev[2] == "fsmn_vad" and ev[3] == "skipped" for ev in events)


# ---- Hotwords, device selection & singleton + lock ----


def test_normalize_hotwords():
    assert ft.normalize_hotwords("  STM32\nFPGA，PID;PyTorch、C++  GPT-4 ") == "STM32 FPGA PID PyTorch C++ GPT-4"
    assert ft.normalize_hotwords("") == ""
    assert ft.normalize_hotwords(None) == ""


def test_device_selection_cuda_and_cpu_fallback(monkeypatch):
    monkeypatch.setattr(
        ft,
        "get_cuda_info",
        lambda: {"cuda_available": True, "torch_installed": True, "cuda_version": "12.4", "gpu_name": "RTX 4060", "device": "cuda"},
    )
    t_gpu = ft.FunASRTranscriber(device="cuda", hotwords="PyTorch\nSTM32")
    assert t_gpu.device == "cuda:0"
    assert t_gpu.hotwords == "PyTorch STM32"

    t_cpu_explicit = ft.FunASRTranscriber(device="cpu")
    assert t_cpu_explicit.device == "cpu"

    monkeypatch.setattr(
        ft,
        "get_cuda_info",
        lambda: {"cuda_available": False, "torch_installed": False, "cuda_version": None, "gpu_name": None, "device": "cpu"},
    )
    t_fallback = ft.FunASRTranscriber(device="cuda")
    assert t_fallback.device == "cpu"


def test_transcript_ffmpeg_hotwords_cache_and_temp_cleanup(tmp_path, monkeypatch):
    audio = tmp_path / "lecture_01.m4a"
    audio.write_bytes(b"fake audio bytes 12345")
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path / "note_results"))
    monkeypatch.setattr(
        ft,
        "get_cuda_info",
        lambda: {"cuda_available": True, "torch_installed": True, "cuda_version": "12.4", "gpu_name": "RTX 4060", "device": "cuda"},
    )

    wav_paths_seen = []

    def fake_convert(input_path, wav_path):
        assert input_path == str(audio)
        wav_paths_seen.append(wav_path)
        Path(wav_path).write_bytes(b"RIFFWAVE")
        return wav_path

    monkeypatch.setattr(ft, "convert_to_wav_16k_mono", fake_convert)

    fake_model = MagicMock()
    fake_model.generate.return_value = [
        {
            "text": "今天讲STM32和PyTorch。",
            "sentence_info": [
                {
                    "start": 120,
                    "end": 2450,
                    "text": "今天讲STM32和PyTorch。",
                    "timestamp": [
                        [120, 300],
                        [300, 500],
                        [500, 700],
                        [700, 1200],
                        [1200, 1400],
                        [1400, 2450],
                    ],
                }
            ],
        }
    ]
    load_calls = []

    def fake_load(device):
        load_calls.append(device)
        return fake_model, device

    monkeypatch.setattr(ft, "_load_automodel", fake_load)

    transcriber = ft.FunASRTranscriber(device="cuda", hotwords="STM32\nPyTorch")
    res1 = transcriber.transcript(str(audio))

    assert isinstance(res1, TranscriptResult)
    assert res1.language == "zh"
    assert res1.full_text == "今天讲STM32和PyTorch。"
    assert len(res1.segments) == 1
    assert res1.segments[0].start == 0.12
    assert res1.segments[0].end == 2.45
    assert res1.raw["cached"] is False
    assert len(res1.raw["words"]) == 6
    assert res1.raw["words"][3] == [0.7, 1.2, "STM32"]

    # Temp WAV must be deleted
    assert len(wav_paths_seen) == 1
    assert not Path(wav_paths_seen[0]).exists()

    # model.generate received normalized hotwords + batch_size_s=300 + sentence_timestamp=True
    fake_model.generate.assert_called_once_with(
        input=wav_paths_seen[0],
        batch_size_s=300,
        hotword="STM32 PyTorch",
        sentence_timestamp=True,
    )

    # Verify cache file stored under <NOTE_OUTPUT_DIR>/asr_cache/
    cache_files = list((tmp_path / "note_results" / "asr_cache").glob("*.json"))
    assert len(cache_files) == 1
    cached_json = json.loads(cache_files[0].read_text(encoding="utf-8"))
    assert cached_json["language"] == "zh"
    assert cached_json["full_text"] == res1.full_text
    assert len(cached_json["segments"]) == 1
    assert len(cached_json["words"]) == 6

    # 2nd call with fresh instance + reset singleton MUST hit cache in <50ms without GPU reload!
    ft.reset_funasr_singleton()
    t0 = time.perf_counter()
    res2 = ft.FunASRTranscriber(device="cuda", hotwords="STM32 PyTorch").transcript(str(audio))
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert res2.full_text == res1.full_text
    assert res2.segments == res1.segments
    assert res2.raw["cached"] is True
    assert len(load_calls) == 1  # No model reload on cache hit!
    assert fake_model.generate.call_count == 1
    assert len(wav_paths_seen) == 1  # No FFmpeg re-run on cache hit!
    assert elapsed_ms < 50.0

    # Changing hotwords invalidates cache fingerprint -> re-runs model
    res3 = ft.FunASRTranscriber(device="cuda", hotwords="FPGA").transcript(str(audio))
    assert res3.raw["cached"] is False
    assert fake_model.generate.call_count == 2
    assert fake_model.generate.call_args.kwargs["hotword"] == "FPGA"


def test_cache_distinguishes_same_filename_and_same_second_replacements(tmp_path):
    a = tmp_path / "a" / "lesson.wav"
    b = tmp_path / "b" / "lesson.wav"
    for path in (a, b):
        path.parent.mkdir()
        path.write_bytes(b"test")
        os.utime(path, ns=(1000000000, 1000000000))
    key = ft.compute_asr_cache_path(str(a))
    assert key != ft.compute_asr_cache_path(str(b))
    os.utime(a, ns=(1000000000, 1100000000))
    assert key != ft.compute_asr_cache_path(str(a))


def test_concurrent_identical_recordings_transcribe_once_without_reencoding_pcm(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path))
    source = tmp_path / "lecture.wav"
    with wave.open(str(source), "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", ""))
        f.writeframes(b"\0\0" * 16000)
    original = source.read_bytes()
    model = MagicMock()
    engine = ft.FunASRTranscriber(device="cpu")
    monkeypatch.setattr(engine, "_get_model", lambda: model)
    convert = MagicMock()
    monkeypatch.setattr(ft, "convert_to_wav_16k_mono", convert)
    def recognize(**kwargs):
        time.sleep(0.04)
        return [{"sentence_info": [{"start": 0, "end": 800, "text": "测试"}]}]
    model.generate.side_effect = recognize
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(engine.transcript, [str(source)] * 3))
    assert [r.full_text for r in results] == ["测试"] * 3
    assert model.generate.call_count == 1
    assert model.generate.call_args.kwargs["input"] == str(source)
    convert.assert_not_called()
    assert source.read_bytes() == original


def test_concurrent_transcripts_share_singleton_and_serialize_gpu_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path / "note_results"))
    monkeypatch.setattr(
        ft,
        "get_cuda_info",
        lambda: {"cuda_available": True, "torch_installed": True, "cuda_version": "12.4", "gpu_name": "RTX 4060", "device": "cuda"},
    )
    monkeypatch.setattr(ft, "convert_to_wav_16k_mono", lambda _in, wav: (Path(wav).write_bytes(b"w"), wav)[1])

    active_gpu = 0
    max_concurrent_gpu = 0
    counter_lock = threading.Lock()
    load_count = 0

    class FakeModel:
        def generate(self, **kwargs):
            nonlocal active_gpu, max_concurrent_gpu
            with counter_lock:
                active_gpu += 1
                max_concurrent_gpu = max(max_concurrent_gpu, active_gpu)
            time.sleep(0.05)
            with counter_lock:
                active_gpu -= 1
            return [{"sentence_info": [{"start": 0, "end": 1000, "text": "并发测试", "timestamp": [[0, 500], [500, 1000]]}]}]

    def fake_load(device):
        nonlocal load_count
        time.sleep(0.02)
        load_count += 1
        return FakeModel(), device

    monkeypatch.setattr(ft, "_load_automodel", fake_load)

    files = []
    for i in range(4):
        p = tmp_path / f"clip_{i}.mp3"
        p.write_bytes(f"audio-{i}".encode())
        files.append(p)

    results = []
    errors = []

    def worker(path):
        try:
            t = ft.FunASRTranscriber(device="cuda", hotwords="测试")
            results.append(t.transcript(str(path)))
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(p,)) for p in files]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    assert not errors
    assert len(results) == 4
    assert load_count == 1  # Process-wide singleton loaded only once!
    assert max_concurrent_gpu == 1  # GPU inference strictly serialized by _INFERENCE_LOCK!


# ---- TranscriberConfigManager ----


def test_config_manager_auto_migrates_legacy_whisper_json(tmp_path):
    cfg_path = tmp_path / "transcriber.json"
    cfg_path.write_text(
        json.dumps({"transcriber_type": "fast-whisper", "whisper_model_size": "base"}),
        encoding="utf-8",
    )

    mgr = TranscriberConfigManager(filepath=str(cfg_path))
    cfg = mgr.get_config()

    assert cfg["transcriber_type"] == "funasr"
    assert cfg["hotwords"] == ""
    assert cfg["whisper_model_size"] == ""

    # Persisted file was transparently migrated on disk
    on_disk = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert on_disk == {"transcriber_type": "funasr", "hotwords": ""}

    # Same for mlx-whisper
    cfg_path.write_text(json.dumps({"transcriber_type": "mlx-whisper"}), encoding="utf-8")
    assert mgr.get_transcriber_type() == "funasr"


def test_config_manager_persists_hotwords_and_checks_readiness(tmp_path, monkeypatch):
    cfg_path = tmp_path / "transcriber.json"
    mgr = TranscriberConfigManager(filepath=str(cfg_path))

    updated = mgr.update_config("funasr", hotwords="STM32\nFPGA  PyTorch")
    assert updated["transcriber_type"] == "funasr"
    assert updated["hotwords"] == "STM32 FPGA PyTorch"

    # Updating engine without hotwords preserves existing hotwords
    updated2 = mgr.update_config("bcut")
    assert updated2["transcriber_type"] == "bcut"
    assert updated2["hotwords"] == "STM32 FPGA PyTorch"
    assert mgr.is_model_ready()["ready"] is True

    # Switch back to funasr and test readiness gate
    mgr.update_config("funasr")
    monkeypatch.setattr(ft, "is_funasr_downloaded", lambda: False)
    r_missing = mgr.is_model_ready()
    assert r_missing["ready"] is False
    assert r_missing["downloading"] is False

    dl_state.mark_downloading(ft.FUNASR_DOWNLOAD_KEY)
    r_dl = mgr.is_model_ready()
    assert r_dl["ready"] is False
    assert r_dl["downloading"] is True

    monkeypatch.setattr(ft, "is_funasr_downloaded", lambda: True)
    r_ok = mgr.is_model_ready()
    assert r_ok["ready"] is True


# ---- HTTP API Contract in routers/config.py ----


def test_config_router_http_contract(tmp_path, monkeypatch):
    cfg_mgr = TranscriberConfigManager(filepath=str(tmp_path / "transcriber.json"))
    cfg_mgr.update_config("funasr")
    ck_mgr = CookieConfigManager(filepath=str(tmp_path / "downloader.json"))
    monkeypatch.setattr(config_router, "transcriber_config_manager", cfg_mgr)
    monkeypatch.setattr(config_router, "credential_error", lambda _: "")
    monkeypatch.setattr(config_router, "cookie_manager", ck_mgr)
    monkeypatch.setattr(
        config_router,
        "get_cuda_info",
        lambda: {
            "cuda_available": True,
            "torch_installed": True,
            "cuda_version": "12.4",
            "gpu_name": "NVIDIA GeForce RTX 4060 Laptop GPU",
            "device": "cuda",
        },
    )
    monkeypatch.setattr(config_router, "is_funasr_downloaded", lambda: True)

    # AVAILABLE_TRANSCRIBER_TYPES exact contract
    assert config_router.AVAILABLE_TRANSCRIBER_TYPES == [
        {"value": "bcut", "label": "必剪（在线）"},
        {"value": "aliyun", "label": "阿里云百炼（在线）"},
        {"value": "groq", "label": "Groq（在线）"},
        {"value": "funasr", "label": "FunASR（本地）"},
    ]

    # GET /api/transcriber_config
    resp = json.loads(config_router.get_transcriber_config().body)
    assert resp["code"] == 0
    data = resp["data"]
    assert data["transcriber_type"] == "funasr"
    assert data["hotwords"] == ""
    assert data["available_types"] == config_router.AVAILABLE_TRANSCRIBER_TYPES
    assert data["cuda_available"] is True
    assert data["gpu_name"] == "NVIDIA GeForce RTX 4060 Laptop GPU"
    assert data["funasr_ready"] is True
    assert data["whisper_model_size"] == ""
    assert data["whisper_model_sizes"] == []
    assert data["mlx_whisper_available"] is False

    # POST /api/transcriber_config
    post_resp = json.loads(
        config_router.update_transcriber_config(
            config_router.TranscriberConfigRequest(
                transcriber_type="funasr",
                hotwords="拉普拉斯变换\nPyTorch",
                whisper_model_size="ignored",
            )
        ).body
    )
    assert post_resp["code"] == 0
    assert post_resp["data"]["transcriber_type"] == "funasr"
    assert post_resp["data"]["hotwords"] == "拉普拉斯变换 PyTorch"

    # GET /api/transcriber_models_status
    st_resp = json.loads(config_router.get_transcriber_models_status().body)
    assert st_resp["code"] == 0
    st_data = st_resp["data"]
    assert st_data["whisper"] == []
    assert st_data["mlx_whisper"] == []
    assert st_data["mlx_available"] is False
    assert st_data["funasr"] == {
        "model_size": "seaco-paraformer-zh",
        "downloaded": True,
        "downloading": False,
        "failed": False,
        "error": None,
        "device": "cuda",
        "gpu_name": "NVIDIA GeForce RTX 4060 Laptop GPU",
    }

    # POST /api/transcriber_download queues background download when not downloaded
    monkeypatch.setattr(config_router, "is_funasr_downloaded", lambda: False)
    bg = BackgroundTasks()
    dl_resp = json.loads(
        config_router.download_transcriber_model(
            config_router.ModelDownloadRequest(transcriber_type="funasr"),
            bg,
        ).body
    )
    assert dl_resp["code"] == 0
    assert len(bg.tasks) == 1

    # Invalid engine rejected
    bad_resp = json.loads(
        config_router.download_transcriber_model(
            config_router.ModelDownloadRequest(transcriber_type="fast-whisper"),
            BackgroundTasks(),
        ).body
    )
    assert bad_resp["code"] != 0

    # Cookie endpoints work for bilibili, douyin, xiaohongshu
    for plat in ("bilibili", "douyin", "xiaohongshu"):
        up = json.loads(
            config_router.update_cookie(
                config_router.CookieUpdateRequest(platform=plat, cookie=f"ck_{plat}=1")
            ).body
        )
        assert up["code"] == 0
        got = json.loads(config_router.get_cookie(plat).body)
        assert got["data"] == {"platform": plat, "cookie": f"ck_{plat}=1"}

    # /sys_health & /deploy_status check FunASR instead of fast-whisper
    monkeypatch.setattr(config_router, "is_funasr_downloaded", lambda: True)
    monkeypatch.setattr(config_router, "ensure_ffmpeg_or_raise", lambda: None)

    health = json.loads(asyncio.run(config_router.sys_health()).body)["data"]
    assert health["funasr_model"]["type"] == "funasr"
    assert health["funasr_model"]["downloaded"] is True
    assert "whisper_model" not in health

    deploy = json.loads(asyncio.run(config_router.deploy_status()).body)["data"]
    assert deploy["funasr"]["transcriber_type"] == "funasr"
    assert deploy["funasr"]["downloaded"] is True
    assert deploy["cuda"]["available"] is True
    assert "whisper" not in deploy


def test_parse_output_fallback_and_temp_wav_cleanup_on_error(tmp_path, monkeypatch):
    audio = tmp_path / "broken.mp3"
    audio.write_bytes(b"audio-data")
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(
        ft,
        "get_cuda_info",
        lambda: {"cuda_available": False, "torch_installed": False, "cuda_version": None, "gpu_name": None, "device": "cpu"},
    )

    wavs = []

    def fake_convert(_in, wav):
        wavs.append(wav)
        Path(wav).write_bytes(b"wav")
        return wav

    monkeypatch.setattr(ft, "convert_to_wav_16k_mono", fake_convert)

    bad_model = MagicMock()
    bad_model.generate.side_effect = RuntimeError("mock GPU crash")
    monkeypatch.setattr(ft, "_load_automodel", lambda device: (bad_model, device))

    with pytest.raises(RuntimeError, match="mock GPU crash"):
        ft.FunASRTranscriber(device="cpu").transcript(str(audio))

    # Temp WAV must be cleaned up even on exception
    assert len(wavs) == 1
    assert not Path(wavs[0]).exists()

    # Fallback parsing without sentence_info
    segs, full_text, words = ft.parse_funasr_output(
        [{"text": "短句测试", "timestamp": [[100, 300], [300, 500], [500, 700], [700, 900]]}]
    )
    assert full_text == "短句测试"
    assert len(segs) == 1
    assert segs[0].start == 0.1
    assert segs[0].end == 0.9
    assert len(words) == 4


def test_automodel_cuda_failure_gracefully_falls_back_to_cpu(tmp_path, monkeypatch):
    base = tmp_path / "funasr"
    _create_ready_model_dirs(base)
    monkeypatch.setattr(ft, "get_model_dir", lambda _sub="funasr": str(base))

    seen_devices = []

    def fake_auto_model(**kwargs):
        seen_devices.append(kwargs["device"])
        if kwargs["device"].startswith("cuda"):
            raise RuntimeError("CUDA out of memory")
        return "cpu_model_instance"

    fake_funasr_mod = types.ModuleType("funasr")
    fake_funasr_mod.AutoModel = fake_auto_model
    monkeypatch.setitem(sys.modules, "funasr", fake_funasr_mod)

    model, actual_device = ft._load_automodel("cuda:0")
    assert seen_devices == ["cuda:0", "cpu"]
    assert model == "cpu_model_instance"
    assert actual_device == "cpu"


def test_find_ffmpeg_respects_ffmpeg_bin_path(tmp_path, monkeypatch):
    bin_dir = tmp_path / "ffbin"
    bin_dir.mkdir()
    fake_exe = bin_dir / "ffmpeg.exe"
    fake_exe.write_bytes(b"exe")

    monkeypatch.setenv("FFMPEG_BIN_PATH", str(bin_dir))
    assert ft.find_ffmpeg() == str(fake_exe)

    monkeypatch.setenv("FFMPEG_BIN_PATH", str(fake_exe))
    assert ft.find_ffmpeg() == str(fake_exe)


def test_do_download_funasr_updates_dl_state_on_success_and_failure(monkeypatch):
    # Failure path
    monkeypatch.setattr(config_router, "is_funasr_downloaded", lambda: False)

    def fail_download():
        raise RuntimeError("Connection error: connecttimeout")

    monkeypatch.setattr(config_router, "download_funasr_models", fail_download)
    config_router._do_download_funasr()

    assert dl_state.get_status(ft.FUNASR_DOWNLOAD_KEY) == dl_state.FAILED
    assert "ModelScope" in (dl_state.get_error(ft.FUNASR_DOWNLOAD_KEY) or "")

    # Success path
    monkeypatch.setattr(config_router, "download_funasr_models", lambda: {"seaco_paraformer": "/ok"})
    config_router._do_download_funasr()
    assert dl_state.get_status(ft.FUNASR_DOWNLOAD_KEY) == dl_state.DONE
    assert dl_state.get_error(ft.FUNASR_DOWNLOAD_KEY) is None

