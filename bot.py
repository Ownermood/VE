import asyncio, os, re, shutil
from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ApplicationBuilder, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters
from origin_core import DEFAULT_COURSE_ID, OriginSession

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WORK_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tmp")
MAX_BOT_API_BYTES = 49 * 1024 * 1024


def get_session(context: ContextTypes.DEFAULT_TYPE) -> OriginSession | None:
    return context.user_data.get("session")


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Origin Bot Ready.\n\n"
        "1. `/login email password [course_id]` se login karo (password message auto-delete ho jayega)\n"
        "2. `/course <course_id>` se batch/course badlo\n"
        "3. `/sections` se section-wise lectures dekho\n"
        "4. Ya seedha 24-hex `VIDEO_ID` bhejo",
        parse_mode="Markdown",
    )


async def login_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    parts = (update.message.text or "").split()
    try:
        await update.message.delete()
    except Exception:
        pass

    if len(parts) < 3:
        await update.effective_chat.send_message(
            "Format: `/login email password [course_id]`",
            parse_mode="Markdown",
        )
        return

    email = parts[1].strip()
    password = parts[2].strip()
    course_id = parts[3].strip() if len(parts) > 3 else DEFAULT_COURSE_ID

    status = await update.effective_chat.send_message("Logging in...")
    try:
        sess = await asyncio.to_thread(OriginSession, email, password, course_id)
        context.user_data["session"] = sess
        await status.edit_text(f"Login successful! Active Course: `{sess.course_id}`", parse_mode="Markdown")
    except Exception as e:
        await status.edit_text(f"Login failed: {e}")


async def course_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    parts = (update.message.text or "").split()
    if len(parts) < 2 or not re.fullmatch(r"[0-9a-fA-F]{24}", parts[1].strip()):
        await update.message.reply_text("Format: `/course <24_char_course_id>`", parse_mode="Markdown")
        return

    sess = get_session(context)
    if not sess:
        await update.message.reply_text("Pehle `/login email password` karo.", parse_mode="Markdown")
        return

    new_cid = parts[1].strip()
    status = await update.message.reply_text("Switching course...")
    try:
        updated = await asyncio.to_thread(OriginSession, sess.email, sess.password, new_cid)
        context.user_data["session"] = updated
        await status.edit_text(f"Course updated: `{new_cid}`", parse_mode="Markdown")
    except Exception as e:
        await status.edit_text(f"Course switch failed: {e}")


async def sections_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    sess = get_session(context)
    if not sess:
        await update.message.reply_text("Pehle `/login email password` karo.", parse_mode="Markdown")
        return

    status = await update.message.reply_text("Sections scan ho rahe hain...")
    sec_map = await asyncio.to_thread(sess.scan_sections_and_videos)
    if not sec_map:
        await status.edit_text("Sections nahi mile. Seedha 24-hex `VIDEO_ID` bhej do.", parse_mode="Markdown")
        return

    context.user_data["sections"] = sec_map
    sec_names = list(sec_map.keys())
    buttons = [
        [InlineKeyboardButton(f"{name[:30]} ({len(sec_map[name])})", callback_data=f"sec:{idx}")]
        for idx, name in enumerate(sec_names[:12])
    ]
    await status.edit_text("Sections choose karo:", reply_markup=InlineKeyboardMarkup(buttons))


async def process_and_send(sess: OriginSession, vid: str, sec_name: str, title: str, status_msg, chat_id: int, context: ContextTypes.DEFAULT_TYPE):
    job_dir = os.path.join(WORK_ROOT, f"{chat_id}_{vid}")
    loop = asyncio.get_running_loop()
    last_text = [""]

    def on_progress(msg: str):
        if msg != last_text[0]:
            last_text[0] = msg
            asyncio.run_coroutine_threadsafe(status_msg.edit_text(f"Processing `{vid}`...\n{msg}"), loop)

    try:
        mp4_path, resolved_title = await asyncio.to_thread(sess.build_lecture_mp4, vid, job_dir, on_progress)
        final_title = title or resolved_title
        size_bytes = os.path.getsize(mp4_path)
        caption = f"📚 {final_title}\n📂 {sec_name}\n🆔 `{vid}`"

        if size_bytes > MAX_BOT_API_BYTES:
            await status_msg.edit_text(
                f"File `{size_bytes // (1024*1024)} MB` ki hai (standard Bot API limit ~50 MB). "
                "Agle step mein Telethon uploader add karenge taaki 2 GB tak direct upload ho sake."
            )
            return

        await status_msg.edit_text("Uploading video...")
        with open(mp4_path, "rb") as vf:
            await context.bot.send_video(
                chat_id=chat_id,
                video=vf,
                caption=caption,
                parse_mode="Markdown",
                supports_streaming=True,
                read_timeout=180,
                write_timeout=180,
            )
        await status_msg.delete()
    except Exception as e:
        await status_msg.edit_text(f"Error (`{vid}`): {e}")
    finally:
        if os.path.exists(job_dir):
            shutil.rmtree(job_dir, ignore_errors=True)


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    sess = get_session(context)
    if not sess:
        await q.message.reply_text("Session expire ya missing hai. `/login email password` bhejo.", parse_mode="Markdown")
        return

    data = q.data or ""
    sec_map: dict[str, list[dict]] = context.user_data.get("sections", {})
    sec_names = list(sec_map.keys())

    if data.startswith("sec:"):
        s_idx = int(data.split(":", 1)[1])
        if s_idx < len(sec_names):
            sec_name = sec_names[s_idx]
            vids = sec_map[sec_name]
            buttons = [
                [InlineKeyboardButton(f"{i+1}. {v['title'][:32]}", callback_data=f"vid:{s_idx}:{i}")]
                for i, v in enumerate(vids[:12])
            ]
            await q.message.edit_text(f"📂 *{sec_name}*\nLecture choose karo:", reply_markup=InlineKeyboardMarkup(buttons), parse_mode="Markdown")

    elif data.startswith("vid:"):
        _, s_str, v_str = data.split(":")
        s_idx, v_idx = int(s_str), int(v_str)
        if s_idx < len(sec_names):
            sec_name = sec_names[s_idx]
            vids = sec_map.get(sec_name, [])
            if v_idx < len(vids):
                vid_obj = vids[v_idx]
                status_msg = await q.message.reply_text(f"Starting `{vid_obj['id']}`...", parse_mode="Markdown")
                await process_and_send(sess, vid_obj["id"], sec_name, vid_obj["title"], status_msg, q.message.chat_id, context)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    sess = get_session(context)
    if not sess:
        await update.message.reply_text("Pehle `/login email password` bhejo.", parse_mode="Markdown")
        return

    txt = (update.message.text or "").strip()
    m = re.search(r"\b([0-9a-fA-F]{24})\b", txt)
    if not m:
        await update.message.reply_text("24-hex `VIDEO_ID` bhejo ya `/sections` chalao.", parse_mode="Markdown")
        return

    vid = m.group(1)
    status_msg = await update.message.reply_text(f"Starting `{vid}`...", parse_mode="Markdown")
    await process_and_send(sess, vid, "Direct ID", vid, status_msg, update.message.chat_id, context)


def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN set karo (.env file mein)")
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("login", login_cmd))
    app.add_handler(CommandHandler("course", course_cmd))
    app.add_handler(CommandHandler("sections", sections_cmd))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.run_polling()


if __name__ == "__main__":
    main()
