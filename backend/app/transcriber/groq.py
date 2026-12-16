"""墨舟笔记 Groq Whisper 云端语音转写引擎（分段 SHA-256 断点续传与时间轴对齐）。"""
from __future__ import annotations

import hashlib
import os
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx

from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.services.task_recovery import NoSpeechError
from app.transcriber import online
from app.transcriber.base import Transcriber

_DEFAULT_GROQ_MODEL = "whisper-large-v3-turbo"


def _sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _extract_offset_segments(payload: dict[str, Any], offset_sec: float) -> list[TranscriptSegment]:
    extracted: list[TranscriptSegment] = []
    for raw_item in payload["segments"]:
        text = str(raw_item["text"]).strip()
        if not text:
            continue
        extracted.append(
            TranscriptSegment(
                start=offset_sec + float(raw_item["start"]),
                end=offset_sec + float(raw_item["end"]),
                text=text,
            )
        )
    if not extracted and str(payload.get("text") or "").strip():
        raise ValueError("Groq 返回了文本但缺失分段时间戳")
    return extracted


class GroqTranscriber(Transcriber):
    """调用 Groq `/audio/transcriptions` 接口执行长音频自动切片与断点恢复转写。"""

    def transcript(
        self,
        file_path: str,
        *,
        progress: online.TranscriptionProgress | None = None,
    ) -> TranscriptResult:
        api_key, base_url = online.credentials("groq")
        model_name = os.getenv("GROQ_TRANSCRIBER_MODEL", "").strip() or _DEFAULT_GROQ_MODEL

        checkpoint = progress.data if (progress and progress.data.get("provider") == "groq") else {}
        saved_chunks: list[dict[str, Any]] = list(checkpoint.get("completed") or [])

        all_segments: list[TranscriptSegment] = []
        detected_lang: str | None = None

        with online.audio_files(file_path, split=True) as slices, online.client() as http_client:
            total_slices = len(slices)
            if checkpoint and (
                checkpoint.get("model") != model_name or checkpoint.get("count") != total_slices
            ):
                raise RuntimeError("Groq 模型或分段数量已变化，请核对已有用量后新建任务。")

            track_checkpoints = bool(progress and total_slices > 1)
            for idx, (slice_path, offset_sec) in enumerate(slices, start=1):
                stage_label = f"Groq 转写（{idx}/{total_slices}）"
                try:
                    digest = _sha256_file(slice_path) if track_checkpoints else ""
                    if track_checkpoints and idx <= len(saved_chunks):
                        cached = saved_chunks[idx - 1]
                        if cached["offset"] != offset_sec or cached["checksum"] != digest:
                            raise RuntimeError("Groq 已完成分段与当前音轨不匹配，已停止重复提交。")
                        detected_lang = detected_lang or cached.get("language")
                        all_segments.extend(TranscriptSegment(**seg) for seg in cached["segments"])
                        continue

                    with slice_path.open("rb") as audio_fp:
                        resp = http_client.post(
                            f"{base_url}/audio/transcriptions",
                            headers={"Authorization": f"Bearer {api_key}"},
                            data={"model": model_name, "response_format": "verbose_json"},
                            files={"file": ("audio.mp3", audio_fp, "audio/mpeg")},
                        )
                    online.check_response(resp, stage_label)
                    payload = resp.json()

                    detected_lang = detected_lang or payload.get("language")
                    slice_segments = _extract_offset_segments(payload, offset_sec)
                    all_segments.extend(slice_segments)

                    if track_checkpoints and progress is not None:
                        saved_chunks.append(
                            {
                                "offset": offset_sec,
                                "checksum": digest,
                                "language": detected_lang,
                                "segments": [asdict(seg) for seg in slice_segments],
                            }
                        )
                        progress.save(
                            "groq",
                            model=model_name,
                            count=total_slices,
                            completed=saved_chunks,
                        )
                except httpx.HTTPError:
                    raise RuntimeError(f"Groq 转写连接中断（{idx}/{total_slices}），未重复提交。") from None
                except (KeyError, TypeError, ValueError):
                    raise RuntimeError(f"Groq 未返回有效的分段字幕（{idx}/{total_slices}）。") from None

        if not all_segments:
            raise NoSpeechError("Groq 未识别到有效语音。")

        return TranscriptResult(
            language=detected_lang,
            full_text=" ".join(seg.text for seg in all_segments),
            segments=all_segments,
            raw={"engine": "groq", "model": model_name},
        )


__all__ = ["GroqTranscriber"]
