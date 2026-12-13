"""Isolated config-forwarding tests for FunASRTranscriber and hotwords."""

import os
import pathlib
import subprocess
import sys
import textwrap


ROOT = pathlib.Path(__file__).resolve().parents[1]


def _run_isolated(script: str) -> None:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(ROOT), env.get("PYTHONPATH")])
    )
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_note_generator_forwards_funasr_type_cleanly():
    _run_isolated(
        """
        from app.services import note as note_service

        calls = []

        def fake_get_transcriber(**kwargs):
            calls.append(kwargs)
            return object()

        note_service.get_transcriber = fake_get_transcriber

        generator = note_service.NoteGenerator.__new__(note_service.NoteGenerator)
        generator.transcriber_type = "funasr"
        generator.model_size = ""

        generator._init_transcriber()

        assert calls == [
            {
                "transcriber_type": "funasr",
                "model_size": "",
            }
        ]
        """
    )


def test_funasr_hotwords_read_from_config_manager_when_omitted(tmp_path):
    cfg_file = tmp_path / "transcriber.json"
    _run_isolated(
        f"""
        from app.services.transcriber_config_manager import TranscriberConfigManager
        from app.transcriber import transcriber_provider as provider

        cfg_path = {str(cfg_file)!r}
        mgr = TranscriberConfigManager(filepath=cfg_path)
        mgr.update_config("funasr", hotwords="STM32\\nPID 拉普拉斯变换")

        class FakeFunASR:
            def __init__(self, device="cuda", hotwords=""):
                self.device = device
                self.hotwords = hotwords

        provider._transcribers = {{key: None for key in provider._transcribers}}
        provider._transcriber_configs = {{key: None for key in provider._transcribers}}
        provider.FunASRTranscriber = FakeFunASR
        provider._load_configured_hotwords = lambda: TranscriberConfigManager(filepath=cfg_path).get_hotwords()

        t_from_cfg = provider.get_transcriber(transcriber_type="funasr", model_size="ignored", device="cpu")
        assert t_from_cfg.hotwords == "STM32 PID 拉普拉斯变换"

        # Explicit hotwords overrides persisted config
        t_explicit = provider.get_transcriber(transcriber_type="funasr", device="cpu", hotwords="PyTorch")
        assert t_explicit.hotwords == "PyTorch"
        assert t_explicit is not t_from_cfg

        # Explicit empty string overrides persisted config
        t_empty = provider.get_transcriber(transcriber_type="funasr", device="cpu", hotwords="")
        assert t_empty.hotwords == ""
        assert t_empty is not t_explicit
        """
    )
