"""Unit tests for app.transcriber.model_download_state（模型下载状态 + 失败原因跟踪）。"""
import unittest

from app.transcriber import model_download_state as ds


class TestDownloadState(unittest.TestCase):
    def setUp(self):
        # 模块级单例，测试间互相隔离
        ds._status.clear()
        ds._errors.clear()

    def test_unknown_key_defaults(self):
        row = ds.status_row("seaco-paraformer-zh", downloaded=False, key="funasr")
        self.assertEqual(
            row,
            {
                "model_size": "seaco-paraformer-zh",
                "downloaded": False,
                "downloading": False,
                "failed": False,
            },
        )
        self.assertNotIn("error", row)
        self.assertFalse(ds.is_downloading("funasr"))

    def test_downloading(self):
        ds.mark_downloading("funasr")
        self.assertTrue(ds.is_downloading("funasr"))
        row = ds.status_row("seaco-paraformer-zh", downloaded=False, key="funasr")
        self.assertTrue(row["downloading"])
        self.assertFalse(row["failed"])

    def test_failed_surfaces_error(self):
        ds.mark_failed("funasr", "ModelScope Connection Timeout")
        row = ds.status_row("seaco-paraformer-zh", downloaded=False, key="funasr")
        self.assertTrue(row["failed"])
        self.assertFalse(row["downloading"])
        self.assertEqual(row["error"], "ModelScope Connection Timeout")
        self.assertEqual(ds.get_error("funasr"), "ModelScope Connection Timeout")

    def test_failed_without_message_has_no_error_field(self):
        ds.mark_failed("funasr")
        row = ds.status_row("seaco-paraformer-zh", downloaded=False, key="funasr")
        self.assertTrue(row["failed"])
        self.assertNotIn("error", row)

    def test_downloaded_overrides_failed(self):
        # 先失败后又下好：downloaded=True 时不应再回传 failed/error
        ds.mark_failed("funasr", "boom")
        row = ds.status_row("seaco-paraformer-zh", downloaded=True, key="funasr")
        self.assertFalse(row["failed"])
        self.assertTrue(row["downloaded"])
        self.assertNotIn("error", row)

    def test_mark_done_clears_error(self):
        ds.mark_failed("funasr", "boom")
        ds.mark_done("funasr")
        self.assertIsNone(ds.get_error("funasr"))
        row = ds.status_row("seaco-paraformer-zh", downloaded=True, key="funasr")
        self.assertFalse(row["failed"])

    def test_redownload_clears_previous_error(self):
        ds.mark_failed("funasr", "boom")
        ds.mark_downloading("funasr")  # 重新开始下载
        self.assertIsNone(ds.get_error("funasr"))
        row = ds.status_row("seaco-paraformer-zh", downloaded=False, key="funasr")
        self.assertTrue(row["downloading"])
        self.assertFalse(row["failed"])
        self.assertNotIn("error", row)

    def test_distinct_keys_are_independent(self):
        ds.mark_failed("funasr", "network err")
        ds.mark_downloading("other-model")
        funasr_row = ds.status_row("seaco-paraformer-zh", downloaded=False, key="funasr")
        other_row = ds.status_row("other-model", downloaded=False)
        self.assertTrue(funasr_row["failed"])
        self.assertEqual(funasr_row["error"], "network err")
        self.assertTrue(other_row["downloading"])
        self.assertFalse(other_row["failed"])


if __name__ == "__main__":
    unittest.main()
