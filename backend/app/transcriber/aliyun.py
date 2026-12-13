"""阿里云百炼北京地域，Paraformer-v2 录音文件识别。"""
import re
import time
from urllib.parse import urlsplit

import httpx

from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.services.task_recovery import NoSpeechError
from app.transcriber import online
from app.transcriber.base import Transcriber

MODEL = "paraformer-v2"


class _TaskEnded(RuntimeError):
    """已确认失败或过期，此任务不再可查询。"""


def _oss_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not re.fullmatch(r"[a-z0-9-]+\.oss-cn-beijing\.aliyuncs\.com", parsed.netloc):
        raise RuntimeError("阿里云返回了无法验证的临时存储地址。")
    return url


def _upload(client, headers, audio) -> str:
    response = client.get(
        "https://dashscope.aliyuncs.com/api/v1/uploads", headers=headers,
        params={"action": "getPolicy", "model": MODEL},
    )
    online.check_response(response, "阿里云上传凭证")
    policy = response.json()["data"]
    key = policy["upload_dir"].rstrip("/") + "/audio.mp3"
    fields = {
        "OSSAccessKeyId": policy["oss_access_key_id"],
        "Signature": policy["signature"], "policy": policy["policy"], "key": key,
        "x-oss-object-acl": "private", "x-oss-forbid-overwrite": "true",
        "success_action_status": "200",
    }
    with audio.open("rb") as stream:
        response = client.post(_oss_url(policy["upload_host"]), data=fields,
                               files={"file": ("audio.mp3", stream, "audio/mpeg")})
    online.check_response(response, "阿里云临时存储")
    return "oss://" + key


def _read_task(client, base, headers, task_id):
    deadline = time.monotonic() + 3600
    while time.monotonic() < deadline:
        try:
            response = client.get(f"{base}/tasks/{task_id}", headers=headers, timeout=30)
        except httpx.TransportError:
            time.sleep(5)
            continue
        if response.status_code in (429, 500, 502, 503, 504):
            time.sleep(5)
            continue
        if response.status_code in (404, 410):
            raise _TaskEnded("阿里云转写任务已失效，请先核对用量再重试。")
        online.check_response(response, "阿里云转写查询")
        output = response.json()["output"]
        if output["task_status"] in ("PENDING", "RUNNING"):
            time.sleep(3)
            continue
        results = output.get("results") or []
        if output["task_status"] != "SUCCEEDED" or not results or results[0].get("subtask_status") != "SUCCEEDED":
            raise _TaskEnded("阿里云未能完成音轨转写，请检查服务额度与文件格式。")
        result = client.get(_oss_url(results[0]["transcription_url"]))
        online.check_response(result, "阿里云字幕下载")
        return result.json()["transcripts"]
    raise TimeoutError("阿里云转写等待超时，未重复提交。请在百炼控制台确认任务状态。")


class AliyunTranscriber(Transcriber):
    def transcript(self, file_path: str, *, progress: online.TranscriptionProgress | None = None) -> TranscriptResult:
        token, base = online.credentials("aliyun")
        headers = {"Authorization": f"Bearer {token}"}
        saved = progress.data if progress and progress.data.get("provider") == "aliyun" else {}
        job = saved.get("job")
        if job and (saved.get("model") != MODEL or saved.get("base") != base or not re.fullmatch(r"[\w-]+", str(job))):
            raise RuntimeError("原转写任务与当前百炼服务不匹配，请核对服务地址及任务状态。")
        try:
            with online.client() as client:
                if not job:
                    with online.audio_files(file_path) as parts:
                        url = _upload(client, headers, parts[0][0])
                    response = client.post(
                        f"{base}/services/audio/asr/transcription",
                        headers={**headers, "X-DashScope-Async": "enable", "X-DashScope-OssResourceResolve": "enable"},
                        json={"model": MODEL, "input": {"file_urls": [url]}, "parameters": {"channel_id": [0]}},
                    )
                    online.check_response(response, "阿里云转写")
                    job = response.json()["output"]["task_id"]
                    if progress:
                        progress.save("aliyun", job=job, model=MODEL, base=base)
                tracks = _read_task(client, base, headers, job)
            segments = [
                TranscriptSegment(s["begin_time"] / 1000, s["end_time"] / 1000, s["text"].strip())
                for track in tracks for s in track["sentences"] if s["text"].strip()
            ]
        except _TaskEnded:
            if progress:
                progress.clear()
            raise
        except NoSpeechError:
            raise
        except httpx.HTTPError:
            raise RuntimeError("阿里云转写连接中断，未重复提交。请先在百炼控制台确认任务状态。") from None
        except (KeyError, TypeError, ValueError):
            raise RuntimeError("阿里云返回的转写数据格式异常。") from None
        return TranscriptResult(None, "".join(s.text for s in segments), segments,
                                raw={"engine": "aliyun", "model": MODEL})
