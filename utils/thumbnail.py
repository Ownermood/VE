import os
import shutil
import urllib.request
from typing import Optional

CUSTOM_THUMB_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "tmp",
    "custom_thumbs",
)


def is_valid_image(path: Optional[str]) -> bool:
    if not path or not os.path.exists(path):
        return False
    if os.path.getsize(path) < 256:
        return False
    with open(path, "rb") as f:
        header = f.read(16)
    if header.startswith(b"\xff\xd8\xff"):
        return True
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return True
    return False


def download_valid_thumbnail(
    url: Optional[str],
    out_path: str,
    opener: Optional[urllib.request.OpenerDirector] = None,
) -> Optional[str]:
    if not url or not isinstance(url, str):
        return None
    clean_url = url.strip()
    if not (clean_url.startswith("http://") or clean_url.startswith("https://")):
        return None
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    req = urllib.request.Request(
        clean_url,
        headers={"User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36"},
    )
    try:
        data = opener.open(req, timeout=20).read() if opener else urllib.request.urlopen(req, timeout=20).read()
        with open(out_path, "wb") as f:
            f.write(data)
        if is_valid_image(out_path):
            return out_path
    except Exception:
        pass
    if os.path.exists(out_path):
        try:
            os.remove(out_path)
        except Exception:
            pass
    return None


def custom_thumb_path(user_id: int) -> str:
    os.makedirs(CUSTOM_THUMB_DIR, exist_ok=True)
    return os.path.join(CUSTOM_THUMB_DIR, f"user_{user_id}.jpg")


def get_custom_thumbnail(user_id: int) -> Optional[str]:
    p = custom_thumb_path(user_id)
    return p if is_valid_image(p) else None


def save_custom_thumbnail(user_id: int, src_path: str) -> str:
    dst = custom_thumb_path(user_id)
    shutil.copyfile(src_path, dst)
    return dst


def clear_custom_thumbnail(user_id: int) -> bool:
    p = custom_thumb_path(user_id)
    if os.path.exists(p):
        os.remove(p)
        return True
    return False
