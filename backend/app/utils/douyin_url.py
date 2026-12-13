import re
from urllib.parse import parse_qs, urlparse


def normalize_douyin_url(text: str) -> str:
    """接受抖音分享文案、短链、视频页和 modal_id 播放页。"""
    match = re.search(r'https?://[^\s<>"\u3000]+', text.strip())
    url = (match.group(0) if match else text.strip()).rstrip('.,;!?)，。；！？”」')
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or parsed.port not in (None, 80, 443):
        raise ValueError('请粘贴有效的抖音视频链接或分享文案。')
    host = parsed.hostname
    if host == 'v.douyin.com' and re.fullmatch(r'/[\w-]+/?', parsed.path):
        return f'https://v.douyin.com{parsed.path}'
    if host in ('douyin.com', 'www.douyin.com', 'iesdouyin.com', 'www.iesdouyin.com'):
        match = re.fullmatch(r'/(?:share/)?video/(\d+)/?', parsed.path)
        video_id = match.group(1) if match else parse_qs(parsed.query).get('modal_id', [''])[0]
        if video_id.isdigit():
            return f'https://www.douyin.com/video/{video_id}'
    raise ValueError('请粘贴抖音单条视频链接；暂不支持直播、图集或用户主页。')


def douyin_video_id(url: str) -> str | None:
    normalized = normalize_douyin_url(url)
    match = re.search(r'/video/(\d+)', normalized)
    return match.group(1) if match else None
