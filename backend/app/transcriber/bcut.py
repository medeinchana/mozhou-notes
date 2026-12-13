import json
import os
import threading
import time
from contextlib import nullcontext
from typing import Optional, List

import requests

from app.decorators.timeit import timeit
from app.models.transcriber_model import TranscriptSegment, TranscriptResult
from app.transcriber import online
from app.transcriber.base import Transcriber
from app.utils.logger import get_logger
from events import transcription_finished

__version__ = "0.0.3"

API_BASE_URL = "https://member.bilibili.com/x/bcut/rubick-interface"

# 申请上传
API_REQ_UPLOAD = API_BASE_URL + "/resource/create"

# 提交上传
API_COMMIT_UPLOAD = API_BASE_URL + "/resource/create/complete"

# 创建任务
API_CREATE_TASK = API_BASE_URL + "/task"

# 查询结果
API_QUERY_RESULT = API_BASE_URL + "/task/result"

logger = get_logger(__name__)

class BcutQueryBlocked(ValueError):
    pass


class BcutTaskFailed(RuntimeError):
    """The platform accepted the upload but failed to transcribe it."""


class _JobEnded(BcutTaskFailed):
    """服务已明确返回失败，重试时才可丢弃任务号。"""


class BcutTranscriber(Transcriber):
    """必剪 语音识别接口"""
    headers = {
        'User-Agent': 'Bilibili/1.0.0 (https://www.bilibili.com)',
        'Content-Type': 'application/json'
    }

    def __init__(self):
        self.session = requests.Session()
        self.task_id = None
        self.__etags = []
        # 上传、创建和查询共用会话，必须串行。音轨准备在锁外进行。
        self._lock = threading.Lock()
        self._query_blocked_until = 0.0

        self.__in_boss_key: Optional[str] = None
        self.__resource_id: Optional[str] = None
        self.__upload_id: Optional[str] = None
        self.__upload_urls: List[str] = []
        self.__per_size: Optional[int] = None
        self.__clips: Optional[int] = None

        self.__etags: List[str] = []
        self.__download_url: Optional[str] = None
        self.task_id: Optional[str] = None
        
    def _upload(self, file_path: str) -> None:
        """申请上传"""
        # 实例被 transcriber_provider 缓存复用，必须清掉上一次上传的会话状态，
        # 否则 __etags 跨上传残留，提交的 etag 数与本次分片数不符，B 站会拒绝合并
        self.__etags = []
        self.__in_boss_key = None
        self.__resource_id = None
        self.__upload_id = None
        self.__upload_urls = []
        self.__download_url = None

        size = os.path.getsize(file_path)
        if not size:
            raise ValueError("无法读取文件数据")
            
        payload = json.dumps({
            "type": 2,
            "name": "audio.mp3",
            "size": size,
            "ResourceFileType": "mp3",
            "model_id": "8",
        })

        resp = self.session.post(
            API_REQ_UPLOAD,
            data=payload,
            headers=self.headers, timeout=30,
        )
        resp.raise_for_status()
        resp = resp.json()
        if resp.get("code", 0) != 0:
            raise BcutTaskFailed("必剪未能分配上传空间。")
        resp_data = resp["data"]

        self.__in_boss_key = resp_data["in_boss_key"]
        self.__resource_id = resp_data["resource_id"]
        self.__upload_id = resp_data["upload_id"]
        self.__upload_urls = resp_data["upload_urls"]
        self.__per_size = resp_data["per_size"]
        self.__clips = len(resp_data["upload_urls"])

        if self.__per_size <= 0 or self.__clips != (size + self.__per_size - 1) // self.__per_size:
            raise BcutTaskFailed("必剪分配的分片与音轨长度不符，已停止提交。")
        with open(file_path, "rb") as audio:
            for url in self.__upload_urls:
                self.__upload_part(url, audio.read(self.__per_size))
        self.__commit_upload()

    def __upload_part(self, url: str, chunk: bytes) -> None:
        """在同一上传会话内重试分片，已成功的分片无需重传。"""
        for attempt in range(3):
            try:
                resp = self.session.put(
                    url, data=chunk, headers={"Content-Type": "application/octet-stream"},
                    timeout=(30, 120),
                )
                resp.raise_for_status()
                break
            except (requests.Timeout, requests.ConnectionError):
                if attempt == 2:
                    raise BcutTaskFailed("必剪分片上传连续失败，请检查网络。") from None
                time.sleep(2 ** attempt)
        etag = resp.headers.get("Etag", "").strip('"')
        if not etag:
            raise BcutTaskFailed("必剪未确认收到音频分片。")
        self.__etags.append(etag)

    def __commit_upload(self) -> None:
        """提交上传数据"""
        data = json.dumps({
            "InBossKey": self.__in_boss_key,
            "ResourceId": self.__resource_id,
            "Etags": ",".join(self.__etags),
            "UploadId": self.__upload_id,
            "model_id": "8",
        })
        resp = self.session.post(
            API_COMMIT_UPLOAD,
            data=data,
            headers=self.headers, timeout=30,
        )
        resp.raise_for_status()
        resp = resp.json()
        if resp.get("code") != 0:
            raise BcutTaskFailed("必剪未能合并上传的音轨。")
            
        self.__download_url = resp["data"]["download_url"]

    def _create_task(self) -> str:
        """开始创建转换任务"""
        resp = self.session.post(
            API_CREATE_TASK, json={"resource": self.__download_url, "model_id": "8"}, headers=self.headers, timeout=30,
        )
        resp.raise_for_status()
        resp = resp.json()
        if resp.get("code") != 0:
            raise BcutTaskFailed("必剪未能创建转写任务。")
            
        self.task_id = resp["data"]["task_id"]
        logger.info("必剪转写任务已创建")
        return self.task_id

    def _query_result(self) -> dict:
        """查询转换结果"""
        for delay in (8, 20, None):
            resp = self.session.get(
                API_QUERY_RESULT,
                params={"model_id": 7, "task_id": self.task_id},
                headers=self.headers,
                timeout=30,
            )
            if resp.status_code != 412:
                break
            if delay is None:
                self._query_blocked_until = time.monotonic() + 300
                raise BcutQueryBlocked("必剪拒绝查询转写结果（HTTP 412）。")
            logger.warning("必剪结果查询返回 412，%s 秒后继续查询同一任务", delay)
            time.sleep(delay)
        resp.raise_for_status()
        resp = resp.json()
        if resp.get("code") != 0:
            raise _JobEnded("必剪未能返回转写结果。")
            
        return resp["data"]

    @timeit
    def transcript(self, file_path: str, *, progress: Optional[online.TranscriptionProgress] = None) -> TranscriptResult:
        saved = progress.data if progress and progress.data.get("provider") == "bcut" else {}
        job = saved.get("job")
        if time.monotonic() < self._query_blocked_until or time.time() < saved.get("retry_after", 0):
            raise BcutQueryBlocked("必剪结果查询暂时受限（HTTP 412）。")
        # 下一节课可在当前课等待云端结果时完成转码。已有任务只查结果。
        with (nullcontext(None) if job else online.audio_files(file_path)) as parts, self._lock:
            if time.monotonic() < self._query_blocked_until:
                raise BcutQueryBlocked("必剪结果查询暂时受限（HTTP 412）。")
            self.task_id = job
            return self._transcript_locked(parts, progress)

    def _transcript_locked(self, parts, progress) -> TranscriptResult:
        try:
            if parts is not None:
                self._upload(str(parts[0][0]))
                self.task_id = self._create_task()
                if progress:
                    progress.save("bcut", job=self.task_id)
            
            # 轮询检查任务状态
            logger.info("等待转录结果...")
            task_resp = None
            max_retries = 500
            for i in range(max_retries):
                task_resp = self._query_result()
                
                if task_resp["state"] == 4:  # 完成状态
                    break
                elif task_resp["state"] == 3:  # 失败状态
                    error_msg = f"B站ASR任务失败，状态码: {task_resp['state']}"
                    logger.error(error_msg)
                    raise _JobEnded(error_msg)
                    
                # 每隔一段时间打印进度
                if i % 10 == 0:
                    logger.info(f"转录进行中... {i}/{max_retries}")
                    
                time.sleep(1)
                
            if not task_resp or task_resp["state"] != 4:
                error_msg = f"B站ASR任务未能完成，状态: {task_resp.get('state') if task_resp else 'Unknown'}"
                logger.error(error_msg)
                raise BcutTaskFailed(error_msg)
                
            # 解析结果
            logger.info("转录成功，处理结果...")
            result_json = json.loads(task_resp["result"])
            
            # 提取分段数据
            segments = []
            full_text = ""
            
            for u in result_json.get("utterances", []):
                text = u.get("transcript", "").strip()
                # B站ASR返回的时间戳是毫秒，需要转换为秒
                start_time = float(u.get("start_time", 0)) / 1000.0
                end_time = float(u.get("end_time", 0)) / 1000.0
                
                full_text += text + " "
                segments.append(TranscriptSegment(
                    start=start_time,
                    end=end_time,
                    text=text
                ))
            
            # 创建结果对象
            result = TranscriptResult(
                language=result_json.get("language", "zh"),
                full_text=full_text.strip(),
                segments=segments,
                raw=result_json
            )
            
            # 触发完成事件
            # self.on_finish(file_path, result)
            
            return result
            
        except BcutQueryBlocked:
            if progress:
                progress.save("bcut", job=self.task_id, retry_after=time.time() + 300)
            raise
        except _JobEnded:
            if progress and self.task_id:
                progress.clear()
            raise
        except (requests.Timeout, requests.ConnectionError):
            raise ConnectionError("必剪连接中断或超时。") from None
        except requests.RequestException as exc:
            status = exc.response.status_code if exc.response is not None else None
            if progress and self.task_id and status in (404, 410):
                progress.clear()
            if status in (429, 500, 502, 503, 504):
                raise ConnectionError(f"必剪暂时不可用（HTTP {status}）。") from None
            raise BcutTaskFailed("必剪请求失败，请稍后重试。") from None
        except (KeyError, TypeError, json.JSONDecodeError):
            raise BcutTaskFailed("必剪返回的转写数据格式异常。") from None

    def on_finish(self, video_path: str, result: TranscriptResult) -> None:
        """转录完成的回调"""
        logger.info(f"B站ASR转写完成: {video_path}")
        transcription_finished.send({
            "file_path": video_path,
        })
