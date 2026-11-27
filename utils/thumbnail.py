import os
import urllib.request
from typing import Optional


def download_valid_thumbnail(
    thumb_url: Optional[str],
    dest_path: str,
    opener: Optional[urllib.request.OpenerDirector] = None,
    timeout: int = 20,
) -> Optional[str]:
    if not thumb_url or not isinstance(thumb_url, str):
        return None
    url = thumb_url.strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        return None
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36"},
        )
        client = opener or urllib.request.build_opener()
        data = client.open(req, timeout=timeout).read()
        if not data or len(data) < 512:
            return None
        is_jpeg = data[:3] == b"\xff\xd8\xff"
        is_png = data[:8] == b"\x89PNG\r\n\x1a\n"
        is_webp = data[:4] == b"RIFF" and data[8:12] == b"WEBP"
        if not (is_jpeg or is_png or is_webp):
            return None
        os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
        with open(dest_path, "wb") as f:
            f.write(data)
        return dest_path
    except Exception:
        return None
