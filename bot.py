import asyncio
import logging
import os
import re
import tempfile
from typing import Any, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from config import ALLOWED_QUALITIES, BOT_TOKEN, MAX_BOT_API_BYTES, WORK_ROOT
from core.origin_client import OriginClient
from core.queue_manager import TaskQueueManager, cleanup_dir
from db.database import DatabaseManager
from utils.caption import format_video_caption
from utils.thumbnail import (
    clear_custom_thumbnail,
    download_valid_thumbnail,
    get_custom_thumbnail,
    save_custom_thumbnail,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("BatchManagerBot")

db = DatabaseManager()
queue = TaskQueueManager()
runtime_clients: dict[int, OriginClient] = {}
client_lock = asyncio.Lock()


def is_authorized_user(user_id: Optional[int]) -> bool:
    if not user_id:
        return False
    return db.is_approved(user_id)


async def get_client_for_user(user_id: int, force_refresh: bool = False) -> Optional[OriginClient]:
    async with client_lock:
        if not force_refresh and user_id in runtime_clients:
            return runtime_clients[user_id]
        rec = db.get_session_record(user_id)
        if not rec:
            return None
        client = await asyncio.to_thread(
            OriginClient,
            rec["email"],
            rec["password"],
            rec["active_course_id"] or None,
        )
        runtime_clients[user_id] = client
        return client


def _batches_keyboard(batches: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    rows = []
    for idx, b in enumerate(batches[:15]):
        label = f"{idx + 1}. {b['title'][:40]}"
        rows.append([InlineKeyboardButton(label, callback_data=f"batch:{idx}")])
    rows.append([InlineKeyboardButton("Refresh Batches", callback_data="refresh_batches")])
    rows.append([InlineKeyboardButton("Settings", callback_data="open_settings")])
    return InlineKeyboardMarkup(rows)


def _sections_keyboard(sec_names: list[str], sec_map: dict[str, list[dict[str, Any]]]) -> InlineKeyboardMarkup:
    rows = []
    for idx, name in enumerate(sec_names[:16]):
        count = len(sec_map[name])
        rows.append([InlineKeyboardButton(f"{name[:28]} ({count} Lectures)", callback_data=f"sec:{idx}")])
    rows.append([
        InlineKeyboardButton("Change Batch", callback_data="open_batches"),
        InlineKeyboardButton("Settings", callback_data="open_settings"),
    ])
    return InlineKeyboardMarkup(rows)


def _lectures_keyboard(
    s_idx: int,
    vids: list[dict[str, Any]],
    multi_mode: bool,
    selected_ids: set[str],
) -> InlineKeyboardMarkup:
    rows = []
    for i, v in enumerate(vids[:15]):
        vid = v["id"]
        if multi_mode:
            prefix = "[x] " if vid in selected_ids else "[ ] "
        else:
            prefix = f"{i + 1:02d}. "
        dur = f" ({v['duration']})" if v.get("duration") else ""
        rows.append([InlineKeyboardButton(f"{prefix}{v['title'][:28]}{dur}", callback_data=f"vid:{s_idx}:{i}")])

    rows.append([InlineKeyboardButton(f"Download Full Section ({len(vids)})", callback_data=f"dlsec:{s_idx}")])
    if multi_mode:
        rows.append([
            InlineKeyboardButton(f"Download Selected ({len(selected_ids)})", callback_data=f"dlsel:{s_idx}"),
            InlineKeyboardButton("Cancel Multi", callback_data=f"multi:{s_idx}:0"),
        ])
    else:
        rows.append([InlineKeyboardButton("Multi-Select", callback_data=f"multi:{s_idx}:1")])
    rows.append([InlineKeyboardButton("Back to Sections", callback_data="back_sec")])
    return InlineKeyboardMarkup(rows)


def _settings_keyboard(user_id: int) -> InlineKeyboardMarkup:
    st = db.get_user_settings(user_id)
    thumb_state = "ON" if st["send_thumbnail"] else "OFF"
    retry_state = "ON" if st["auto_retry"] else "OFF"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"Video Quality: {st['video_quality']}", callback_data="set_quality_menu")],
        [InlineKeyboardButton(f"Extracted By: {st['extracted_by'][:24]}", callback_data="set_prompt:extracted_by")],
        [InlineKeyboardButton(f"Footer Link: {st['footer_url'][:24]}", callback_data="set_prompt:footer_url")],
        [
            InlineKeyboardButton(f"Thumbnail: {thumb_state}", callback_data="toggle_thumb"),
            InlineKeyboardButton(f"Auto-Retry: {retry_state}", callback_data="toggle_retry"),
        ],
        [InlineKeyboardButton("Session & History", callback_data="session_info")],
        [InlineKeyboardButton("Back to Batches", callback_data="open_batches")],
    ])


def _quality_keyboard(current_q: str) -> InlineKeyboardMarkup:
    buttons = []
    for q in ALLOWED_QUALITIES:
        mark = " (Default)" if q == "480p" else ""
        active = " *" if q == current_q else ""
        buttons.append([InlineKeyboardButton(f"{q}{mark}{active}", callback_data=f"set_q:{q}")])
    buttons.append([InlineKeyboardButton("Back to Settings", callback_data="open_settings")])
    return InlineKeyboardMarkup(buttons)


async def _show_batches(user_id: int, target_msg: Any, context: ContextTypes.DEFAULT_TYPE, force_refresh: bool = False) -> None:
    try:
        client = await get_client_for_user(user_id, force_refresh=force_refresh)
        if not client:
            await target_msg.reply_text("Please log in first using /login email password.")
            return

        cache_key = f"{user_id}:batches"
        batches = None if force_refresh else db.get_cached(cache_key)
        if not batches:
            batches = await asyncio.to_thread(client.discover_batches)
            db.set_cached(cache_key, batches, ttl_seconds=600)

        context.user_data["batches"] = batches
        if not batches:
            await target_msg.reply_text("No batches were found for this account.")
            return

        if not client.course_id:
            client.course_id = batches[0]["id"]
            db.set_active_course(user_id, batches[0]["id"], batches[0].get("title", ""))

        lines = ["Available Batches\n"]
        for idx, b in enumerate(batches[:15], start=1):
            lines.append(f"{idx}. {b['title']}")
        lines.append("\nSelect a batch below:")
        text = "\n".join(lines)
        kb = _batches_keyboard(batches)

        st = db.get_user_settings(user_id)
        first_thumb_url = next((b.get("thumbnail") for b in batches if b.get("thumbnail")), "")
        if st["send_thumbnail"] and first_thumb_url and not hasattr(target_msg, "edit_text"):
            with tempfile.TemporaryDirectory() as td:
                tpath = os.path.join(td, "batch_thumb.jpg")
                valid_t = await asyncio.to_thread(download_valid_thumbnail, first_thumb_url, tpath, client.opener)
                if valid_t:
                    try:
                        with open(valid_t, "rb") as tf:
                            await target_msg.reply_photo(photo=tf, caption=text, reply_markup=kb)
                        return
                    except Exception:
                        pass

        if hasattr(target_msg, "edit_text"):
            try:
                await target_msg.edit_text(text, reply_markup=kb)
                return
            except Exception:
                pass
        await target_msg.reply_text(text, reply_markup=kb)
    except Exception as exc:
        logger.exception("Failed loading batches for user %s: %s", user_id, exc)
        await target_msg.reply_text(f"Unable to load batches right now: {exc}")


async def _perform_login(user_id: int, email: str, password: str, status_msg: Any, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        client = await asyncio.to_thread(OriginClient, email, password, None)
        batches = await asyncio.to_thread(client.discover_batches)
        first_id = batches[0]["id"] if batches else ""
        first_title = batches[0]["title"] if batches else ""
        if first_id:
            client.course_id = first_id
        async with client_lock:
            runtime_clients[user_id] = client
        db.save_session(user_id, email, password, first_id, first_title)
        db.clear_cache_prefix(f"{user_id}:")
        db.set_cached(f"{user_id}:batches", batches, ttl_seconds=600)
        context.user_data.pop("login_step", None)
        context.user_data.pop("pending_email", None)
        context.user_data["batches"] = batches
        await status_msg.delete()
        await _show_batches(user_id, status_msg.chat if hasattr(status_msg, "chat") else status_msg, context, force_refresh=False)
    except Exception as exc:
        context.user_data.pop("login_step", None)
        context.user_data.pop("pending_email", None)
        logger.warning("Login failed for user %s: %s", user_id, exc)
        try:
            await status_msg.edit_text(f"Authentication failed: {exc}")
        except Exception:
            pass


async def _show_sections(user_id: int, target_msg: Any, context: ContextTypes.DEFAULT_TYPE, force_refresh: bool = False) -> None:
    try:
        client = await get_client_for_user(user_id)
        if not client:
            await target_msg.reply_text("Please log in first using /login email password.")
            return

        if not client.course_id:
            batches = await asyncio.to_thread(client.discover_batches)
            if batches:
                client.course_id = batches[0]["id"]
                db.set_active_course(user_id, batches[0]["id"], batches[0].get("title", ""))

        cache_key = f"{user_id}:catalog:{client.course_id}"
        catalog = None if force_refresh else db.get_cached(cache_key)
        if not catalog:
            catalog = await asyncio.to_thread(client.scan_catalog)
            db.set_cached(cache_key, catalog, ttl_seconds=900)

        batch_name = catalog.get("batch_name") or "Selected Batch"
        db.set_active_course(user_id, client.course_id, batch_name)
        sec_map: dict[str, list[dict[str, Any]]] = catalog.get("sections") or {}
        context.user_data["catalog"] = catalog
        context.user_data["sections"] = sec_map
        context.user_data["selected"] = set()

        if not sec_map:
            await target_msg.reply_text(f"{batch_name}\n\nNo sections found in this batch.")
            return

        sec_names = list(sec_map.keys())
        total_lectures = sum(len(v) for v in sec_map.values())
        text = (
            f"{batch_name}\n"
            f"Sections: {len(sec_names)} | Lectures: {total_lectures}\n\n"
            "Select a subject or section:"
        )
        kb = _sections_keyboard(sec_names, sec_map)
        if hasattr(target_msg, "edit_text"):
            try:
                await target_msg.edit_text(text, reply_markup=kb)
                return
            except Exception:
                pass
        await target_msg.reply_text(text, reply_markup=kb)
    except Exception as exc:
        logger.exception("Failed scanning sections for user %s: %s", user_id, exc)
        await target_msg.reply_text(f"Unable to load sections: {exc}")


async def _execute_single_download(
    user_id: int,
    chat_id: int,
    seq_index: int,
    lecture: dict[str, Any],
    section_name: str,
    batch_name: str,
    status_msg: Any,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    vid = lecture["id"]
    title = lecture.get("title") or "Lecture"
    topic = lecture.get("topic") or title
    st = db.get_user_settings(user_id)
    req_quality = st["video_quality"]
    max_attempts = 3 if st["auto_retry"] else 1
    job_dir = os.path.join(WORK_ROOT, f"u{user_id}_{vid}_{seq_index}")

    loop = asyncio.get_running_loop()
    last_progress = [""]

    def on_progress(msg: str) -> None:
        if msg != last_progress[0]:
            last_progress[0] = msg
            asyncio.run_coroutine_threadsafe(
                status_msg.edit_text(f"[{seq_index:03d}] {title}\n{msg}"),
                loop,
            )

    try:
        media: Optional[dict[str, Any]] = None
        last_err: Optional[Exception] = None
        for attempt in range(1, max_attempts + 1):
            try:
                client = await get_client_for_user(user_id, force_refresh=(attempt > 1))
                if not client:
                    raise RuntimeError("Active session not found.")
                media = await asyncio.to_thread(client.prepare_lecture_media, vid, job_dir, req_quality, on_progress)
                break
            except Exception as exc:
                last_err = exc
                if attempt < max_attempts:
                    await status_msg.edit_text(f"[{seq_index:03d}] {title}\nRetrying ({attempt}/{max_attempts})...")
                    await asyncio.sleep(2 * attempt)

        if not media:
            raise last_err or RuntimeError("Download preparation failed.")

        mp4_path = media["mp4_path"]
        if st["send_thumbnail"]:
            thumb_path = get_custom_thumbnail(user_id) or media.get("thumb_path")
        else:
            thumb_path = None
        size_bytes = os.path.getsize(mp4_path)

        if size_bytes > MAX_BOT_API_BYTES:
            size_mb = size_bytes // (1024 * 1024)
            db.add_history(user_id, vid, title, section_name, batch_name, media["quality"], "Skipped (>Limit)", f"{size_mb} MB")
            await status_msg.edit_text(
                f"{title}\nFile size is {size_mb} MB, which exceeds the standard Bot API upload limit."
            )
            return

        caption = format_video_caption(
            index=seq_index,
            title=media["title"],
            topic=media["topic"],
            batch_name=batch_name,
            extracted_by=st["extracted_by"],
            footer_url=st["footer_url"],
            footer_label=st["footer_label"],
        )

        await status_msg.edit_text(f"[{seq_index:03d}] {title}\nUploading video...")
        with open(mp4_path, "rb") as vf:
            thumb_fh = open(thumb_path, "rb") if (thumb_path and os.path.exists(thumb_path)) else None
            try:
                await context.bot.send_video(
                    chat_id=chat_id,
                    video=vf,
                    thumbnail=thumb_fh,
                    caption=caption,
                    parse_mode="HTML",
                    supports_streaming=True,
                    read_timeout=180,
                    write_timeout=180,
                )
            finally:
                if thumb_fh:
                    thumb_fh.close()

        db.add_history(user_id, vid, title, section_name, batch_name, media["quality"], "Completed")
        try:
            await status_msg.delete()
        except Exception:
            pass
    except Exception as exc:
        logger.warning("Task failed for user %s, lecture %s: %s", user_id, vid, exc)
        db.add_history(user_id, vid, title, section_name, batch_name, req_quality, "Failed", str(exc))
        await status_msg.edit_text(f"[{seq_index:03d}] {title}\nFailed: {exc}")
    finally:
        cleanup_dir(job_dir)


async def _enqueue_lectures(
    user_id: int,
    chat_id: int,
    lectures: list[dict[str, Any]],
    section_name: str,
    batch_name: str,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    total = len(lectures)
    for offset, lec in enumerate(lectures, start=1):
        vid = lec["id"]
        title = lec.get("title") or "Lecture"
        status_msg = await context.bot.send_message(
            chat_id=chat_id,
            text=f"Queued [{offset}/{total}]: {title}",
        )

        async def _dup_cb(msg=status_msg, t=title) -> None:
            await msg.edit_text(f"{t} is already in the active download queue.")

        async def _job(
            idx=offset,
            item=lec,
            sec=section_name,
            bname=batch_name,
            st_msg=status_msg,
        ) -> None:
            await _execute_single_download(user_id, chat_id, idx, item, sec, bname, st_msg, context)

        await queue.submit(user_id, vid, _job, on_duplicate=_dup_cb)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not is_authorized_user(user.id):
        return
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("Login", callback_data="start_login")],
        [InlineKeyboardButton("My Batches", callback_data="open_batches"), InlineKeyboardButton("Sections", callback_data="back_sec")],
        [InlineKeyboardButton("Settings", callback_data="open_settings")],
    ])
    await update.message.reply_text(
        "Batch Manager Ready\n\n"
        "1. Sign in with /login email password\n"
        "2. Select your batch automatically from the list\n"
        "3. Browse sections and lectures to download",
        reply_markup=kb,
    )


async def cmd_login(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not is_authorized_user(user.id):
        return

    raw_text = update.message.text or ""
    parts = raw_text.split()
    try:
        await update.message.delete()
    except Exception:
        pass

    if len(parts) < 3:
        context.user_data["login_step"] = "await_email"
        await update.effective_chat.send_message("Enter your account email address:")
        return

    email = parts[1].strip()
    password = parts[2]
    status = await update.effective_chat.send_message("Signing in and loading your batches...")
    await _perform_login(user.id, email, password, status, context)


async def cmd_batches(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not is_authorized_user(user.id):
        return
    await _show_batches(user.id, update.message, context)


async def cmd_sections(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not is_authorized_user(user.id):
        return
    await _show_sections(user.id, update.message, context)


async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not is_authorized_user(user.id):
        return
    await update.message.reply_text("User Settings", reply_markup=_settings_keyboard(user.id))


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not db.is_owner(user.id):
        return

    parts = (update.message.text or "").split()
    if len(parts) < 2:
        await update.message.reply_text(
            "Admin Commands:\n"
            "/admin NAME UID\n"
            "/admin remove UID\n"
            "/admin list"
        )
        return

    sub = parts[1].strip()
    if sub.lower() == "list":
        users = db.list_approved_users()
        if not users:
            await update.message.reply_text("APPROVED USERS\n\nNo approved users found.")
            return
        lines = ["APPROVED USERS\n"]
        for i, u in enumerate(users, start=1):
            lines.append(f"{i}. {u['label']}\n   UID: {u['user_id']}\n   Status: {u['status']}\n")
        await update.message.reply_text("\n".join(lines).strip())
        return

    if sub.lower() == "remove":
        if len(parts) < 3 or not parts[2].strip().isdigit():
            await update.message.reply_text("Usage: /admin remove UID")
            return
        target_uid = int(parts[2].strip())
        if db.is_owner(target_uid):
            await update.message.reply_text("Owner access cannot be removed.")
            return
        removed = db.remove_user(target_uid)
        async with client_lock:
            runtime_clients.pop(target_uid, None)
        if removed:
            await update.message.reply_text(f"Access revoked for UID {target_uid}.")
        else:
            await update.message.reply_text(f"UID {target_uid} was not in approved users.")
        return

    if len(parts) < 3 or not parts[-1].strip().isdigit():
        await update.message.reply_text("Usage: /admin NAME UID")
        return

    target_uid = int(parts[-1].strip())
    label = " ".join(parts[1:-1]).strip() or "Approved User"
    db.approve_user(target_uid, label)
    await update.message.reply_text(f"Approved {label} (UID: {target_uid}).")


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    user = update.effective_user
    if not user or not is_authorized_user(user.id):
        return

    await q.answer()
    data = q.data or ""
    user_id = user.id

    if data == "start_login":
        context.user_data["login_step"] = "await_email"
        await q.message.reply_text("Enter your account email address:")
        return

    if data == "open_batches":
        await _show_batches(user_id, q.message, context, force_refresh=False)
        return

    if data == "refresh_batches":
        await _show_batches(user_id, q.message, context, force_refresh=True)
        return

    if data.startswith("batch:"):
        b_idx = int(data.split(":", 1)[1])
        batches = context.user_data.get("batches") or []
        if 0 <= b_idx < len(batches):
            chosen = batches[b_idx]
            client = await get_client_for_user(user_id)
            if not client:
                await q.message.reply_text("Please log in first using /login email password.")
                return
            await asyncio.to_thread(client.select_batch, chosen["id"], chosen.get("title", ""))
            async with client_lock:
                runtime_clients[user_id] = client
            db.set_active_course(user_id, chosen["id"], chosen.get("title", ""))
            await _show_sections(user_id, q.message, context, force_refresh=False)
        return

    if data == "back_sec":
        await _show_sections(user_id, q.message, context, force_refresh=False)
        return

    sec_map: dict[str, list[dict[str, Any]]] = context.user_data.get("sections") or {}
    sec_names = list(sec_map.keys())
    multi_mode = bool(context.user_data.get("multi_mode", False))
    selected_ids: set[str] = context.user_data.setdefault("selected", set())
    batch_name = (context.user_data.get("catalog") or {}).get("batch_name") or "Selected Batch"

    if data.startswith("sec:"):
        s_idx = int(data.split(":", 1)[1])
        if 0 <= s_idx < len(sec_names):
            sec_name = sec_names[s_idx]
            vids = sec_map[sec_name]
            await q.message.edit_text(
                f"{batch_name}\nSection: {sec_name} ({len(vids)} lectures)",
                reply_markup=_lectures_keyboard(s_idx, vids, multi_mode, selected_ids),
            )
        return

    if data.startswith("multi:"):
        _, s_str, flag_str = data.split(":")
        s_idx = int(s_str)
        multi_mode = flag_str == "1"
        context.user_data["multi_mode"] = multi_mode
        if not multi_mode:
            selected_ids.clear()
        if 0 <= s_idx < len(sec_names):
            sec_name = sec_names[s_idx]
            vids = sec_map[sec_name]
            await q.message.edit_text(
                f"{batch_name}\nSection: {sec_name} ({len(vids)} lectures)",
                reply_markup=_lectures_keyboard(s_idx, vids, multi_mode, selected_ids),
            )
        return

    if data.startswith("vid:"):
        _, s_str, v_str = data.split(":")
        s_idx, v_idx = int(s_str), int(v_str)
        if 0 <= s_idx < len(sec_names):
            sec_name = sec_names[s_idx]
            vids = sec_map.get(sec_name, [])
            if 0 <= v_idx < len(vids):
                lec = vids[v_idx]
                vid = lec["id"]
                if multi_mode:
                    if vid in selected_ids:
                        selected_ids.remove(vid)
                    else:
                        selected_ids.add(vid)
                    await q.message.edit_reply_markup(
                        reply_markup=_lectures_keyboard(s_idx, vids, multi_mode, selected_ids)
                    )
                else:
                    await _enqueue_lectures(user_id, q.message.chat_id, [lec], sec_name, batch_name, context)
        return

    if data.startswith("dlsec:"):
        s_idx = int(data.split(":", 1)[1])
        if 0 <= s_idx < len(sec_names):
            sec_name = sec_names[s_idx]
            vids = sec_map.get(sec_name, [])
            await _enqueue_lectures(user_id, q.message.chat_id, vids, sec_name, batch_name, context)
        return

    if data.startswith("dlsel:"):
        s_idx = int(data.split(":", 1)[1])
        if 0 <= s_idx < len(sec_names):
            sec_name = sec_names[s_idx]
            vids = sec_map.get(sec_name, [])
            chosen = [v for v in vids if v["id"] in selected_ids]
            if not chosen:
                await q.message.reply_text("No lectures selected.")
                return
            context.user_data["multi_mode"] = False
            context.user_data["selected"] = set()
            await _enqueue_lectures(user_id, q.message.chat_id, chosen, sec_name, batch_name, context)
        return

    if data == "open_settings":
        await q.message.edit_text("User Settings", reply_markup=_settings_keyboard(user_id))
        return

    if data == "set_quality_menu":
        st = db.get_user_settings(user_id)
        await q.message.edit_text("Select Video Quality:", reply_markup=_quality_keyboard(st["video_quality"]))
        return

    if data.startswith("set_q:"):
        chosen_q = data.split(":", 1)[1]
        if chosen_q in ALLOWED_QUALITIES:
            db.update_user_settings(user_id, video_quality=chosen_q)
        await q.message.edit_text("User Settings", reply_markup=_settings_keyboard(user_id))
        return

    if data.startswith("set_prompt:"):
        field = data.split(":", 1)[1]
        context.user_data["setting_field"] = field
        prompt_text = (
            "Enter the Extracted By name to display in captions:"
            if field == "extracted_by"
            else "Enter the Telegram footer link URL (e.g., https://t.me/YourChannel):"
        )
        await q.message.reply_text(prompt_text)
        return

    if data == "set_custom_thumb":
        context.user_data["awaiting_custom_thumb"] = True
        await q.message.reply_text("Apni custom thumbnail photo bhejo.")
        return

    if data == "clear_custom_thumb":
        context.user_data.pop("awaiting_custom_thumb", None)
        removed = clear_custom_thumbnail(user_id)
        msg = "Custom thumbnail hata di gayi hai." if removed else "Koi custom thumbnail set nahi thi."
        await q.message.reply_text(msg, reply_markup=_settings_keyboard(user_id))
        return

    if data == "toggle_thumb":
        st = db.get_user_settings(user_id)
        db.update_user_settings(user_id, send_thumbnail=not st["send_thumbnail"])
        await q.message.edit_reply_markup(reply_markup=_settings_keyboard(user_id))
        return

    if data == "toggle_retry":
        st = db.get_user_settings(user_id)
        db.update_user_settings(user_id, auto_retry=not st["auto_retry"])
        await q.message.edit_reply_markup(reply_markup=_settings_keyboard(user_id))
        return

    if data == "session_info":
        rec = db.get_session_record(user_id)
        hist = db.get_history(user_id, limit=5)
        batch_label = (rec or {}).get("active_batch_name") or "Not selected"
        hist_lines = [
            f"- {h['title'][:30]} [{h['quality']}] - {h['status']}"
            for h in hist
        ] or ["No recent downloads."]
        info_text = (
            f"Session & Recent History\n\n"
            f"Authenticated: {'Yes' if rec else 'No'}\n"
            f"Active Batch: {batch_label}\n\n"
            f"Recent Activity:\n" + "\n".join(hist_lines)
        )
        await q.message.reply_text(info_text)
        return


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not is_authorized_user(user.id):
        return

    user_id = user.id
    txt = (update.message.text or "").strip()
    step = context.user_data.get("login_step")

    if step == "await_email":
        context.user_data["pending_email"] = txt
        context.user_data["login_step"] = "await_password"
        await update.message.reply_text("Enter your password (the message will be removed automatically):")
        return

    if step == "await_password":
        email = context.user_data.get("pending_email", "")
        password = txt
        try:
            await update.message.delete()
        except Exception:
            pass
        status = await update.effective_chat.send_message("Signing in and loading your batches...")
        await _perform_login(user_id, email, password, status, context)
        return

    setting_field = context.user_data.get("setting_field")
    if setting_field == "extracted_by":
        context.user_data.pop("setting_field", None)
        db.update_user_settings(user_id, extracted_by=txt[:80] or "CLAT OWNER")
        await update.message.reply_text("Updated Extracted By preference.", reply_markup=_settings_keyboard(user_id))
        return

    if setting_field == "footer_url":
        context.user_data.pop("setting_field", None)
        if txt.startswith("https://") or txt.startswith("http://"):
            db.update_user_settings(user_id, footer_url=txt[:160])
            await update.message.reply_text("Updated Telegram footer link.", reply_markup=_settings_keyboard(user_id))
        else:
            await update.message.reply_text("Please provide a valid http:// or https:// URL.", reply_markup=_settings_keyboard(user_id))
        return

    m = re.search(r"\b([0-9a-fA-F]{24})\b", txt)
    if m:
        vid = m.group(1)
        sec_map: dict[str, list[dict[str, Any]]] = context.user_data.get("sections") or {}
        batch_name = (context.user_data.get("catalog") or {}).get("batch_name") or "Selected Batch"
        matched_sec = "Selected Batch"
        matched_lec = {"id": vid, "title": "Lecture", "topic": "Lecture"}
        for sname, items in sec_map.items():
            for it in items:
                if it["id"] == vid:
                    matched_sec = sname
                    matched_lec = it
                    break
        await _enqueue_lectures(user_id, update.message.chat_id, [matched_lec], matched_sec, batch_name, context)
        return

    await update.message.reply_text("Use /batches, /sections, or /settings to navigate.")


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not is_authorized_user(user.id):
        return
    if not context.user_data.get("awaiting_custom_thumb"):
        return
    photos = update.message.photo if update.message else None
    if not photos:
        return
    context.user_data.pop("awaiting_custom_thumb", None)
    with tempfile.TemporaryDirectory() as td:
        raw_path = os.path.join(td, "upload.jpg")
        tg_file = await photos[-1].get_file()
        await tg_file.download_to_drive(custom_path=raw_path)
        save_custom_thumbnail(user.id, raw_path)
    await update.message.reply_text("Custom thumbnail set ho gayi hai!", reply_markup=_settings_keyboard(user.id))


def build_application() -> Application:
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is required in environment.")
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("login", cmd_login))
    app.add_handler(CommandHandler("batches", cmd_batches))
    app.add_handler(CommandHandler("sections", cmd_sections))
    app.add_handler(CommandHandler("settings", cmd_settings))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.PHOTO, on_photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    return app


def main() -> None:
    app = build_application()
    logger.info("Starting Batch Manager Bot...")
    app.run_polling(drop_pending_updates=False)


if __name__ == "__main__":
    main()
