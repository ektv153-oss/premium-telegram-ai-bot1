import os
import io
import re
import sqlite3
import asyncio
import tempfile
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, HTTPException
from pathlib import Path

import requests
import replicate

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, filters
)

# ==================================================
# CONFIGURATION (set these in Render Environment)
# ==================================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
REMOVE_BG_KEY = os.getenv("REMOVE_BG_KEY", "")
REPLICATE_API_TOKEN = os.getenv("REPLICATE_API_TOKEN", "")
CHANNEL_ID = os.getenv("CHANNEL_ID", "")
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/")

ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv("ADMIN_IDS", "").split(",")
    if value.strip().isdigit()
}

DB_NAME = os.getenv("DB_PATH", "bot_data.db")
Path(DB_NAME).parent.mkdir(parents=True, exist_ok=True)

CATEGORIES = {
    "portrait": "👤 Portrait",
    "cinematic": "🎬 Cinematic",
    "anime": "🎨 Anime",
    "photography": "📸 Photography",
    "fashion": "👗 Fashion",
    "nature": "🌿 Nature",
    "couple": "❤️ Couple",
    "other": "✨ Other",
}

logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


# ==================================================
# DATABASE
# ==================================================
def db_connect():
    con = sqlite3.connect(DB_NAME, timeout=30)
    con.execute("PRAGMA busy_timeout=30000")
    return con


def init_db():
    with db_connect() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS prompts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                prompt TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)


def add_user(user):
    with db_connect() as con:
        con.execute("""
            INSERT OR IGNORE INTO users (user_id, username, first_name)
            VALUES (?, ?, ?)
        """, (user.id, user.username or "", user.first_name or ""))


def add_prompt(category, prompt):
    with db_connect() as con:
        con.execute(
            "INSERT INTO prompts (category, prompt) VALUES (?, ?)",
            (category, prompt),
        )


def get_category_counts():
    with db_connect() as con:
        rows = con.execute(
            "SELECT category, COUNT(*) FROM prompts GROUP BY category"
        ).fetchall()
    return dict(rows)


def get_prompts(category, page=0):
    with db_connect() as con:
        return con.execute("""
            SELECT id, prompt FROM prompts
            WHERE category = ?
            ORDER BY id DESC LIMIT 5 OFFSET ?
        """, (category, page * 5)).fetchall()


def get_prompt(prompt_id):
    with db_connect() as con:
        row = con.execute(
            "SELECT prompt FROM prompts WHERE id = ?", (prompt_id,)
        ).fetchone()
    return row[0] if row else None


def delete_prompt(prompt_id):
    with db_connect() as con:
        cur = con.execute(
            "DELETE FROM prompts WHERE id = ?", (prompt_id,)
        )
        return cur.rowcount > 0


def get_stats():
    with db_connect() as con:
        users = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        prompts = con.execute("SELECT COUNT(*) FROM prompts").fetchone()[0]
    return users, prompts


def get_all_users():
    with db_connect() as con:
        rows = con.execute("SELECT user_id FROM users").fetchall()
    return [row[0] for row in rows]


def is_admin(user_id):
    return user_id in ADMIN_IDS


# ==================================================
# KEYBOARDS
# ==================================================
def main_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✨ AI PHOTO ENHANCER", callback_data="enhance")],
        [InlineKeyboardButton("✂️ BACKGROUND REMOVER", callback_data="removebg")],
        [InlineKeyboardButton("📚 PROMPT LIBRARY", callback_data="categories")],
        [InlineKeyboardButton("📢 OUR CHANNEL", url=CHANNEL_URL)],
        [InlineKeyboardButton("ℹ️ HELP", callback_data="help")],
    ])


def admin_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 Statistics", callback_data="admin_stats")],
        [InlineKeyboardButton("📚 Prompt Categories", callback_data="categories")],
        [InlineKeyboardButton("➕ Add Prompt Help", callback_data="admin_add_help")],
        [InlineKeyboardButton("❌ Close", callback_data="close")],
    ])


# ==================================================
# USER COMMANDS
# ==================================================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    add_user(user)
    context.user_data.pop("mode", None)

    await update.effective_message.reply_text(
        "🔴 BLACK & RED AI STUDIO\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"👋 Welcome, {user.first_name}!\n\n"
        "🤖 Your All-in-One AI Photo Bot\n\n"
        "✨ Enhance your photos\n"
        "✂️ Remove photo backgrounds\n"
        "📚 Explore AI prompts\n\n"
        "👇 SELECT YOUR SERVICE",
        reply_markup=main_menu(),
    )


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("mode", None)
    await update.effective_message.reply_text(
        "❎ Operation cancelled.", reply_markup=main_menu()
    )


async def prompts_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await show_categories(update.effective_message)


async def show_categories(message):
    counts = get_category_counts()
    buttons = [
        [InlineKeyboardButton(
            f"{title} ({counts.get(key, 0)})",
            callback_data=f"cat:{key}:0",
        )]
        for key, title in CATEGORIES.items()
    ]
    buttons.append([InlineKeyboardButton("🏠 MAIN MENU", callback_data="home")])

    await message.reply_text(
        "📚 PREMIUM PROMPT LIBRARY\n"
        "━━━━━━━━━━━━━━━━━━\n\nChoose a category:",
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def show_prompt_list(message, category, page=0):
    if category not in CATEGORIES:
        await message.reply_text("Invalid category.")
        return

    prompts = get_prompts(category, page)
    if not prompts:
        await message.reply_text(
            "এই ক্যাটাগরিতে এখনো কোনো Prompt নেই।",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Categories", callback_data="categories")
            ]]),
        )
        return

    buttons = [
        [InlineKeyboardButton(f"📋 Prompt #{pid}", callback_data=f"view:{pid}")]
        for pid, _ in prompts
    ]

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            "⬅️ Previous", callback_data=f"cat:{category}:{page - 1}"
        ))
    if len(prompts) == 5:
        nav.append(InlineKeyboardButton(
            "Next ➡️", callback_data=f"cat:{category}:{page + 1}"
        ))
    if nav:
        buttons.append(nav)

    buttons.append([InlineKeyboardButton(
        "🔙 Categories", callback_data="categories"
    )])

    await message.reply_text(
        f"{CATEGORIES[category]}\n━━━━━━━━━━━━━━━━━━\n\nSelect a prompt:",
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def show_single_prompt(message, prompt_id):
    prompt = get_prompt(prompt_id)
    if not prompt:
        await message.reply_text("❌ Prompt পাওয়া যায়নি।")
        return

    await message.reply_text(
        f"✨ AI PROMPT #{prompt_id}\n━━━━━━━━━━━━━━━━━━\n\n{prompt}\n\n"
        "📋 লেখাটির উপর চাপ দিয়ে ধরে রেখে Copy করতে পারো।"
    )


# ==================================================
# CALLBACKS
# ==================================================
async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user_id = query.from_user.id

    if data == "home":
        context.user_data.pop("mode", None)
        await query.message.reply_text("🏠 MAIN MENU", reply_markup=main_menu())

    elif data == "enhance":
        context.user_data["mode"] = "enhance"
        await query.message.reply_text(
            "✨ PHOTO ENHANCER\n\nএখন তোমার ছবিটি পাঠাও।"
        )

    elif data == "removebg":
        context.user_data["mode"] = "removebg"
        await query.message.reply_text(
            "✂️ BACKGROUND REMOVER\n\nএখন ছবিটি পাঠাও।"
        )

    elif data == "categories":
        await show_categories(query.message)

    elif data.startswith("cat:"):
        _, category, page = data.split(":")
        await show_prompt_list(query.message, category, int(page))

    elif data.startswith("view:"):
        await show_single_prompt(query.message, int(data.split(":")[1]))

    elif data == "help":
        await query.message.reply_text(
            "ℹ️ HOW TO USE\n\n"
            "1. Photo Enhancer অথবা Background Remover নির্বাচন করো।\n"
            "2. ছবি পাঠাও।\n"
            "3. প্রসেস শেষ হলে ছবি পেয়ে যাবে।\n\n"
            "/start - Main Menu\n/cancel - Cancel"
        )

    elif data == "admin_stats":
        if not is_admin(user_id):
            return
        users, prompts = get_stats()
        counts = get_category_counts()
        category_lines = "\n".join(
            f"{CATEGORIES[key]}: {counts.get(key, 0)}"
            for key in CATEGORIES
        )
        await query.message.reply_text(
            "📊 ADMIN STATISTICS\n━━━━━━━━━━━━━━━━━━\n\n"
            f"👥 Users: {users}\n📚 Prompts: {prompts}\n\n{category_lines}"
        )

    elif data == "admin_add_help":
        if not is_admin(user_id):
            return
        await query.message.reply_text(
            "Prompt যোগ করার ফরম্যাট:\n\n"
            "/addprompt portrait | তোমার Prompt\n\n"
            "Categories: " + ", ".join(CATEGORIES.keys())
        )

    elif data == "close":
        await query.message.delete()


# ==================================================
# IMAGE APIs
# ==================================================
def remove_background(image_bytes):
    response = requests.post(
        "https://api.remove.bg/v1.0/removebg",
        headers={"X-Api-Key": REMOVE_BG_KEY},
        files={"image_file": ("photo.jpg", image_bytes, "image/jpeg")},
        data={"size": "auto", "format": "png"},
        timeout=180,
    )
    if response.status_code != 200:
        raise RuntimeError(
            f"Remove.bg error {response.status_code}: {response.text[:250]}"
        )
    return response.content


def enhance_photo(image_bytes):
    with tempfile.NamedTemporaryFile(suffix=".jpg") as temp:
        temp.write(image_bytes)
        temp.flush()

        with open(temp.name, "rb") as image_file:
            output = replicate.run(
                "nightmareai/real-esrgan",
                input={
                    "image": image_file,
                    "scale": 4,
                    "face_enhance": True,
                },
            )

    if isinstance(output, (list, tuple)):
        output = output[0]

    if hasattr(output, "read"):
        return output.read()

    if hasattr(output, "url"):
        output = output.url

    if isinstance(output, str):
        response = requests.get(output, timeout=180)
        response.raise_for_status()
        return response.content

    raise RuntimeError("AI enhancer returned an unsupported result.")


async def photo_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mode = context.user_data.get("mode")
    if mode not in ("enhance", "removebg"):
        await update.message.reply_text(
            "প্রথমে মেনু থেকে একটি সার্ভিস নির্বাচন করো।",
            reply_markup=main_menu(),
        )
        return

    status = await update.message.reply_text("⏳ ছবিটি প্রসেস হচ্ছে...")
    try:
        tg_file = await update.message.photo[-1].get_file()
        buffer = io.BytesIO()
        await tg_file.download_to_memory(out=buffer)
        image_bytes = buffer.getvalue()

        if mode == "removebg":
            result = await asyncio.to_thread(remove_background, image_bytes)
            filename = "background_removed.png"
            caption = "✅ Background Remove সম্পন্ন!"
        else:
            result = await asyncio.to_thread(enhance_photo, image_bytes)
            filename = "enhanced_photo.png"
            caption = "✨ Photo Enhancement সম্পন্ন!"

        await update.message.reply_document(
            document=io.BytesIO(result),
            filename=filename,
            caption=caption,
        )
        context.user_data.pop("mode", None)

    except Exception:
        logger.exception("Photo processing failed")
        await update.message.reply_text(
            "❌ ছবি প্রসেস করা যায়নি। API Key, API Credit এবং ছবিটি পরীক্ষা করো।"
        )
    finally:
        try:
            await status.delete()
        except Exception:
            pass


# ==================================================
# ADMIN COMMANDS
# ==================================================
async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Access denied.")
        return
    await update.message.reply_text(
        "🔴 PREMIUM ADMIN PANEL",
        reply_markup=admin_menu(),
    )


async def addprompt_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return

    raw = " ".join(context.args)
    if "|" not in raw:
        await update.message.reply_text(
            "Format:\n/addprompt portrait | Your prompt"
        )
        return

    category, prompt = raw.split("|", 1)
    category = category.strip().lower()
    prompt = prompt.strip()

    if category not in CATEGORIES:
        await update.message.reply_text(
            "Invalid category. Use: " + ", ".join(CATEGORIES.keys())
        )
        return
    if not prompt:
        await update.message.reply_text("Prompt খালি রাখা যাবে না।")
        return

    add_prompt(category, prompt)
    await update.message.reply_text(
        f"✅ Prompt added to {CATEGORIES[category]}."
    )


async def delprompt_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("ব্যবহার: /delprompt 12")
        return

    prompt_id = int(context.args[0])
    if delete_prompt(prompt_id):
        await update.message.reply_text(f"✅ Prompt #{prompt_id} deleted.")
    else:
        await update.message.reply_text("❌ Prompt পাওয়া যায়নি।")


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    users, prompts = get_stats()
    counts = get_category_counts()
    lines = "\n".join(
        f"{CATEGORIES[k]}: {counts.get(k, 0)}" for k in CATEGORIES
    )
    await update.message.reply_text(
        "📊 BOT STATISTICS\n━━━━━━━━━━━━━━━━━━\n\n"
        f"👥 Users: {users}\n📚 Prompts: {prompts}\n\n{lines}"
    )


async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    message = " ".join(context.args)
    if not message:
        await update.message.reply_text(
            "ব্যবহার: /broadcast তোমার মেসেজ"
        )
        return

    users = get_all_users()
    status = await update.message.reply_text("📢 Broadcast শুরু হয়েছে...")
    success = failed = 0

    for user_id in users:
        try:
            await context.bot.send_message(chat_id=user_id, text=message)
            success += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)

    await status.edit_text(
        f"📢 BROADCAST COMPLETE\n\n✅ Success: {success}\n"
        f"❌ Failed: {failed}\n👥 Total: {len(users)}"
    )


# ==================================================
# CHANNEL AUTO-IMPORT
# Add a category hashtag to each channel post:
# Example: #portrait followed by the prompt text.
# ==================================================
async def channel_post_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    message = update.channel_post
    if not message:
        return

    if CHANNEL_ID and str(message.chat.id) != CHANNEL_ID:
        return

    content = message.text or message.caption or ""
    match = re.search(
        r"#(portrait|cinematic|anime|photography|fashion|nature|couple|other)\b",
        content,
        re.IGNORECASE,
    )
    if not match:
        return

    category = match.group(1).lower()
    prompt = re.sub(
        r"#(portrait|cinematic|anime|photography|fashion|nature|couple|other)\b",
        "",
        content,
        flags=re.IGNORECASE,
    ).strip()

    if prompt:
        add_prompt(category, prompt)
        logger.info("Imported channel prompt into %s", category)


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Unhandled bot error: %s", context.error, exc_info=context.error)


# ==================================================
# RENDER WEBHOOK SERVER
# ==================================================
BASE_URL = os.getenv("BASE_URL", "").rstrip("/")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
telegram_app = None


def register_handlers(application):
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("cancel", cancel))
    application.add_handler(CommandHandler("prompts", prompts_command))
    application.add_handler(CommandHandler("admin", admin_command))
    application.add_handler(CommandHandler("addprompt", addprompt_command))
    application.add_handler(CommandHandler("delprompt", delprompt_command))
    application.add_handler(CommandHandler("stats", stats_command))
    application.add_handler(CommandHandler("broadcast", broadcast_command))
    application.add_handler(CallbackQueryHandler(button_handler))
    application.add_handler(MessageHandler(
        filters.PHOTO & filters.ChatType.PRIVATE, photo_handler
    ))
    application.add_handler(MessageHandler(
        filters.ChatType.CHANNEL, channel_post_handler
    ))
    application.add_error_handler(error_handler)


@asynccontextmanager
async def lifespan(web_app):
    global telegram_app

    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is missing.")
    if not REMOVE_BG_KEY:
        raise RuntimeError("REMOVE_BG_KEY environment variable is missing.")
    if not REPLICATE_API_TOKEN:
        raise RuntimeError("REPLICATE_API_TOKEN environment variable is missing.")
    if not BASE_URL or not WEBHOOK_SECRET:
        raise RuntimeError("BASE_URL and WEBHOOK_SECRET are required.")

    os.environ["REPLICATE_API_TOKEN"] = REPLICATE_API_TOKEN
    init_db()

    telegram_app = Application.builder().token(BOT_TOKEN).updater(None).build()
    register_handlers(telegram_app)
    await telegram_app.initialize()
    await telegram_app.start()
    await telegram_app.bot.set_webhook(
        url=f"{BASE_URL}/{WEBHOOK_SECRET}",
        secret_token=WEBHOOK_SECRET,
        allowed_updates=Update.ALL_TYPES,
    )
    logger.info("Telegram bot webhook started.")

    yield

    await telegram_app.bot.delete_webhook()
    await telegram_app.stop()
    await telegram_app.shutdown()
    telegram_app = None


app = FastAPI(lifespan=lifespan)


@app.get("/")
async def health_check():
    return {"status": "running", "bot": "Premium AI Photo Bot"}


@app.post("/{secret}")
async def telegram_webhook(secret: str, request: Request):
    if secret != WEBHOOK_SECRET:
        raise HTTPException(status_code=404, detail="Not found")
    if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != WEBHOOK_SECRET:
        raise HTTPException(status_code=403, detail="Forbidden")
    if telegram_app is None:
        raise HTTPException(status_code=503, detail="Bot is starting")

    data = await request.json()
    update = Update.de_json(data, telegram_app.bot)
    await telegram_app.process_update(update)
    return {"ok": True}
