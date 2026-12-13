import hashlib
import os
from dataclasses import asdict

import httpx

from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.services.task_recovery import NoSpeechError
from app.transcriber import online
from app.transcriber.base import Transcriber


class GroqTranscriber(Transcriber):
    def transcript(self, file_path: str, *, progress: online.TranscriptionProgress | None = None) -> TranscriptResult:
        token, base = online.credentials("groq")
        model = os.getenv("GROQ_TRANSCRIBER_MODEL", "").strip() or "whisper-large-v3-turbo"
        segments = []
        language = None
        saved = progress.data if progress and progress.data.get("provider") == "groq" else {}
        completed = saved.get("completed", [])
        with online.audio_files(file_path, split=True) as parts, online.client() as client:
            if saved and (saved.get("model") != model or saved.get("count") != len(parts)):
                raise RuntimeError("Groq 模型或分段已变化，请核对已有用量后新建任务。")
            for index, (path, offset) in enumerate(parts, 1):
                try:
                    if progress and len(parts) > 1:
                        with path.open("rb") as stream:
                            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
                        if index <= len(completed):
                            previous = completed[index - 1]
                            if previous["offset"] != offset or previous["checksum"] != checksum:
                                raise RuntimeError("Groq 已完成分段与当前音轨不匹配，已停止重复提交。")
                            language = language or previous["language"]
                            segments.extend(TranscriptSegment(**s) for s in previous["segments"])
                            continue
                    with path.open("rb") as audio:
                        response = client.post(
                            f"{base}/audio/transcriptions",
                            headers={"Authorization": f"Bearer {token}"},
                            data={"model": model, "response_format": "verbose_json"},
                            files={"file": ("audio.mp3", audio, "audio/mpeg")},
                        )
                    online.check_response(response, f"Groq 转写（{index}/{len(parts)}）")
                    result = response.json()
                    language = language or result.get("language")
                    previous_count = len(segments)
                    for item in result["segments"]:
                        text = item["text"].strip()
                        if text:
                            segments.append(TranscriptSegment(offset + item["start"], offset + item["end"], text))
                    if len(segments) == previous_count and (result.get("text") or "").strip():
                        raise ValueError("missing timestamps")
                    if progress and len(parts) > 1:
                        completed.append({"offset": offset, "checksum": checksum, "language": language,
                                          "segments": [asdict(s) for s in segments[previous_count:]]})
                        progress.save("groq", model=model, count=len(parts), completed=completed)
                except httpx.HTTPError:
                    raise RuntimeError(f"Groq 转写连接中断（{index}/{len(parts)}），未重复提交。") from None
                except (KeyError, TypeError, ValueError):
                    raise RuntimeError(f"Groq 未返回有效的分段字幕（{index}/{len(parts)}）。") from None
        if not segments:
            raise NoSpeechError("Groq 未识别到有效语音。")
        return TranscriptResult(language, " ".join(s.text for s in segments), segments,
                                raw={"engine": "groq", "model": model})
