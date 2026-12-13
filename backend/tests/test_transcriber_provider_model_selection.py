"""Transcriber provider contract tests without loading the FunASR runtime."""

import pytest

from app.transcriber import transcriber_provider as provider


class _FakeFunASR:
    def __init__(self, device="cuda", hotwords=""):
        self.device = device
        self.hotwords = hotwords


class _FakeOnline:
    pass


@pytest.fixture(autouse=True)
def _reset_provider_cache(monkeypatch):
    monkeypatch.setattr(provider, "_transcribers", {k: None for k in provider._transcribers})
    monkeypatch.setattr(provider, "_transcriber_configs", {k: None for k in provider._transcribers})
    monkeypatch.setattr(provider, "FunASRTranscriber", _FakeFunASR)
    monkeypatch.setattr(provider, "BcutTranscriber", _FakeOnline)
    monkeypatch.setattr(provider, "KuaishouTranscriber", _FakeOnline)
    monkeypatch.setattr(provider, "GroqTranscriber", _FakeOnline)


def test_transcriber_type_enum_contains_only_supported_engines():
    values = [item.value for item in provider.TranscriberType]
    assert values == ["funasr", "bcut", "kuaishou", "groq"]
    assert "fast-whisper" not in values
    assert "mlx-whisper" not in values


def test_default_and_legacy_types_route_to_funasr_and_ignore_model_size():
    default_t = provider.get_transcriber(device="cpu", hotwords="STM32")
    assert isinstance(default_t, _FakeFunASR)
    assert default_t.device == "cpu"
    assert default_t.hotwords == "STM32"

    # Legacy fast-whisper & mlx-whisper gracefully route to FunASR, ignoring model_size
    legacy_t = provider.get_transcriber(
        transcriber_type="fast-whisper",
        model_size="large-v3-turbo",
        device="cpu",
        hotwords="STM32",
    )
    assert legacy_t is default_t

    mlx_t = provider.get_transcriber(
        transcriber_type="mlx-whisper",
        model_size="base",
        device="cpu",
        hotwords="STM32",
    )
    assert mlx_t is default_t


def test_changing_hotwords_rebuilds_cached_funasr_wrapper():
    first = provider.get_transcriber("funasr", device="cpu", hotwords="PyTorch")
    same = provider.get_transcriber("funasr", device="cpu", hotwords="  PyTorch  ")
    second = provider.get_transcriber("funasr", device="cpu", hotwords="PyTorch STM32")

    assert same is first
    assert second is not first
    assert second.hotwords == "PyTorch STM32"


def test_online_engines_remain_available():
    bcut = provider.get_transcriber("bcut")
    kuaishou = provider.get_transcriber("kuaishou")
    groq = provider.get_transcriber("groq")

    assert isinstance(bcut, _FakeOnline)
    assert isinstance(kuaishou, _FakeOnline)
    assert isinstance(groq, _FakeOnline)
    assert provider.get_transcriber("bcut") is bcut
