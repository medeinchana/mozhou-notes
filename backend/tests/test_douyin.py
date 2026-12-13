from pathlib import Path
from unittest.mock import Mock

import pytest
from yt_dlp.utils import DownloadError

from app.downloaders import douyin_downloader as module
from app.routers.note import VideoRequest
from app.utils.douyin_url import normalize_douyin_url, douyin_video_id
from app.utils.note_helper import replace_content_markers
from app.validators.video_url_validator import is_supported_video_url


SHARE = '3.33 :5pm F@u.Fu 边打比赛，边学硬件 # PCB打样 https://v.douyin.com/Lg7Ggmm3-4c/ 复制此链接，打开Dou音搜索！'
VIDEO = 'https://www.douyin.com/video/7702855409094414202'


@pytest.mark.parametrize(('text', 'expected'), [
    (SHARE, 'https://v.douyin.com/Lg7Ggmm3-4c/'),
    (VIDEO + '?previous_page=web', VIDEO),
    ('https://www.douyin.com/user/test?modal_id=7702855409094414202', VIDEO),
    ('https://www.iesdouyin.com/share/video/7702855409094414202/', VIDEO),
    ('https://www.douyin.com/note/7442153377129139491?previous_page=app', 'https://www.douyin.com/note/7442153377129139491'),
    ('https://www.iesdouyin.com/share/slides/7442153377129139491/', 'https://www.douyin.com/note/7442153377129139491'),
])
def test_normalize_share_and_video_shapes(text, expected):
    assert normalize_douyin_url(text) == expected
    request = VideoRequest(video_url=text, platform='douyin', quality='medium', model_name='test', provider_id='test')
    assert request.video_url == expected


@pytest.mark.parametrize('url', [
    'https://douyin.com.evil.test/video/123', 'https://evil.test/?url=douyin.com',
    'https://www.douyin.com/user/test', 'https://live.douyin.com/123',
    'https://v.douyin.com:9000/test/',
])
def test_rejects_other_hosts_and_non_video_links(url):
    with pytest.raises(ValueError):
        normalize_douyin_url(url)
    assert not is_supported_video_url(url, platform='douyin')


def test_clean_douyin_title_and_format_picking(monkeypatch):
    import json
    from http.cookies import SimpleCookie

    assert module.clean_douyin_title('熟悉的飞车BGM配俯卧撑，青春和力量撞个满怀。#虎扑俯卧撑 @东风奕派', '1') == '熟悉的飞车BGM配俯卧撑，青春和力量撞个满怀。'
    assert module.clean_douyin_title('三天学会C#编程 写信给a@b.com #编程', '1') == '三天学会C#编程 写信给a@b.com'
    assert module.clean_douyin_title('#只有话题 #没有正文', '1') == '#只有话题 #没有正文'
    assert module.clean_douyin_title('', '7702855409094414202') == '7702855409094414202'
    assert len(module.clean_douyin_title('长' * 100, '1')) == module.TITLE_MAX_CHARS

    def addr(key, w, h, size):
        return {
            'url_key': key,
            'width': w,
            'height': h,
            'data_size': size,
            'url_list': [
                f'https://www.douyin.com/aweme/v1/play/?video_id={key}',
                f'https://v5-cdn.zjcdn.com/{key}/',
            ],
        }

    item = {
        'aweme_id': '7702855409094414202',
        'desc': '硬核拆解PCB布线技巧 #硬件开发 @电子发烧友',
        'author': {'nickname': '硬件工程师'},
        'video': {
            'duration': 42000,
            'origin_cover': {'url_list': ['https://p3.douyinpic.com/origin.jpeg']},
            'cover': {'url_list': ['https://p3.douyinpic.com/cover.jpeg']},
            'bit_rate': [
                {'gear_name': 'normal_1080_0', 'is_h265': 0, 'is_bytevc1': 0, 'bit_rate': 5800000, 'FPS': 60, 'play_addr': addr('k_h264_1080', 1920, 1080, 9000000)},
                {'gear_name': 'adapt_lowest_4_1', 'is_h265': 1, 'is_bytevc1': 1, 'bit_rate': 2400000, 'FPS': 60, 'play_addr': addr('k_h265_4k_weak', 3840, 2160, 3800000)},
                {'gear_name': 'vvc_1080', 'is_h265': 1, 'is_bytevc1': 1, 'bit_rate': 9900000, 'FPS': 60, 'play_addr': addr('k_bytevc2_1080', 1920, 1080, 8000000)},
                {'gear_name': 'strong_4k', 'is_h265': 1, 'is_bytevc1': 1, 'bit_rate': 8800000, 'FPS': 60, 'play_addr': addr('k_h265_4k_strong', 3840, 2160, 15000000)},
                {'gear_name': 'dup_1080', 'is_h265': 0, 'is_bytevc1': 0, 'bit_rate': 5800000, 'FPS': 60, 'play_addr': addr('k_h264_1080', 1920, 1080, 9000000)},
            ],
        },
    }
    state = {'loaderData': {'video_(id)/page': {'videoInfoRes': {'item_list': [item]}}}}
    response = Mock(text='<script>window._ROUTER_DATA = ' + json.dumps(state) + ';</script>')
    session = Mock()
    session.__enter__ = Mock(return_value=session)
    session.__exit__ = Mock(return_value=False)
    session.get.return_value = response
    monkeypatch.setattr(module.requests, 'Session', Mock(return_value=session))

    info = module.DouyinDownloader()._share_info(VIDEO, SimpleCookie())
    assert info['title'] == '硬核拆解PCB布线技巧'
    assert info['thumbnail'] == 'https://p3.douyinpic.com/origin.jpeg'
    fmt_ids = [f['format_id'] for f in info['formats']]
    # bytevc2 被剔除、弱于 h264 的低码率 h265 被剔除、重复 url_key 被去重、高码率 h265 保留
    assert fmt_ids == ['normal_1080_0', 'strong_4k']
    # 优先选直连 CDN 而非 aweme/v1/play/
    assert info['formats'][0]['url'] == 'https://v5-cdn.zjcdn.com/k_h264_1080/'


def test_douyin_section_passes_download_ranges(monkeypatch, tmp_path):
    factory, _ = fake_ydl(monkeypatch, tmp_path)
    module.DouyinDownloader(cookie='').download(VIDEO, str(tmp_path), section='0:10-0:30')
    options = factory.call_args.args[0]
    assert callable(options['download_ranges'])
    assert list(options['download_ranges']({}, None)) == [{'start_time': 10.0, 'end_time': 30.0}]
    assert 'sec_10_30' in options['outtmpl']


def test_extract_id_and_source_links():
    assert douyin_video_id(VIDEO) == '7702855409094414202'
    assert douyin_video_id(SHARE) is None
    assert f']({VIDEO})' in replace_content_markers('Content-01:23', '7702855409094414202', 'douyin')


def test_short_link_uses_mobile_get_with_timeout(monkeypatch):
    response = Mock(url='https://www.iesdouyin.com/share/video/7702855409094414202/')
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    get = Mock(return_value=response)
    monkeypatch.setattr(module.requests, 'get', get)
    assert module.DouyinDownloader()._resolve_url(SHARE) == VIDEO
    assert get.call_args.kwargs['timeout'] == (10, 30)
    assert 'iPhone' in get.call_args.kwargs['headers']['User-Agent']


def fake_ydl(monkeypatch, tmp_path, error=None):
    info = {'id': '7702855409094414202', 'title': '边打比赛，边学硬件', 'duration': 42, 'ext': 'mp4'}
    source = tmp_path / '7702855409094414202.mp4'
    source.write_bytes(b'complete-video')
    source.with_suffix('.mp3').write_bytes(b'audio-from-video')
    ydl = Mock()
    ydl.__enter__ = Mock(return_value=ydl)
    ydl.__exit__ = Mock(return_value=False)
    ydl.extract_info.return_value = info
    ydl.extract_info.side_effect = error
    ydl.prepare_filename.return_value = str(source)
    factory = Mock(return_value=ydl)
    monkeypatch.setattr(module.yt_dlp, 'YoutubeDL', factory)
    monkeypatch.setattr(module.DouyinDownloader, '_share_info', lambda *args: None)
    return factory, ydl


def test_mobile_share_page_uses_video_audio_and_milliseconds(monkeypatch):
    import json
    from http.cookies import SimpleCookie
    item = {
        'aweme_id': '7702855409094414202', 'desc': '边打比赛，边学硬件',
        'author': {'nickname': '作者'},
        'video': {'duration': 106734, 'play_addr': {'url_list': ['https://cdn.example/video.mp4']},
                  'cover': {'url_list': ['https://cdn.example/cover.jpg']}},
        'music': {'play_url': {'url_list': ['https://cdn.example/background.mp3']}},
    }
    state = {'loaderData': {'video_(id)/page': {'videoInfoRes': {'item_list': [item]}}}}
    response = Mock(text='<script>window._ROUTER_DATA = ' + json.dumps(state) + ';</script>')
    session = Mock()
    session.__enter__ = Mock(return_value=session)
    session.__exit__ = Mock(return_value=False)
    session.get.return_value = response
    monkeypatch.setattr(module.requests, 'Session', Mock(return_value=session))
    info = module.DouyinDownloader()._share_info(VIDEO, SimpleCookie())
    assert info['duration'] == 106.734
    assert info['formats'][0]['url'] == 'https://cdn.example/video.mp4'
    assert info['title'] == '边打比赛，边学硬件'
    item['aweme_id'] = '123'
    response.text = '<script>window._ROUTER_DATA = ' + json.dumps(state) + '</script>'
    assert module.DouyinDownloader()._share_info(VIDEO, SimpleCookie()) is None


def test_download_extracts_full_video_audio_and_reads_current_cookie(monkeypatch, tmp_path):
    factory, ydl = fake_ydl(monkeypatch, tmp_path)
    cookie = Mock(return_value='s_v_web_id=current-cookie')
    monkeypatch.setattr(module.CookieConfigManager, 'get', cookie)
    downloader = module.DouyinDownloader()
    result = downloader.download(VIDEO, str(tmp_path), quality='medium', need_video=True)
    assert Path(result.file_path).suffix == '.mp3'
    assert result.duration == 42
    assert result.video_path.endswith('.mp4')
    assert result.platform == 'douyin'
    options = factory.call_args.args[0]
    assert options['postprocessors'][0]['key'] == 'FFmpegExtractAudio'
    assert options['postprocessors'][0]['preferredquality'] == '64'
    sent_cookie = ydl.cookiejar.set_cookie.call_args.args[0]
    assert sent_cookie.domain == '.douyin.com'
    assert sent_cookie.value == 'current-cookie'
    cookie.return_value = 's_v_web_id=updated-cookie'
    downloader.download(VIDEO, str(tmp_path))
    assert ydl.cookiejar.set_cookie.call_args.args[0].value == 'updated-cookie'


def test_metadata_only_does_not_download(monkeypatch, tmp_path):
    _, ydl = fake_ydl(monkeypatch, tmp_path)
    module.DouyinDownloader(cookie='').download(VIDEO, str(tmp_path), skip_download=True)
    ydl.extract_info.assert_called_once_with(VIDEO, download=False)


def test_browser_cookie_extension_does_not_discard_valid_fields(monkeypatch, tmp_path):
    _, ydl = fake_ydl(monkeypatch, tmp_path)
    cookie = 'ttwid=test-ticket; browser-extension; s_v_web_id=verify_test; UIFID=test-uifid'
    module.DouyinDownloader(cookie=cookie).download(VIDEO, str(tmp_path))
    sent = {call.args[0].name: call.args[0].value for call in ydl.cookiejar.set_cookie.call_args_list}
    assert sent == {'ttwid': 'test-ticket', 's_v_web_id': 'verify_test', 'UIFID': 'test-uifid'}


def test_invalid_cookie_is_reported_before_request(monkeypatch, tmp_path):
    _, ydl = fake_ydl(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match='未能识别 Cookie'):
        module.DouyinDownloader(cookie='not-a-cookie').download(VIDEO, str(tmp_path))
    ydl.extract_info.assert_not_called()


def test_cookie_block_has_actionable_message(monkeypatch, tmp_path):
    fake_ydl(monkeypatch, tmp_path, DownloadError('Fresh cookies are needed'))
    with pytest.raises(ValueError, match='设置 → 抖音设置'):
        module.DouyinDownloader(cookie='').download(VIDEO, str(tmp_path))


def test_temporary_download_error_remains_retryable(monkeypatch, tmp_path):
    fake_ydl(monkeypatch, tmp_path, DownloadError('HTTP Error 503: Service Unavailable'))
    with pytest.raises(ConnectionError):
        module.DouyinDownloader(cookie='').download(VIDEO, str(tmp_path))


def test_library_preserves_douyin_platform_from_queue_to_completion(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.db import library_dao
    from app.db.engine import Base

    engine = create_engine('sqlite://')
    try:
        Base.metadata.create_all(engine)
        monkeypatch.setattr(library_dao, 'SessionLocal', sessionmaker(bind=engine))
        pending = library_dao.upsert_note('douyin-test', {
            'platform': 'douyin', 'video_id': '7702855409094414202', 'status': 'PENDING',
        })
        assert pending['platform'] == 'douyin'
        complete = library_dao.upsert_note('douyin-test', {
            'title': '边打比赛，边学硬件', 'duration': 42, 'status': 'SUCCESS',
        })
        assert complete['platform'] == 'douyin'
        assert complete['duration'] == 42
        assert library_dao.get_note('douyin-test')['video_id'] == '7702855409094414202'
    finally:
        engine.dispose()
