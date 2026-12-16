"""墨舟笔记必剪（Bcut）云端语音识别转写引擎（单次上传上下文隔离 + 连接池复用）。"""
from __future__ import annotations

import json
import os
import threading
import time
from contextlib import nullcontext
from typing import Any

import requests
from requests.adapters import HTTPAdapter

from app.decorators.timeit import timeit
from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.transcriber import online
from app.transcriber.base import Transcriber
from app.utils.logger import get_logger
from events import transcription_finished

logger = get_logger(__name__)

API_BASE_URL = "https://member.bilibili.com/x/bcut/rubick-interface"
API_REQ_UPLOAD = f"{API_BASE_URL}/resource/create"
API_COMMIT_UPLOAD = f"{API_BASE_URL}/resource/create/complete"
API_CREATE_TASK = f"{API_BASE_URL}/task"
API_QUERY_RESULT = f"{API_BASE_URL}/task/result"

_BCUT_MODEL_ID = "8"
_BCUT_QUERY_MODEL_ID = 7
_MAX_POLL_ROUNDS = 500
_PART_MAX_ATTEMPTS = 3
_HTTP_412_BACKOFFS: tuple[int | None, ...] = (8, 20, None)
_COOLDOWN_SECONDS = 300


class BcutQueryBlocked(ValueError):
    """必剪轮询接口触发风控限流（HTTP 412），需进入冷却窗口后凭原任务号续查。"""


class BcutTaskFailed(RuntimeError):
    """必剪云端接受请求后转写失败或返回异常载荷。"""


class _TerminalBcutFailure(BcutTaskFailed):
    """云端已明确宣告任务终态失败，允许安全清理本地断点任务号。"""


class _BcutUploadTicket:
    """单次音轨分片上传的局部上下文，彻底杜绝实例复用时的跨任务 ETag 串扰。"""

    __slots__ = (
        "download_url",
        "etags",
        "in_boss_key",
        "per_size",
        "resource_id",
        "upload_id",
        "upload_urls",
    )

    def __init__(
        self,
        *,
        in_boss_key: str,
        resource_id: str,
        upload_id: str,
        upload_urls: list[str],
        per_size: int,
    ) -> None:
        self.in_boss_key = in_boss_key
        self.resource_id = resource_id
        self.upload_id = upload_id
        self.upload_urls = upload_urls
        self.per_size = per_size
        self.etags: list[str] = []
        self.download_url: str | None = None


def _build_bcut_session() -> requests.Session:
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=4, pool_maxsize=8)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _decode_utterances(raw_result_str: str) -> TranscriptResult:
    payload = json.loads(raw_result_str)
    segments: list[TranscriptSegment] = []
    texts: list[str] = []

    for item in payload.get("utterances") or []:
        line = str(item.get("transcript") or "").strip()
        start_sec = float(item.get("start_time", 0)) / 1000.0
        end_sec = float(item.get("end_time", 0)) / 1000.0
        if line:
            texts.append(line)
        segments.append(TranscriptSegment(start=start_sec, end=end_sec, text=line))

    return TranscriptResult(
        language=str(payload.get("language") or "zh"),
        full_text=" ".join(texts).strip(),
        segments=segments,
        raw=payload,
    )


class BcutTranscriber(Transcriber):
    """基于必剪开放 ASR 协议的云端转写器（支持断点任务号续查与分片独立重试）。"""

    headers: dict[str, str] = {
        "User-Agent": "Bilibili/1.0.0 (https://www.bilibili.com)",
        "Content-Type": "application/json",
    }

    def __init__(self) -> None:
        self.session: requests.Session = _build_bcut_session()
        self.task_id: str | None = None
        self._latest_download_url: str | None = None
        self._lock = threading.Lock()
        self._query_blocked_until: float = 0.0

    def _allocate_upload_ticket(self, file_size: int) -> _BcutUploadTicket:
        req_body = json.dumps(
            {
                "type": 2,
                "name": "audio.mp3",
                "size": file_size,
                "ResourceFileType": "mp3",
                "model_id": _BCUT_MODEL_ID,
            }
        )
        resp = self.session.post(
            API_REQ_UPLOAD,
            data=req_body,
            headers=self.headers,
            timeout=30,
        )
        resp.raise_for_status()
        envelope = resp.json()
        if envelope.get("code", 0) != 0:
            raise BcutTaskFailed("必剪未能分配上传空间。")

        data = envelope["data"]
        urls = list(data["upload_urls"])
        per_size = int(data["per_size"])
        expected_parts = (file_size + per_size - 1) // per_size if per_size > 0 else -1
        if per_size <= 0 or len(urls) != expected_parts:
            raise BcutTaskFailed("必剪分配的分片数量与音轨字节长度不一致，已中止上传。")

        return _BcutUploadTicket(
            in_boss_key=str(data["in_boss_key"]),
            resource_id=str(data["resource_id"]),
            upload_id=str(data["upload_id"]),
            upload_urls=urls,
            per_size=per_size,
        )

    def _put_single_slice(self, target_url: str, payload: bytes) -> str:
        """仅针对当前失败分片执行指数退避重试，已完成分片不重复上传。"""
        resp: requests.Response | None = None
        for attempt in range(_PART_MAX_ATTEMPTS):
            try:
                resp = self.session.put(
                    target_url,
                    data=payload,
                    headers={"Content-Type": "application/octet-stream"},
                    timeout=(30, 120),
                )
                resp.raise_for_status()
                break
            except (requests.Timeout, requests.ConnectionError):
                if attempt + 1 >= _PART_MAX_ATTEMPTS:
                    raise BcutTaskFailed("必剪音频分片上传连续超时，请检查网络连接。") from None
                time.sleep(2**attempt)

        assert resp is not None
        etag = (resp.headers.get("Etag") or "").strip('"')
        if not etag:
            raise BcutTaskFailed("必剪分片存储未返回有效 ETag 校验值。")
        return etag

    def _finalize_ticket(self, ticket: _BcutUploadTicket) -> str:
        commit_body = json.dumps(
            {
                "InBossKey": ticket.in_boss_key,
                "ResourceId": ticket.resource_id,
                "Etags": ",".join(ticket.etags),
                "UploadId": ticket.upload_id,
                "model_id": _BCUT_MODEL_ID,
            }
        )
        resp = self.session.post(
            API_COMMIT_UPLOAD,
            data=commit_body,
            headers=self.headers,
            timeout=30,
        )
        resp.raise_for_status()
        envelope = resp.json()
        if envelope.get("code") != 0:
            raise BcutTaskFailed("必剪未能合并已上传的音频分片。")

        download_url = str(envelope["data"]["download_url"])
        ticket.download_url = download_url
        return download_url

    def _upload(self, file_path: str) -> str:
        """为本次音轨创建独立上传票据，顺序上传所有分片并提交合并。"""
        self._latest_download_url = None
        total_bytes = os.path.getsize(file_path)
        if total_bytes <= 0:
            raise ValueError("音频文件为空，无法提交必剪转写。")

        ticket = self._allocate_upload_ticket(total_bytes)
        with open(file_path, "rb") as audio_fp:
            for slice_url in ticket.upload_urls:
                chunk = audio_fp.read(ticket.per_size)
                ticket.etags.append(self._put_single_slice(slice_url, chunk))

        resource_url = self._finalize_ticket(ticket)
        self._latest_download_url = resource_url
        return resource_url

    def _create_task(self, resource_url: str | None = None) -> str:
        """向必剪提交云端识别任务并记录任务号。"""
        target_resource = resource_url or self._latest_download_url
        resp = self.session.post(
            API_CREATE_TASK,
            json={"resource": target_resource, "model_id": _BCUT_MODEL_ID},
            headers=self.headers,
            timeout=30,
        )
        resp.raise_for_status()
        envelope = resp.json()
        if envelope.get("code") != 0:
            raise BcutTaskFailed("必剪未能创建云端转写任务。")

        created_id = str(envelope["data"]["task_id"])
        self.task_id = created_id
        logger.info("必剪云端转写任务已创建: task_id=%s", created_id)
        return created_id

    def _query_result(self) -> dict[str, Any]:
        """轮询当前必剪任务状态，遇到 HTTP 412 时温和退避后继续续查同一任务。"""
        resp: requests.Response | None = None
        for wait_sec in _HTTP_412_BACKOFFS:
            resp = self.session.get(
                API_QUERY_RESULT,
                params={"model_id": _BCUT_QUERY_MODEL_ID, "task_id": self.task_id},
                headers=self.headers,
                timeout=30,
            )
            if resp.status_code != 412:
                break
            if wait_sec is None:
                self._query_blocked_until = time.monotonic() + _COOLDOWN_SECONDS
                raise BcutQueryBlocked("必剪拒绝查询转写结果（HTTP 412）。")
            logger.warning("必剪结果查询触发 412 限流，%s 秒后继续查询同一任务", wait_sec)
            time.sleep(wait_sec)

        assert resp is not None
        resp.raise_for_status()
        envelope = resp.json()
        if envelope.get("code") != 0:
            raise _TerminalBcutFailure("必剪未能返回有效转写结果。")
        return envelope["data"]

    @timeit
    def transcript(
        self,
        file_path: str,
        *,
        progress: online.TranscriptionProgress | None = None,
    ) -> TranscriptResult:
        checkpoint = progress.data if (progress and progress.data.get("provider") == "bcut") else {}
        resumed_job = checkpoint.get("job")

        if (
            time.monotonic() < self._query_blocked_until
            or time.time() < float(checkpoint.get("retry_after", 0))
        ):
            raise BcutQueryBlocked("必剪结果查询暂时受限（HTTP 412）。")

        # 音轨转码在会话互斥锁之外执行，使相邻任务可在前序任务等待云端轮询时并行完成本地转码
        prep_ctx = nullcontext(None) if resumed_job else online.audio_files(file_path)
        with prep_ctx as audio_parts, self._lock:
            if time.monotonic() < self._query_blocked_until:
                raise BcutQueryBlocked("必剪结果查询暂时受限（HTTP 412）。")
            self.task_id = resumed_job
            return self._execute_session_locked(audio_parts, progress)

    def _execute_session_locked(
        self,
        audio_parts: Any,
        progress: online.TranscriptionProgress | None,
    ) -> TranscriptResult:
        try:
            if audio_parts is not None:
                self._upload(str(audio_parts[0][0]))
                self.task_id = self._create_task()
                if progress:
                    progress.save("bcut", job=self.task_id)

            logger.info("正在轮询必剪云端转写进度 (task_id=%s)...", self.task_id)
            latest_state: dict[str, Any] | None = None
            for poll_idx in range(_MAX_POLL_ROUNDS):
                latest_state = self._query_result()
                state_code = latest_state.get("state")
                if state_code == 4:
                    break
                if state_code == 3:
                    msg = f"必剪云端任务执行失败（state={state_code}）"
                    logger.error(msg)
                    raise _TerminalBcutFailure(msg)
                if poll_idx % 10 == 0:
                    logger.info("必剪云端转写进行中... (%d/%d)", poll_idx, _MAX_POLL_ROUNDS)
                time.sleep(1)

            if not latest_state or latest_state.get("state") != 4:
                final_code = latest_state.get("state") if latest_state else "Unknown"
                msg = f"必剪云端任务在轮询窗口内未完成（state={final_code}）"
                logger.error(msg)
                raise BcutTaskFailed(msg)

            logger.info("必剪云端转写完成，正在解析字幕分段...")
            return _decode_utterances(str(latest_state["result"]))

        except BcutQueryBlocked:
            if progress:
                progress.save("bcut", job=self.task_id, retry_after=time.time() + _COOLDOWN_SECONDS)
            raise
        except _TerminalBcutFailure:
            if progress and self.task_id:
                progress.clear()
            raise
        except (requests.Timeout, requests.ConnectionError):
            raise ConnectionError("必剪云端连接中断或请求超时。") from None
        except requests.RequestException as exc:
            http_code = exc.response.status_code if exc.response is not None else None
            if progress and self.task_id and http_code in (404, 410):
                progress.clear()
            if http_code in (429, 500, 502, 503, 504):
                raise ConnectionError(f"必剪服务暂时不可用（HTTP {http_code}）。") from None
            raise BcutTaskFailed("必剪接口请求失败，请稍后重试。") from None
        except (KeyError, TypeError, json.JSONDecodeError):
            raise BcutTaskFailed("必剪返回的转写结果结构异常。") from None

    def on_finish(self, video_path: str, result: TranscriptResult) -> None:
        _ = result
        logger.info("必剪转写任务后置清理触发: %s", video_path)
        transcription_finished.send({"file_path": video_path})


__all__ = [
    "API_BASE_URL",
    "API_COMMIT_UPLOAD",
    "API_CREATE_TASK",
    "API_QUERY_RESULT",
    "API_REQ_UPLOAD",
    "BcutQueryBlocked",
    "BcutTaskFailed",
    "BcutTranscriber",
]
