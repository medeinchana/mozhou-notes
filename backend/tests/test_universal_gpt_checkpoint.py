import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch


def _install_stubs():
    app_mod = types.ModuleType("app")
    gpt_pkg = types.ModuleType("app.gpt")
    models_pkg = types.ModuleType("app.models")

    base_mod = types.ModuleType("app.gpt.base")

    class _GPT:
        pass

    base_mod.GPT = _GPT

    prompt_builder_mod = types.ModuleType("app.gpt.prompt_builder")

    def _generate_base_prompt(**_kwargs):
        return "prompt"

    prompt_builder_mod.generate_base_prompt = _generate_base_prompt
    prompt_builder_mod.get_style_format = lambda _style: ""

    prompt_mod = types.ModuleType("app.gpt.prompt")
    prompt_mod.BASE_PROMPT = ""
    prompt_mod.AI_SUM = ""
    prompt_mod.SCREENSHOT = ""
    prompt_mod.LINK = ""
    prompt_mod.MERGE_PROMPT = "merge"

    utils_mod = types.ModuleType("app.gpt.utils")

    def _fix_markdown(text):
        return text

    utils_mod.fix_markdown = _fix_markdown

    request_chunker_mod = types.ModuleType("app.gpt.request_chunker")

    class _RequestChunker:
        def __init__(self, *_args, **_kwargs):
            pass

        def group_texts_by_budget(self, texts, _builder, **_kwargs):
            return [texts]

    request_chunker_mod.RequestChunker = _RequestChunker

    gpt_model_mod = types.ModuleType("app.models.gpt_model")

    class _GPTSource:
        pass

    gpt_model_mod.GPTSource = _GPTSource

    transcriber_model_mod = types.ModuleType("app.models.transcriber_model")

    class _TranscriptSegment:
        def __init__(self, **kwargs):
            self.start = kwargs.get("start", 0)
            self.end = kwargs.get("end", 0)
            self.text = kwargs.get("text", "")

    transcriber_model_mod.TranscriptSegment = _TranscriptSegment

    sys.modules.setdefault("app", app_mod)
    sys.modules.setdefault("app.gpt", gpt_pkg)
    sys.modules.setdefault("app.models", models_pkg)
    sys.modules["app.gpt.base"] = base_mod
    sys.modules["app.gpt.prompt_builder"] = prompt_builder_mod
    sys.modules["app.gpt.style_prompts"] = types.SimpleNamespace(STYLE_PROMPTS={})
    sys.modules["app.gpt.prompt"] = prompt_mod
    sys.modules["app.gpt.utils"] = utils_mod
    sys.modules["app.gpt.request_chunker"] = request_chunker_mod
    sys.modules["app.models.gpt_model"] = gpt_model_mod
    sys.modules["app.models.transcriber_model"] = transcriber_model_mod


def _load_universal_gpt_class():
    _install_stubs()
    root = pathlib.Path(__file__).resolve().parents[1]
    module_path = root / "app" / "gpt" / "universal_gpt.py"
    spec = importlib.util.spec_from_file_location("universal_gpt", module_path)
    if spec is None or spec.loader is None:
        raise ImportError("universal_gpt module spec not found")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.UniversalGPT


with patch.dict(sys.modules):
    UniversalGPT = _load_universal_gpt_class()


class _FailingCompletions:
    def create(self, **_kwargs):
        raise Exception("Error code: 524 - bad_response_status_code")


class _DummyChat:
    def __init__(self):
        self.completions = _FailingCompletions()


class _DummyModels:
    @staticmethod
    def list():
        return []


class _DummyClient:
    def __init__(self):
        self.chat = _DummyChat()
        self.models = _DummyModels()


class TestUniversalGPTCheckpoint(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.gpt = UniversalGPT(_DummyClient(), model="mock-model")
        self.gpt.checkpoint_dir = Path(temp_dir.name)
        self.chunker = UniversalGPT.summarize.__globals__["RequestChunker"]

    @staticmethod
    def _completion(text):
        message = types.SimpleNamespace(content=text)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])

    def test_too_large_course_image_is_not_silently_removed(self):
        source = types.SimpleNamespace(
            segment=[], title="lecture", tags="", screenshot=False, link=False, style="skill",
            extras=None, _format=None, video_img_urls=["image"], checkpoint_key=None,
        )
        with patch.object(self.chunker, "chunk", create=True, side_effect=ValueError("single image payload exceeds max_bytes")) as chunk:
            with self.assertRaisesRegex(ValueError, "画面"):
                self.gpt.summarize(source)
        self.assertEqual(chunk.call_count, 1)

    def test_failed_merge_keeps_finished_groups_and_resumes_only_merge(self):
        gpt = self.gpt
        source = types.SimpleNamespace(
            segment=[], title="lecture", tags="", screenshot=False, link=False, style="skill",
            extras=None, _format=None, video_img_urls=[], checkpoint_key="lecture",
        )
        signature = gpt._build_source_signature(source)
        groups = [["a", "b"], ["c", "d"]]
        with patch.object(self.chunker, "group_texts_by_budget", return_value=groups), \
                patch.object(gpt, "_chat_completion_create", side_effect=[self._completion("ab"), TimeoutError()]):
            with self.assertRaises(TimeoutError):
                gpt._merge_partials(["a", "b", "c", "d"], "lecture", signature)
        saved = gpt._load_checkpoint("lecture", signature)
        self.assertEqual(saved["partials"], ["ab", "c", "d"])
        with patch.object(self.chunker, "chunk", create=True, side_effect=AssertionError("re-summarized")), \
                patch.object(gpt, "_chat_completion_create", return_value=self._completion("abcd")) as call:
            self.assertEqual(gpt.summarize(source), "abcd")
        call.assert_called_once()
        self.assertFalse(gpt._checkpoint_path("lecture").exists())

    def test_merge_without_room_for_two_parts_stops(self):
        with patch.object(self.chunker, "group_texts_by_budget", return_value=[["a"], ["b"]]), \
                patch.object(self.gpt, "_chat_completion_create", side_effect=AssertionError("unbounded merge")):
            with self.assertRaisesRegex(ValueError, "合并"):
                self.gpt._merge_partials(["a", "b"], None, None)

    def test_empty_model_response_keeps_merge_checkpoint(self):
        for response in (types.SimpleNamespace(choices=[]), self._completion(None), self._completion(" ")):
            with self.subTest(response=response), patch.object(self.gpt, "_chat_completion_create", return_value=response):
                with self.assertRaisesRegex(RuntimeError, "模型"):
                    self.gpt._merge_partials(["a", "b"], "empty", "sig")
                self.assertEqual(self.gpt._load_checkpoint("empty", "sig")["partials"], ["a", "b"])

    def test_merge_524_error_persists_checkpoint(self):
        original_attempts = os.environ.get("OPENAI_RETRY_ATTEMPTS")
        os.environ["OPENAI_RETRY_ATTEMPTS"] = "1"
        gpt = UniversalGPT(_DummyClient(), model="mock-model")
        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                gpt.checkpoint_dir = Path(tmp_dir)

                with self.assertRaises(Exception):
                    gpt._merge_partials(["part-a", "part-b"], "task-1", "sig-1")

                checkpoint_path = gpt._checkpoint_path("task-1")
                self.assertTrue(checkpoint_path.exists())
                payload = json.loads(checkpoint_path.read_text(encoding="utf-8"))
                self.assertEqual(payload["phase"], "merge")
                self.assertEqual(payload["partials"], ["part-a", "part-b"])
        finally:
            if original_attempts is None:
                os.environ.pop("OPENAI_RETRY_ATTEMPTS", None)
            else:
                os.environ["OPENAI_RETRY_ATTEMPTS"] = original_attempts


if __name__ == "__main__":
    unittest.main()
