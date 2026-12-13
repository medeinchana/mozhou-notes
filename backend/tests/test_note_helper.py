import importlib.util
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "app" / "utils" / "note_helper.py"
spec = importlib.util.spec_from_file_location("note_helper", MODULE_PATH)
if spec is None or spec.loader is None:
    raise ImportError("note_helper module spec not found")
note_helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(note_helper)


class TestNoteHelper(unittest.TestCase):
    def test_hour_markers_ignore_code_and_invalid_time(self):
        code = '```python\nprint("Content-01:05:12")\n```'
        actual = note_helper.replace_content_markers(f"{code}\nContent-01:05:12 Content-02:99", "BVtest")
        self.assertEqual(actual, f"{code}\n[原片 @ 01:05:12](https://www.bilibili.com/video/BVtest?t=3912) Content-02:99")

    def test_long_course_links_keep_part_and_total_seconds(self):
        marker = "## 例题 *Content-[105:06]"
        for platform, video_id, expected in (
            ("bilibili", "BVtest_p3", "https://www.bilibili.com/video/BVtest?p=3&t=6306"),
            ("bilibili", "BVtest", "https://www.bilibili.com/video/BVtest?t=6306"),
            ("youtube", "abc123", "https://www.youtube.com/watch?v=abc123&t=6306s"),
        ):
            with self.subTest(platform=platform, video_id=video_id):
                actual = note_helper.replace_content_markers(marker, video_id, platform)
                self.assertEqual(actual, f"## 例题 [原片 @ 105:06]({expected})")

    def test_prepend_source_link_adds_header_at_top(self):
        source_url = "https://www.bilibili.com/video/BV1xx411c7mD"
        markdown = "## 标题\n\n内容"

        result = note_helper.prepend_source_link(markdown, source_url)

        self.assertTrue(result.startswith(f"> 来源链接：{source_url}\n\n"))
        self.assertIn("## 标题", result)

    def test_prepend_source_link_does_not_duplicate_when_header_exists(self):
        source_url = "https://www.youtube.com/watch?v=abc123"
        markdown = f"> 来源链接：{source_url}\n\n## 标题\n\n内容"

        result = note_helper.prepend_source_link(markdown, source_url)

        self.assertEqual(result, markdown)


if __name__ == "__main__":
    unittest.main()
