import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    _env_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(_env_file):
        with open(_env_file, "r", encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if _line and not _line.startswith("#") and "=" in _line:
                    _k, _v = _line.split("=", 1)
                    os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))


def _parse_int_set(raw: str) -> set[int]:
    result: set[int] = set()
    for part in (raw or "").replace(",", " ").split():
        part = part.strip()
        if part.isdigit():
            result.add(int(part))
    return result


BOT_TOKEN: str = os.getenv("BOT_TOKEN", "").strip()
OWNER_ID: int = int(os.getenv("OWNER_ID", "0").strip() or "0")
ADMIN_IDS: set[int] = _parse_int_set(os.getenv("ADMIN_IDS", ""))
if OWNER_ID:
    ADMIN_IDS.add(OWNER_ID)

DEFAULT_COURSE_ID: str = os.getenv("ORIGIN_COURSE_ID", "69479521f7af6805fa241228").strip()
DEFAULT_EXTRACTED_BY: str = os.getenv("DEFAULT_EXTRACTED_BY", "CLAT OWNER").strip() or "CLAT OWNER"
DEFAULT_FOOTER_URL: str = os.getenv("DEFAULT_FOOTER_URL", "https://t.me/CLAT_OWNER").strip() or "https://t.me/CLAT_OWNER"
DEFAULT_FOOTER_LABEL: str = os.getenv("DEFAULT_FOOTER_LABEL", "➥ 🌷 𝐂𝐋𝐀𝐓 𝐎𝐖𝐍𝐄𝐑 🌷").strip() or "➥ 🌷 𝐂𝐋𝐀𝐓 𝐎𝐖𝐍𝐄𝐑 🌷"

DB_PATH: str = os.getenv("DB_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "batch_manager.db"))
WORK_ROOT: str = os.getenv("WORK_ROOT", os.path.join(os.path.dirname(os.path.abspath(__file__)), "tmp"))
MAX_CONCURRENT_JOBS: int = int(os.getenv("MAX_CONCURRENT_JOBS", "2").strip() or "2")
MAX_BOT_API_BYTES: int = int(os.getenv("MAX_BOT_API_BYTES", str(49 * 1024 * 1024)).strip())
ALLOWED_QUALITIES: tuple[str, ...] = ("360p", "480p", "720p", "1080p")
DEFAULT_QUALITY: str = "480p"
