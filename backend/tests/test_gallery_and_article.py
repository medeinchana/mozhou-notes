"""多平台无水印图文/公众号长文抓取与多模态 AI 图文分析全链路单元测试。"""
from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
import pytest
from yt_dlp.utils import DownloadError

from app.downloaders import douyin_downloader as dy_mod
from app.downloaders import gallery_extractor as gx
from app.downloaders import universal_downloader as univ_mod
from app.routers import note as note_router_mod
from app.services import agent_workflow as aw_mod
from app.services import note as note_svc_mod
from app.services import obsidian_service as obs_mod
from app.services import visual_analysis as va_mod
from app.services import visual_scout as vs_mod
from app.utils import link_router as lr


def _make_jpeg_bytes(color=(36, 98, 74), size=(640, 480), text="CARD") -> bytes:
    im = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(im)
    for y in range(40, size[1] - 40, 28):
        draw.rectangle([40, y, size[0] - 40, y + 10], fill=(245, 242, 232))
    draw.text((56, 18), text, fill=(255, 230, 120))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _make_png_bytes(color=(40, 72, 120), size=(400, 300)) -> bytes:
    im = Image.new("RGB", size, color)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


# ======================================================================
# 1. Magic-Bytes 识别、小红书原图还原、抖音无水印优选与 HEIC->JPEG 回退
# ======================================================================


class TestGalleryExtractorPrimitives:
    def test_magic_bytes_and_stems(self):
        assert gx.gallery_stem(0, 9) == "01"
        assert gx.gallery_stem(9, 12) == "10"
        assert gx.gallery_stem(4, 120) == "005"

        assert gx.detect_image_ext(b"\xff\xd8\xff\xe0\x00\x10JFIF") == "jpg"
        assert gx.detect_image_ext(b"\x89PNG\r\n\x1a\n") == "png"
        assert gx.detect_image_ext(b"GIF89a\x01\x00") == "gif"
        assert gx.detect_image_ext(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "webp"
        assert gx.detect_image_ext(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00heicmif1") == "heic"
        assert gx.detect_image_ext(b"\x00\x00\x00\x1cftypmif1\x00\x00\x00\x00mif1avifmiaf") == "avif"
        assert gx.detect_image_ext(b"<html><body>Error</body></html>") is None

        assert gx.detect_video_ext(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom") == "mp4"
        assert gx.detect_video_ext(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00heicmif1") is None

    def test_xhs_original_url_and_state_gallery(self):
        assert (
            gx.xhs_original_image_url(
                "http://sns-webpic-qc.xhscdn.com/202611281200/0123abcd/1040g2sg31abc!nd_dft_wlteh_webp_3"
            )
            == "https://sns-img-qc.xhscdn.com/1040g2sg31abc"
        )
        assert (
            gx.xhs_original_image_url(
                "https://sns-webpic.rednotecdn.com/20261128/sig/spectrum/1040g0k0abc!nd_dft_wgth_webp_3"
            )
            == "https://sns-img-qc.xhscdn.com/spectrum/1040g0k0abc"
        )

        note_id = "600000000000000000000001"
        state = {
            "note": {
                "noteDetailMap": {
                    note_id: {
                        "note": {
                            "noteId": note_id,
                            "type": "normal",
                            "title": "四级阅读满分拆解卡片",
                            "desc": "总共整理了 6 张核心做题步骤卡\n建议收藏反复看",
                            "user": {"nickname": "英语学姐"},
                            "tagList": [{"name": "四六级"}, {"name": "考研英语"}],
                            "imageList": [
                                {
                                    "urlDefault": "http://sns-webpic-qc.xhscdn.com/202611281200/sig/1040g2a!nd_dft_wlteh_webp_3",
                                    "livePhoto": False,
                                },
                                {
                                    "infoList": [
                                        {"imageScene": "WB_PRV", "url": "http://x/prv"},
                                        {
                                            "imageScene": "WB_DFT",
                                            "url": "http://sns-webpic-qc.xhscdn.com/202611281200/sig/1040g2b!nd_dft",
                                        },
                                    ],
                                    "livePhoto": True,
                                    "stream": {
                                        "h264": [{"masterUrl": "https://sns-video-bd.xhscdn.com/stream/live.mp4"}]
                                    },
                                },
                            ],
                        }
                    }
                }
            }
        }
        gallery = gx.extract_xhs_gallery_from_state(
            state,
            note_id=note_id,
            webpage_url=f"https://www.xiaohongshu.com/explore/{note_id}",
        )
        assert gallery is not None
        assert gallery.title == "四级阅读满分拆解卡片"
        assert gallery.author == "英语学姐"
        assert gallery.tags == ["四六级", "考研英语"]
        assert len(gallery.items) == 2
        assert gallery.items[0].url == "https://sns-img-qc.xhscdn.com/1040g2a"
        assert gallery.items[0].alt_url == "https://sns-img-qc.xhscdn.com/1040g2a?imageView2/2/format/jpg/q/95"
        assert gallery.items[1].live_url == "https://sns-video-bd.xhscdn.com/stream/live.mp4"

    def test_heic_prefers_jpeg_fallback_and_keeps_live_mp4(self, monkeypatch, tmp_path):
        jpg_bytes = _make_jpeg_bytes()
        heic_bytes = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00heicmif1"
        mp4_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom_video_payload"

        def fake_get(url, **kwargs):
            if "format/jpg" in url or url.endswith("1.jpg"):
                body = jpg_bytes
            elif url.endswith("2.heic"):
                body = heic_bytes
            elif url.endswith("live.mp4"):
                body = mp4_bytes
            else:
                return Mock(status_code=404, headers={}, iter_content=lambda chunk_size=0: [])
            resp = Mock(
                status_code=200,
                headers={"Content-Type": "application/octet-stream", "Content-Length": str(len(body))},
                iter_content=lambda chunk_size=0, b=body: [b],
            )
            resp.__enter__ = Mock(return_value=resp)
            resp.__exit__ = Mock(return_value=False)
            return resp

        monkeypatch.setattr(gx.requests, "get", fake_get)

        post = gx.GalleryPost(
            post_id="xhs_demo_01",
            platform="xiaohongshu",
            title="HEIC 回退实测",
            page_url="https://www.xiaohongshu.com/explore/600000000000000000000001",
            referer="https://www.xiaohongshu.com/",
            items=[
                gx.GalleryItem(url="https://cdn.test/1.jpg", live_url="https://cdn.test/live.mp4"),
                gx.GalleryItem(url="https://cdn.test/2.heic", alt_url="https://cdn.test/2?imageView2/2/format/jpg"),
            ],
        )
        out_dir = tmp_path / "gallery_out"
        downloaded = gx.download_gallery_post(post, dest_dir=out_dir)
        assert len(downloaded.items) == 2
        assert downloaded.items[0].image_path.name == "01.jpg"
        assert downloaded.items[0].live_path and downloaded.items[0].live_path.name == "01_live.mp4"
        assert downloaded.items[1].image_path.name == "02.jpg"
        assert not (out_dir / "02.heic").exists()


# ======================================================================
# 2. 小红书图文、抖音无水印图集与微信公众号长文下载器实测
# ======================================================================


class TestPlatformGalleryAndArticleDownloaders:
    def test_universal_downloader_xiaohongshu_image_post(self, monkeypatch, tmp_path):
        note_id = "600000000000000000000002"
        state = {
            "note": {
                "noteDetailMap": {
                    note_id: {
                        "note": {
                            "noteId": note_id,
                            "type": "normal",
                            "title": "数据结构思维导图合集",
                            "desc": "二叉树与红黑树核心考点卡片",
                            "user": {"nickname": "算法笔记君"},
                            "imageList": [
                                {
                                    "urlDefault": "http://sns-webpic-qc.xhscdn.com/202611281200/sig/card1!nd_dft_webp",
                                    "livePhoto": True,
                                    "stream": {"h264": [{"masterUrl": "https://sns-video-bd.xhscdn.com/live.mp4"}]},
                                },
                                {"urlDefault": "http://sns-webpic-qc.xhscdn.com/202611281200/sig/card2!nd_dft_webp"},
                            ],
                        }
                    }
                }
            }
        }
        html = f"<script>window.__INITIAL_STATE__={json.dumps(state)}</script>"
        jpg = _make_jpeg_bytes()
        media_cookies = []

        def fake_get(url, **kwargs):
            if "xiaohongshu.com" in url:
                assert kwargs["headers"].get("Cookie") == "web_session=test"
                return Mock(status_code=200, url=url, text=html, headers={"Content-Type": "text/html"})
            media_cookies.append(kwargs["headers"].get("Cookie"))
            body = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" if url.endswith(".mp4") else jpg
            resp = Mock(
                status_code=200,
                headers={"Content-Type": "image/jpeg"},
                iter_content=lambda chunk_size=0: [body],
            )
            resp.__enter__ = Mock(return_value=resp)
            resp.__exit__ = Mock(return_value=False)
            return resp

        monkeypatch.setattr(univ_mod.CookieConfigManager, "get", lambda self, p: "web_session=test")
        monkeypatch.setattr(univ_mod.ProxyConfigManager, "get_proxy_url", lambda self: None)
        monkeypatch.setattr(univ_mod.requests, "get", fake_get)
        monkeypatch.setattr(gx.requests, "get", fake_get)

        res = univ_mod.UniversalDownloader().download(
            f"https://www.xiaohongshu.com/explore/{note_id}?xsec_token=AB1",
            output_dir=str(tmp_path),
        )
        assert res.platform == "xiaohongshu"
        assert res.title == "数据结构思维导图合集"
        assert res.raw_info["is_image_post"] is True
        assert len(res.raw_info["gallery_images"]) == 2
        assert len(res.raw_info["live_videos"]) == 1
        assert media_cookies == [None, None, None]
        assert all(Path(p).is_file() for p in res.raw_info["gallery_images"])

    def test_douyin_note_gallery_avoids_watermark_url(self, monkeypatch, tmp_path):
        note_id = "7000000000000000001"
        item = {
            "aweme_id": note_id,
            "desc": "秋招嵌入式八股图文复盘 #嵌入式 #秋招",
            "author": {"nickname": "硬件学长"},
            "images": [
                {
                    "url_list": [
                        "https://p3-sign.douyinpic.com/tos/a~tplv-dy-aweme-images:q75.webp?x=1",
                        "https://p3-sign.douyinpic.com/tos/a~tplv-dy-aweme-images:q75.jpeg?x=1",
                    ],
                    "download_url_list": ["https://p3-sign.douyinpic.com/watermark.jpeg"],
                },
                {
                    "url_list": ["https://p9-sign.douyinpic.com/tos/b.jpeg"],
                },
            ],
        }
        state = {"loaderData": {"note_(id)/page": {"noteInfoRes": {"item_list": [item]}}}}
        page_resp = Mock(
            status_code=200,
            text="<script>window._ROUTER_DATA = " + json.dumps(state) + ";</script>",
            raise_for_status=lambda: None,
        )
        session = Mock()
        session.__enter__ = Mock(return_value=session)
        session.__exit__ = Mock(return_value=False)
        session.get.return_value = page_resp
        monkeypatch.setattr(dy_mod.requests, "Session", Mock(return_value=session))
        monkeypatch.setattr(dy_mod.CookieConfigManager, "get", lambda self, p: "")

        requested_img_urls = []
        jpg = _make_jpeg_bytes()

        def fake_img_get(url, **kwargs):
            requested_img_urls.append(url)
            resp = Mock(
                status_code=200,
                headers={"Content-Type": "image/jpeg"},
                iter_content=lambda chunk_size=0: [jpg],
            )
            resp.__enter__ = Mock(return_value=resp)
            resp.__exit__ = Mock(return_value=False)
            return resp

        monkeypatch.setattr(gx.requests, "get", fake_img_get)

        res = dy_mod.DouyinDownloader().download(
            f"https://www.iesdouyin.com/share/slides/{note_id}/",
            output_dir=str(tmp_path),
        )
        assert res.platform == "douyin"
        assert res.video_id == note_id
        assert res.title == "秋招嵌入式八股图文复盘"
        assert res.raw_info["is_image_post"] is True
        assert len(res.raw_info["gallery_images"]) == 2
        assert any("q75.jpeg" in u for u in requested_img_urls)
        assert all("watermark" not in u for u in requested_img_urls)

    def test_wechat_article_and_generic_article_fallback(self, monkeypatch, tmp_path):
        wx_url = "https://mp.weixin.qq.com/s?__biz=MzA1&mid=200&idx=1&sn=abcdef1234567890"
        resolved = lr.resolve_link(wx_url)
        assert resolved["platform"] == "wechat"
        assert resolved["video_id"] == "wx_abcdef1234567890"

        wx_html = """
        <html>
          <head><meta property="og:image" content="https://mmbiz.qpic.cn/cover.jpg" /></head>
          <body>
            <h1 id="activity-name">大模型 Agent 架构设计指南</h1>
            <a id="js_name">深思实验室</a>
            <em id="publish_time">2026-12-10</em>
            <div id="js_content" style="visibility: hidden;">
              <h2>一、核心组件拆解</h2>
              <p>现代 Agent 系统包含<strong>规划（Planning）</strong>、记忆与工具调用三大模块。</p>
              <img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" data-src="https://mmbiz.qpic.cn/arch_diagram.png" data-w="1080" alt="Agent 架构总览图" />
              <img data-src="https://mmbiz.qpic.cn/spacer.gif" data-w="12" />
              <table>
                <tr><th>模块</th><th>职责</th></tr>
                <tr><td>Planner</td><td>任务拆解与反思</td></tr>
              </table>
            </div>
          </body>
        </html>
        """
        png = _make_png_bytes()

        def fake_get(url, **kwargs):
            if "mp.weixin.qq.com" in url:
                return Mock(
                    status_code=200,
                    url=url,
                    text=wx_html,
                    encoding="utf-8",
                    apparent_encoding="utf-8",
                    headers={"Content-Type": "text/html; charset=utf-8"},
                )
            resp = Mock(
                status_code=200,
                headers={"Content-Type": "image/png"},
                iter_content=lambda chunk_size=0: [png],
            )
            resp.__enter__ = Mock(return_value=resp)
            resp.__exit__ = Mock(return_value=False)
            return resp

        monkeypatch.setattr(univ_mod.CookieConfigManager, "get", lambda self, p: None)
        monkeypatch.setattr(univ_mod.ProxyConfigManager, "get_proxy_url", lambda self: None)
        monkeypatch.setattr(univ_mod.requests, "get", fake_get)
        monkeypatch.setattr(gx.requests, "get", fake_get)

        res = univ_mod.UniversalDownloader().download(wx_url, output_dir=str(tmp_path))
        assert res.platform == "wechat"
        assert res.title == "大模型 Agent 架构设计指南"
        assert res.raw_info["is_image_post"] is True
        assert res.raw_info["media_kind"] == "article"
        assert res.raw_info["uploader"] == "深思实验室"
        # 12px 占位小图被过滤，仅下载 1080px 架构大图
        assert len(res.raw_info["gallery_images"]) == 1
        assert "| Planner | 任务拆解与反思 |" in res.raw_info["post_text"]

        # 通用网页无视频时，yt-dlp 抛 Unsupported URL -> 自动回退 DOM 长文提取
        class UnsupportedYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=True):
                raise DownloadError("ERROR: Unsupported URL: https://blog.example.com/post-1")

        blog_html = """
        <html>
          <head><title>Rust 异步运行时原理解析</title></head>
          <body>
            <article>
              <h1>Rust 异步运行时原理解析</h1>
              <p>Tokio 采用多线程工作窃取调度器，能够在极低内存开销下驱动成千上万个并发 Future 任务，本文详细拆解 Poll 状态机与 Reactor 事件循环的协作机制。</p>
              <p>当任务遇到 I/O 阻塞时，Waker 会在句柄就绪后重新将其推回本地队列，避免无意义的轮询自旋开销并保持极高的吞吐性能。</p>
              <img src="https://blog.example.com/tokio.png" width="900" alt="Tokio 调度模型" />
            </article>
          </body>
        </html>
        """

        def fake_blog_get(url, **kwargs):
            if "blog.example.com/post-1" in url:
                return Mock(
                    status_code=200,
                    url=url,
                    text=blog_html,
                    encoding="utf-8",
                    apparent_encoding="utf-8",
                    headers={"Content-Type": "text/html"},
                )
            resp = Mock(status_code=200, headers={"Content-Type": "image/png"}, iter_content=lambda chunk_size=0: [png])
            resp.__enter__ = Mock(return_value=resp)
            resp.__exit__ = Mock(return_value=False)
            return resp

        monkeypatch.setattr(univ_mod.yt_dlp, "YoutubeDL", UnsupportedYDL)
        monkeypatch.setattr(univ_mod.requests, "get", fake_blog_get)
        monkeypatch.setattr(gx.requests, "get", fake_blog_get)

        blog_res = univ_mod.UniversalDownloader().download("https://blog.example.com/post-1", output_dir=str(tmp_path))
        assert blog_res.title == "Rust 异步运行时原理解析"
        assert blog_res.raw_info["is_image_post"] is True
        assert len(blog_res.raw_info["gallery_images"]) == 1

    def test_x_fxtwitter_long_article_and_photo_gallery(self):
        fx_payload = {
            "code": 200,
            "tweet": {
                "id": "2000000000000000001",
                "url": "https://x.com/sample_writer/status/2000000000000000001",
                "text": "读书笔记示例 https://x.com/i/article/2000000000000000002",
                "created_timestamp": 1767225600,
                "author": {"name": "示例作者", "screen_name": "sample_writer"},
                "article": {
                    "id": "2000000000000000002",
                    "title": "读完一本书，如何整理笔记？",
                    "cover_media": {
                        "media_info": {"original_img_url": "https://pbs.twimg.com/media/cover123.jpg"}
                    },
                    "media_entities": [
                        {
                            "media_id": "m_001",
                            "media_info": {"original_img_url": "https://pbs.twimg.com/media/diagram01.png"},
                        }
                    ],
                    "content": {
                        "blocks": [
                            {"type": "header-one", "text": "第一步：列出关键问题", "inlineStyleRanges": [], "entityRanges": []},
                            {
                                "type": "unstyled",
                                "text": "先写下一个想弄懂的问题。",
                                "inlineStyleRanges": [{"offset": 0, "length": 12, "style": "Bold"}],
                                "entityRanges": [],
                            },
                            {"type": "atomic", "text": " ", "entityRanges": [{"key": 0, "offset": 0, "length": 1}]},
                            {"type": "atomic", "text": " ", "entityRanges": [{"key": 1, "offset": 0, "length": 1}]},
                        ],
                        "entityMap": [
                            {
                                "key": "0",
                                "value": {
                                    "type": "MARKDOWN",
                                    "data": {"markdown": "```\n请把这一章整理成一份提纲。\n```"},
                                },
                            },
                            {
                                "key": "1",
                                "value": {
                                    "type": "MEDIA",
                                    "data": {"mediaItems": [{"mediaId": "m_001"}]},
                                },
                            },
                        ],
                    },
                },
            },
        }
        post, video_meta = gx.extract_x_from_fxtwitter_payload(
            fx_payload,
            "https://x.com/sample_writer/status/2000000000000000001",
        )
        assert video_meta is None
        assert post is not None
        assert post.platform == "x"
        assert post.title == "读完一本书，如何整理笔记？"
        assert len(post.items) == 2
        assert "cover123.jpg?name=large" in post.items[0].url
        assert "diagram01.png?name=large" in post.items[1].url
        assert "## 第一步：列出关键问题" in post.post_text
        assert "**先写下一个想弄懂的问题。**" in post.post_text
        assert "请把这一章整理成一份提纲。" in post.post_text


# ======================================================================
# 3. 多模态 2×2 图集拼图分析、笔记生成、Agent 备料与 Obsidian 直连导出
# ======================================================================


class TestMultimodalGalleryNoteAndAgentPipeline:
    def test_scout_gallery_and_vlm_note_generation_and_obsidian_export(self, monkeypatch, tmp_path):
        data_dir = tmp_path / "data"
        note_dir = tmp_path / "note_results"
        uploads_dir = tmp_path / "uploads"
        vault_dir = tmp_path / "obsidian_vault"
        for d in (data_dir, note_dir, uploads_dir, vault_dir):
            d.mkdir(parents=True, exist_ok=True)
        (vault_dir / ".obsidian").mkdir(exist_ok=True)

        monkeypatch.setattr(va_mod, "get_data_dir", lambda: str(data_dir))
        monkeypatch.setattr(gx, "get_data_dir", lambda: str(data_dir))
        monkeypatch.setattr(obs_mod, "get_data_dir", lambda: str(data_dir))
        monkeypatch.setattr(note_svc_mod, "NOTE_OUTPUT_DIR", note_dir)
        monkeypatch.setattr(aw_mod, "NOTE_OUTPUT_DIR", note_dir)
        monkeypatch.setattr(aw_mod, "get_data_dir", lambda: str(data_dir))

        # 准备 3 张模拟小红书干货知识卡
        gallery_dir = data_dir / "galleries" / "xiaohongshu_demo3"
        gallery_dir.mkdir(parents=True, exist_ok=True)
        card_paths = []
        for i in range(1, 4):
            p = gallery_dir / f"0{i}.jpg"
            p.write_bytes(_make_jpeg_bytes(text=f"SLIDE {i}"))
            card_paths.append(str(p))

        fake_audio_meta = note_svc_mod.AudioDownloadResult(
            file_path=card_paths[0],
            title="Python 性能优化三张图全讲透",
            duration=0.0,
            cover_url="/media/galleries/xiaohongshu_demo3/01.jpg",
            platform="xiaohongshu",
            video_id="demo3",
            raw_info={
                "is_image_post": True,
                "media_kind": "gallery",
                "has_audio": False,
                "post_text": "# Python 性能优化三张图全讲透\n\n从数据结构选型到 Cython 加速实战。",
                "gallery_dir": str(gallery_dir),
                "gallery_images": card_paths,
                "gallery_captions": ["封面总纲", "字典与集合复杂度表", "Profiling 火焰图"],
                "source_url": "https://www.xiaohongshu.com/explore/600000000000000000000001",
                "uploader": "Python架构师",
            },
            video_path=None,
        )

        # 1) 验证 Agent 零 LLM 备料 (`prepare_note_materials`) 自动打包 2×2 拼图且不触发语音转写器
        stored_notes = {}
        monkeypatch.setattr(aw_mod.library_dao, "get_note", lambda tid: stored_notes.get(tid))
        monkeypatch.setattr(
            aw_mod.library_dao,
            "upsert_note",
            lambda tid, payload: stored_notes.setdefault(tid, {}).update({"id": tid, **payload}) or stored_notes[tid],
        )
        monkeypatch.setattr(aw_mod.library_dao, "set_note_status", lambda tid, st: None)

        class FakeDownloader:
            def download(self, *args, **kwargs):
                return fake_audio_meta

            def download_video(self, *args, **kwargs):
                raise AssertionError("图文/长文任务绝不应触发 download_video 视频流下载")

        monkeypatch.setattr(note_svc_mod.NoteGenerator, "_get_downloader", lambda self, plat: FakeDownloader())

        manifest = aw_mod.prepare_note_materials(
            "https://www.xiaohongshu.com/explore/600000000000000000000001",
            task_id="task-xhs-gallery-1",
            style="detailed",
        )
        assert manifest["is_image_post"] is True
        assert len(manifest["frames"]) == 3
        assert len(manifest["contact_sheets"]) == 1
        assert Path(manifest["contact_sheets"][0]["path"]).is_file()
        assert "Python 性能优化" in Path(manifest["transcript_file"]).read_text(encoding="utf-8")
        status_payload = json.loads((note_dir / "task-xhs-gallery-1.status.json").read_text(encoding="utf-8"))
        assert status_payload["content_kind"] == "gallery"
        assert all(entry["status"] != "TRANSCRIBING" for entry in status_payload["logs"])

        # 2) 验证 `NoteGenerator.generate` 自动调用 VLM 读拼图并生成带内嵌原图的图文笔记
        monkeypatch.setattr(
            va_mod.VisualConfigManager,
            "resolve_vision_endpoint",
            lambda self: {
                "provider_id": "openai",
                "model_name": "gpt-4o-mini",
                "api_key": "demo-placeholder",
                "base_url": "https://api.example.com/v1",
            },
        )
        monkeypatch.setattr(va_mod, "build_openai_client", lambda **kwargs: object())
        monkeypatch.setattr(
            va_mod,
            "_call_vision_chat",
            lambda client, model, content: json.dumps(
                {
                    "notes": [
                        {
                            "index": 1,
                            "timestamp_ms": 1000,
                            "screen_text": ["优化三大支柱：算法降维、内置向量化、I/O 批处理"],
                            "visible_facts": ["三栏总纲对比卡片"],
                            "needs_detail": False,
                        },
                        {
                            "index": 2,
                            "timestamp_ms": 2000,
                            "screen_text": ["set / dict 查找 O(1)，list 查找 O(n)"],
                            "visible_facts": ["时间复杂度对比表"],
                            "needs_detail": False,
                        },
                        {
                            "index": 3,
                            "timestamp_ms": 3000,
                            "screen_text": ["py-spy record -o profile.svg -- python app.py"],
                            "visible_facts": ["终端火焰图采样命令卡片"],
                            "needs_detail": False,
                        },
                    ]
                },
                ensure_ascii=False,
            ),
        )

        captured_gpt_sources = []

        class FakeGPT:
            def summarize(self, source):
                captured_gpt_sources.append(source)
                # 故意不手写图片链接，测试自动补图兜底 + VLM 识别文本是否传入 extras
                return (
                    "# Python 性能优化核心笔记\n\n"
                    "## 一、算法与容器复杂度\n\n"
                    "优先用 `set` 与 `dict` 实现常数级查找。\n\n"
                    "## 二、火焰图定位瓶颈\n\n"
                    "使用 `py-spy` 进行低开销采样剖析。\n"
                )

        gen = note_svc_mod.NoteGenerator.__new__(note_svc_mod.NoteGenerator)
        gen.video_path = None
        gen.video_img_urls = []
        gen.transcriber = None
        gen._update_status = lambda *a, **kw: None
        gen._save_metadata = lambda **kw: None
        monkeypatch.setattr(gen, "_get_gpt", lambda m, p: FakeGPT())

        note_res = gen.generate(
            video_url="https://www.xiaohongshu.com/explore/600000000000000000000001",
            platform="xiaohongshu",
            task_id="task-xhs-vlm-2",
            model_name="deepseek-chat",
            provider_id="deepseek",
            image_recognition=False,  # 即使未手动勾选开关，图文帖也会自动触发原图解析与配图！
        )
        assert note_res is not None
        assert len(captured_gpt_sources) == 1
        assert "py-spy record -o profile.svg" in (captured_gpt_sources[0].extras or "")
        assert "/media/vision/task-xhs-vlm-2/frames/img-0001.jpg" in note_res.markdown

        # 3) 验证导入 Obsidian 自动把图文原图附件拷入 Vault 并生成小红书 YAML 属性
        full_note_record = {
            "id": "task-xhs-vlm-2",
            "video_id": "600000000000000000000001",
            "platform": "xiaohongshu",
            "title": fake_audio_meta.title,
            "duration": 0,
            "group_id": None,
            "status": "SUCCESS",
            "created_at": "2026-12-13 18:30:00",
            "markdown": note_res.markdown,
            "transcript": {"full_text": note_res.transcript.full_text, "segments": []},
            "audio_meta": {
                "title": fake_audio_meta.title,
                "duration": 0,
                "raw_info": fake_audio_meta.raw_info,
            },
        }
        monkeypatch.setattr(obs_mod.library_dao, "get_note", lambda nid: full_note_record if nid == "task-xhs-vlm-2" else None)
        monkeypatch.setattr(obs_mod.library_dao, "list_groups", lambda: [])

        svc = obs_mod.ObsidianManager(filepath=tmp_path / "obsidian.json")
        svc.update_config({"vault_path": str(vault_dir), "auto_open": False})
        exported = svc.export_to_vault(note_id="task-xhs-vlm-2")
        assert exported["exported_count"] == 1
        assert exported["image_count"] >= 2
        md_file = Path(exported["items"][0]["full_path"])
        assert md_file.is_file()
        md_content = md_file.read_text(encoding="utf-8")
        assert 'platform: "小红书"' in md_content

    def test_upload_gallery_endpoint(self, monkeypatch, tmp_path):
        upload_dir = tmp_path / "uploads"
        monkeypatch.setattr(note_router_mod, "UPLOAD_DIR", str(upload_dir))
        app = FastAPI()
        app.include_router(note_router_mod.router, prefix="/api")
        client = TestClient(app)

        img1 = _make_jpeg_bytes(text="PAGE 1")
        img2 = _make_png_bytes()
        resp = client.post(
            "/api/upload_gallery",
            files=[
                ("files", ("slide_01.jpg", img1, "image/jpeg")),
                ("files", ("slide_02.png", img2, "image/png")),
            ],
            data={"title": "微积分板书两页合集"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["code"] == 0
        assert body["data"]["count"] == 2
        assert body["data"]["title"] == "微积分板书两页合集"
        assert body["data"]["url"].endswith(".gallery.json")
