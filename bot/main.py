"""Telegram admin bot: kunlik qoralama, tasdiqlash/tahrirlash, kanalga chiqarish."""
import asyncio
import logging
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from . import formatting as fmt
from .ai import Gemini, QuotaError
from .config import Config
from .pipeline import Pipeline
from .storage import Storage

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("soliq-bot")

cfg = Config()
store = Storage(cfg.db_path)
TZ = ZoneInfo(cfg.timezone)
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
gen_lock = asyncio.Lock()
pipeline: Pipeline | None = None


def today() -> str:
    return datetime.now(TZ).date().isoformat()


def admin_chat_id() -> int | None:
    v = store.get("admin_chat_id") or cfg.admin_chat_id
    return int(v) if v else None


def is_admin(update: Update) -> bool:
    user = update.effective_user
    chat = update.effective_chat
    if not user or not chat:
        return False
    if cfg.admin_chat_id and str(chat.id) == cfg.admin_chat_id:
        return True
    if cfg.admin_username and (user.username or "").lower() == cfg.admin_username.lower():
        return True
    saved = store.get("admin_chat_id")
    return bool(saved and str(chat.id) == saved)


def review_keyboard(draft_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Тасдиқлаш", callback_data=f"approve:{draft_id}"),
                InlineKeyboardButton("✏️ Таҳрирлаш", callback_data=f"edit:{draft_id}"),
            ],
            [
                InlineKeyboardButton("🔄 Бошқа янгилик", callback_data=f"new:{draft_id}"),
                InlineKeyboardButton("🚫 Бугун чиқарма", callback_data=f"skip:{draft_id}"),
            ],
        ]
    )


async def send_post(bot, chat_id, post_html: str, image_path: str | None, reply_markup=None) -> int:
    """Postni yuboradi (rasm bo'lsa rasm bilan). Oxirgi xabar id sini qaytaradi."""
    text_len = len(fmt.visible_text(post_html))
    if image_path:
        try:
            with open(image_path, "rb") as f:
                if text_len <= fmt.MAX_CAPTION_LEN:
                    m = await bot.send_photo(chat_id, f, caption=post_html, parse_mode=ParseMode.HTML,
                                             reply_markup=reply_markup)
                    return m.message_id
                await bot.send_photo(chat_id, f)
        except OSError:
            log.warning("image missing: %s", image_path)
    m = await bot.send_message(chat_id, post_html, parse_mode=ParseMode.HTML,
                               link_preview_options=NO_PREVIEW, reply_markup=reply_markup)
    return m.message_id


async def send_for_review(app: Application, draft_id: int, note: str = "") -> None:
    chat = admin_chat_id()
    d = store.get_draft(draft_id)
    if not chat or not d:
        return
    pub = cfg.publish_time.strftime("%H:%M")
    header = f"📝 <b>Бугунги пост қораламаси</b> (каналга {pub} да чиқади, тасдиқласангиз)"
    if d["revision"]:
        header = f"📝 <b>Таҳрирланган вариант #{d['revision']}</b>"
    if note:
        header += f"\n{note}"
    await app.bot.send_message(chat, header, parse_mode=ParseMode.HTML)
    mid = await send_post(app.bot, chat, d["post_html"], d["image_path"], review_keyboard(draft_id))
    store.update_draft(draft_id, admin_message_id=mid)
    await app.bot.send_message(
        chat,
        "Аниқ ўзгартириш керак бўлса, шунчаки матн ёзиб юборинг (масалан: «қисқароқ қил, сарлавҳани ўзгартир»).",
    )


def qc_note(issues: list[str]) -> str:
    if not issues:
        return "✅ Сифат назоратидан ўтди."
    return "⚠️ Сифат назорати изоҳлари:\n• " + "\n• ".join(issues[:5])


async def notify_admin(app: Application, text: str) -> None:
    chat = admin_chat_id()
    if chat:
        await app.bot.send_message(chat, text, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW)
    else:
        log.warning("Admin chat unknown; message dropped: %s", text)


# ---------------- jarayonlar ----------------
async def prepare_draft(app: Application, exclude_urls: set[str] | None = None) -> None:
    if gen_lock.locked():
        await notify_admin(app, "⏳ Пост аллақачон тайёрланмоқда, бироз кутинг.")
        return
    async with gen_lock:
        try:
            draft = await pipeline.generate(exclude_urls=exclude_urls)
        except QuotaError:
            log.exception("quota")
            await notify_admin(app, "❗️ Gemini'нинг бепул кунлик лимити тугади. Лимит ҳар куни янгиланади (Тошкент вақти билан тахминан 13:00 да), кейин /test билан қайта уриниб кўринг.")
            return
        except Exception as e:
            log.exception("generate failed")
            await notify_admin(app, f"❗️ Бугунги постни тайёрлаб бўлмади: {e}\n/test буйруғи билан қайта уриниб кўринг.")
            return
        draft_id = store.create_draft(today(), draft.post_html, draft.news, draft.image_path)
        await send_for_review(app, draft_id, qc_note(draft.qc_notes))


async def publish_draft(app: Application, draft_id: int) -> bool:
    d = store.get_draft(draft_id)
    if not d or d["status"] in ("published", "skipped"):
        return False
    await send_post(app.bot, cfg.channel_id, d["post_html"], d["image_path"])
    store.update_draft(draft_id, status="published")
    store.mark_used(d["news"]["url"], d["news"].get("title", ""))
    await notify_admin(app, "📢 Пост каналга жойланди.")
    return True


async def job_review(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await prepare_draft(ctx.application)


async def job_publish(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    app = ctx.application
    d = store.active_draft(today())
    if not d:
        await notify_admin(app, "ℹ️ Бугун учун тайёр пост йўқ, каналга ҳеч нарса чиқмади.")
        return
    if d["status"] == "approved" or cfg.auto_publish_if_no_answer:
        try:
            await publish_draft(app, d["id"])
        except Exception as e:
            log.exception("publish failed")
            await notify_admin(app, f"❗️ Каналга чиқаришда хато: {e}\nБот каналда админ эканини текширинг.")
    else:
        await notify_admin(app, "⏰ Пост тасдиқланмагани учун каналга чиқмади. «✅ Тасдиқлаш» босилса, дарров чиқади.")


def past_publish_time() -> bool:
    return datetime.now(TZ).time() >= cfg.publish_time


# ---------------- handlerlar ----------------
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        await update.message.reply_text("Бу бот шахсий.")
        return
    store.set("admin_chat_id", str(update.effective_chat.id))
    r = cfg.review_time.strftime("%H:%M")
    p = cfg.publish_time.strftime("%H:%M")
    await update.message.reply_text(
        "Ассалому алайкум! Бот ишга тушди.\n\n"
        f"Ҳар куни {r} да сизга пост қораламаси келади, тасдиқласангиз {p} да {cfg.channel_id} каналига чиқади.\n\n"
        "Буйруқлар:\n"
        "/test — ҳозироқ қоралама тайёрлаш\n"
        "/status — бугунги ҳолат\n"
        "/publish — бугунги постни ҳозир каналга чиқариш\n"
        "/sources — манба сайтлар очилаётганини текшириш"
    )


async def cmd_test(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        return
    store.set("admin_chat_id", str(update.effective_chat.id))
    await update.message.reply_text("🔎 Янгиликлар қидирилмоқда, пост тайёрланмоқда (1–3 дақиқа)...")
    ctx.application.create_task(prepare_draft(ctx.application))


async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        return
    d = store.active_draft(today())
    names = {"pending": "тасдиқ кутилмоқда", "approved": "тасдиқланган"}
    st = names.get(d["status"], d["status"]) if d else "қоралама йўқ"
    await update.message.reply_text(
        f"Бугун: {st}\nҚоралама: {cfg.review_time:%H:%M}, чиқариш: {cfg.publish_time:%H:%M} ({cfg.timezone})"
    )


async def cmd_sources(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        return
    await update.message.reply_text("🔎 Манбалар текширилмоқда...")
    report: dict = {}
    links = await pipeline.listing_links(report)
    lines = []
    for page, n in report.items():
        lines.append(f"{'❌' if n is None else '✅'} {page} — {'очилмади' if n is None else f'{n} та ҳавола'}")
    lines.append(f"\nЖами: {len(links)} та янгилик ҳаволаси")
    for l in links[:5]:
        lines.append(f"• {l['title'][:90]}")
    await update.message.reply_text("\n".join(lines), link_preview_options=NO_PREVIEW)


async def cmd_publish(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        return
    d = store.active_draft(today())
    if not d:
        await update.message.reply_text("Бугун учун қоралама йўқ. /test билан тайёрланг.")
        return
    await publish_draft(ctx.application, d["id"])


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not is_admin(update):
        await q.answer("Рухсат йўқ")
        return
    action, _, sid = q.data.partition(":")
    draft_id = int(sid)
    d = store.get_draft(draft_id)
    if not d or d["status"] in ("published", "skipped"):
        await q.answer("Бу қоралама энди фаол эмас")
        return
    await q.answer()
    await q.edit_message_reply_markup(reply_markup=None)
    app = ctx.application

    if action == "approve":
        store.update_draft(draft_id, status="approved")
        if past_publish_time() and d["day"] == today():
            await publish_draft(app, draft_id)
        else:
            await notify_admin(app, f"✅ Тасдиқланди. Пост {cfg.publish_time:%H:%M} да каналга чиқади.")
    elif action == "edit":
        await notify_admin(app, "✏️ Пост қайта ёзилмоқда...")
        app.create_task(revise_draft(app, draft_id, None))
    elif action == "new":
        await notify_admin(app, "🔄 Бошқа янгилик қидирилмоқда...")
        app.create_task(prepare_draft(app, exclude_urls={d["news"]["url"]}))
    elif action == "skip":
        store.update_draft(draft_id, status="skipped")
        await notify_admin(app, "🚫 Бугун пост чиқмайди.")


async def revise_draft(app: Application, draft_id: int, note: str | None) -> None:
    d = store.get_draft(draft_id)
    if not d:
        return
    async with gen_lock:
        try:
            new = await pipeline.revise(d["post_html"], d["news"], note)
        except Exception as e:
            log.exception("revise failed")
            await notify_admin(app, f"❗️ Қайта ёзишда хато: {e}")
            await send_for_review(app, draft_id)
            return
    store.update_draft(draft_id, post_html=new.post_html, status="pending", revision=d["revision"] + 1)
    await send_for_review(app, draft_id, qc_note(new.qc_notes))


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin matn yozsa — faol qoralamani shu ko'rsatma bo'yicha tahrirlaymiz."""
    if not is_admin(update):
        return
    d = store.active_draft(today())
    if not d:
        await update.message.reply_text("Ҳозир таҳрирлаш учун қоралама йўқ. /test билан янгисини тайёрланг.")
        return
    await update.message.reply_text("✏️ Кўрсатмангиз бўйича қайта ёзилмоқда...")
    ctx.application.create_task(revise_draft(ctx.application, d["id"], update.message.text))


async def on_error(update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    log.exception("handler error", exc_info=ctx.error)


def main() -> None:
    global pipeline
    problems = cfg.validate()
    if problems:
        print("Sozlamalar to'liq emas: " + ", ".join(problems) + ". .env faylini to'ldiring.", file=sys.stderr)
        sys.exit(1)
    pipeline = Pipeline(cfg, store, Gemini(cfg.gemini_api_key, cfg.text_model, cfg.image_model, cfg.fallback_models))

    app = Application.builder().token(cfg.bot_token).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("test", cmd_test))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("publish", cmd_publish))
    app.add_handler(CommandHandler("sources", cmd_sources))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE, on_text))
    app.add_error_handler(on_error)

    jq = app.job_queue
    jq.run_daily(job_review, time=cfg.review_time.replace(tzinfo=TZ), name="review")
    jq.run_daily(job_publish, time=cfg.publish_time.replace(tzinfo=TZ), name="publish")
    log.info("Bot started. Review %s, publish %s %s", cfg.review_time, cfg.publish_time, cfg.timezone)
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
