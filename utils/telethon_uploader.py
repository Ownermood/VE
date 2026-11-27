import os
from typing import Callable, Optional
from telethon import TelegramClient


async def upload_large_video_telethon(
    api_id: int,
    api_hash: str,
    bot_token: str,
    chat_id: int,
    video_path: str,
    caption: str,
    thumb_path: Optional[str] = None,
    session_file: str = "bot_telethon_session",
    progress_cb: Optional[Callable[[str], None]] = None,
) -> None:
    if not api_id or not api_hash or not bot_token:
        raise RuntimeError("TELEGRAM_API_ID and TELEGRAM_API_HASH are required for files over 50 MB.")

    last_pct = [-1]

    def _on_prog(current: int, total: int) -> None:
        if progress_cb and total > 0:
            pct = int((current * 100) / total)
            if pct != last_pct[0] and (pct % 10 == 0 or pct == 100):
                last_pct[0] = pct
                progress_cb(f"Uploading via Telethon: {pct}%")

    client = TelegramClient(session_file, int(api_id), str(api_hash))
    await client.start(bot_token=bot_token)
    try:
        valid_thumb = thumb_path if (thumb_path and os.path.exists(thumb_path)) else None
        await client.send_file(
            entity=chat_id,
            file=video_path,
            caption=caption,
            parse_mode="html",
            thumb=valid_thumb,
            supports_streaming=True,
            progress_callback=_on_prog,
        )
    finally:
        await client.disconnect()
