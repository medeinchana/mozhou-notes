from typing import List, Tuple

from app.utils.note_helper import time_markers


def extract_screenshot_timestamps(markdown: str) -> List[Tuple[str, int]]:
    return [(match[0], seconds) for match, seconds in time_markers(markdown, "Screenshot")]
