import os
import io
import re
import sqlite3
import asyncio
import tempfile
import logging
import math
import random
import secrets
import string
import time
import datetime
import shutil
import subprocess
import zipfile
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
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "")
GIPHY_API_KEY = os.getenv("GIPHY_API_KEY", "")
OPENWEATHER_API_KEY = os.getenv("OPENWEATHER_API_KEY", "")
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
            CREATE TABLE IF NOT EXISTS group_settings (
                chat_id INTEGER PRIMARY KEY, welcome TEXT DEFAULT '', anti_link INTEGER DEFAULT 0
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
        [InlineKeyboardButton("✨ AI PHOTO ENHANCER", callback_data="enhance"), InlineKeyboardButton("✂️ BACKGROUND REMOVER", callback_data="removebg")],
        [InlineKeyboardButton("📚 PROMPT LIBRARY", callback_data="categories")],
        [InlineKeyboardButton("🎵 YOUTUBE MUSIC SEARCH", callback_data="music_search"), InlineKeyboardButton("🔥 VIRAL SONGS", callback_data="viral_songs")],
        [InlineKeyboardButton("🧰 ২৫টি TOOLS", callback_data="tools")],
        [InlineKeyboardButton("📢 OUR CHANNEL", url=CHANNEL_URL), InlineKeyboardButton("ℹ️ HELP", callback_data="help")],
    ])


def tools_menu():
    rows = [
        [InlineKeyboardButton("🔎 YouTube Video Search", callback_data="tool:ytvideo"), InlineKeyboardButton("📂 Playlist Search", callback_data="tool:ytplaylist")],
        [InlineKeyboardButton("ℹ️ Video Info", callback_data="tool:ytinfo"), InlineKeyboardButton("🎧 Audio Menu", callback_data="tool:audio")],
        [InlineKeyboardButton("🗜 Image Compress", callback_data="tool:imagecompress"), InlineKeyboardButton("🎞 Video Compress", callback_data="tool:videocompress")],
        [InlineKeyboardButton("🏷 Sticker Maker", callback_data="tool:sticker"), InlineKeyboardButton("🎞 GIF Search", callback_data="tool:gif")],
        [InlineKeyboardButton("🔳 QR Generator", callback_data="tool:qr"), InlineKeyboardButton("🔄 File Converter", callback_data="tool:convert")],
        [InlineKeyboardButton("🧮 Calculator", callback_data="tool:calc"), InlineKeyboardButton("💱 Currency", callback_data="tool:currency")],
        [InlineKeyboardButton("📏 Unit Converter", callback_data="tool:unit"), InlineKeyboardButton("🎂 Age Calculator", callback_data="tool:age")],
        [InlineKeyboardButton("🔐 Password Generator", callback_data="tool:password"), InlineKeyboardButton("🚀 Speed Test", callback_data="tool:speed")],
        [InlineKeyboardButton("🌍 World Clock", callback_data="tool:clock"), InlineKeyboardButton("⏱ Timer", callback_data="tool:timer")],
        [InlineKeyboardButton("🌦 Weather", callback_data="tool:weather"), InlineKeyboardButton("🎲 Random Number", callback_data="tool:random")],
        [InlineKeyboardButton("👋 Welcome Setup", callback_data="tool:welcome"), InlineKeyboardButton("🤖 Auto Reply", callback_data="tool:autoreply")],
        [InlineKeyboardButton("🛡 Anti-Link Setup", callback_data="tool:antilink"), InlineKeyboardButton("👥 Group Tools", callback_data="tool:group")],
        [InlineKeyboardButton("📢 Broadcast", callback_data="tool:broadcast"), InlineKeyboardButton("👤 User Management", callback_data="tool:users")],
        [InlineKeyboardButton("🔙 Main Menu", callback_data="home")],
    ]
    return InlineKeyboardMarkup(rows)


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


async def tools_command(update, context):
    await update.effective_message.reply_text("🧰 NON-AI TOOLKIT", reply_markup=tools_menu())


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
# YOUTUBE MUSIC SEARCH (metadata and official watch links)
# ==================================================
YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"


def youtube_request(endpoint, params):
    if not YOUTUBE_API_KEY:
        raise RuntimeError("YOUTUBE_API_KEY environment variable is missing.")
    query = dict(params)
    query["key"] = YOUTUBE_API_KEY
    response = requests.get(f"{YOUTUBE_API_BASE}/{endpoint}", params=query, timeout=25)
    if response.status_code != 200:
        raise RuntimeError(f"YouTube API error {response.status_code}: {response.text[:200]}")
    return response.json()


def search_youtube_songs(query, limit=5):
    data = youtube_request("search", {
        "part": "snippet", "q": query, "type": "video",
        "videoCategoryId": "10", "maxResults": limit,
        "regionCode": "BD", "order": "viewCount",
    })
    results = []
    for item in data.get("items", []):
        video_id = item.get("id", {}).get("videoId")
        snippet = item.get("snippet", {})
        if video_id:
            results.append({
                "id": video_id, "title": snippet.get("title", "Unknown title"),
                "channel": snippet.get("channelTitle", "Unknown channel"),
                "published": snippet.get("publishedAt", "")[:10],
                "views": None,
            })
    return results


def get_bangladesh_trending_songs(limit=5):
    data = youtube_request("videos", {
        "part": "snippet,statistics", "chart": "mostPopular",
        "regionCode": "BD", "videoCategoryId": "10", "maxResults": limit,
    })
    results = []
    for item in data.get("items", []):
        snippet = item.get("snippet", {})
        results.append({
            "id": item.get("id"), "title": snippet.get("title", "Unknown title"),
            "channel": snippet.get("channelTitle", "Unknown channel"),
            "views": item.get("statistics", {}).get("viewCount", "0"),
            "published": snippet.get("publishedAt", "")[:10],
        })
    return results


async def send_youtube_results(message, results, heading):
    if not results:
        await message.reply_text("কোনো গান পাওয়া যায়নি। অন্য নামে সার্চ করো।")
        return
    for index, item in enumerate(results, 1):
        video_url = f"https://www.youtube.com/watch?v={item['id']}"
        views = item.get("views")
        view_line = f"👁 Views: {int(views):,}\\n" if str(views or "").isdigit() else ""
        text = (
            f"{heading} #{index}\\n🎵 {item['title']}\\n"
            f"📺 Channel: {item['channel']}\\n{view_line}"
            f"📅 Published: {item.get('published', 'N/A')}\\n\\n"
            "▶️ YouTube-এর অফিসিয়াল লিংকে গানটি শুনুন। "
            "কপিরাইটযুক্ত গান অনুমতি ছাড়া ডাউনলোড করা যাবে না।"
        )
        await message.reply_text(text, reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("▶️ YouTube-এ দেখুন", url=video_url)
        ]]))


async def run_music_search(message, query):
    status = await message.reply_text("🔎 YouTube-এ গান খোঁজা হচ্ছে...")
    try:
        results = await asyncio.to_thread(search_youtube_songs, query)
        await send_youtube_results(message, results, "🎵 SEARCH RESULT")
    except Exception:
        logger.exception("YouTube search failed")
        await message.reply_text("❌ YouTube Search হয়নি। YOUTUBE_API_KEY ও API quota পরীক্ষা করো।")
    finally:
        try:
            await status.delete()
        except Exception:
            pass


async def music_search_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = " ".join(context.args).strip()
    if query:
        await run_music_search(update.effective_message, query)
    else:
        context.user_data["mode"] = "music_search"
        await update.effective_message.reply_text("🎵 গানের নাম লিখে পাঠাও। যেমন: Tahsan Bengali song")


async def viral_songs_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    status = await update.effective_message.reply_text("🔥 বাংলাদেশে জনপ্রিয় মিউজিক ভিডিও খোঁজা হচ্ছে...")
    try:
        results = await asyncio.to_thread(get_bangladesh_trending_songs)
        await send_youtube_results(update.effective_message, results, "🔥 BD TRENDING MUSIC")
    except Exception:
        logger.exception("YouTube trending lookup failed")
        await update.effective_message.reply_text("❌ Trending তালিকা পাওয়া যায়নি। API Key ও quota পরীক্ষা করো।")
    finally:
        try:
            await status.delete()
        except Exception:
            pass


async def text_message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mode=context.user_data.get("mode")
    if mode and mode not in ("enhance","removebg","music_search"):
        context.user_data.pop("mode",None)
        await handle_tool_text(update,context,mode,(update.effective_message.text or "").strip())
        return
    if context.user_data.get("mode") == "music_search":
        query = (update.effective_message.text or "").strip()
        context.user_data.pop("mode", None)
        if query:
            await run_music_search(update.effective_message, query)
        else:
            await update.effective_message.reply_text("গানের নাম লিখে পাঠাও।")


# ==================================================
# NON-AI TOOLKIT (25 tools)
# ==================================================
TOOL_HINTS = {
 "ytvideo":"ভিডিওর নাম লিখুন।", "ytplaylist":"Playlist-এর নাম লিখুন।", "ytinfo":"YouTube video URL পাঠান।",
 "audio":"অডিও ফাইল পাঠালে বট সেটি ফেরত/ডাউনলোড হিসেবে পাঠাতে পারবে; YouTube copyrighted audio rip করে না।",
 "imagecompress":"একটি ছবি পাঠান।", "videocompress":"একটি ভিডিও পাঠান (FFmpeg ইনস্টল থাকতে হবে)।",
 "sticker":"একটি ছবি পাঠান; বট সেটিকে square PNG sticker-style ছবি হিসেবে পাঠাবে।", "gif":"GIF খুঁজতে শব্দ লিখুন।",
 "qr":"QR-এ রাখতে চান এমন লেখা বা URL পাঠান।", "convert":"PDF/DOCX/ZIP কনভার্সনের জন্য ফাইল পাঠান; সীমিত ফরম্যাট সমর্থিত।",
 "calc":"গণিত লিখুন, যেমন: (12+5)*3/2", "currency":"পরিমাণ ও মুদ্রা লিখুন, যেমন: 100 USD BDT",
 "unit":"লিখুন: 5 km miles অথবা 20 c f", "age":"জন্মতারিখ লিখুন: YYYY-MM-DD", "password":"কত অক্ষরের পাসওয়ার্ড চান লিখুন (8-64)।",
 "speed":"Speed test শুরু হচ্ছে...", "clock":"শহর/টাইমজোন লিখুন, যেমন: Asia/Dhaka", "timer":"সেকেন্ড লিখুন (সর্বোচ্চ 3600)।",
 "weather":"শহরের নাম লিখুন।", "random":"সীমা লিখুন, যেমন: 1 100", "welcome":"গ্রুপে welcome message সেট করতে /setwelcome মেসেজ ব্যবহার করুন।",
 "autoreply":"Auto reply: /setreply keyword | answer (বর্তমানে private chat-এ নির্দিষ্ট keyword support)।",
 "antilink":"গ্রুপে /antilink on অথবা /antilink off দিন।", "group":"গ্রুপে /groupinfo অথবা /admins ব্যবহার করুন।",
 "broadcast":"Admin: /broadcast message ব্যবহার করুন।", "users":"Admin: /stats ব্যবহার করুন।"
}

async def tool_start(message, context, key):
    if key == "speed":
        await message.reply_text(await run_speed_test())
        return
    if key == "clock":
        context.user_data["mode"] = key
    elif key in TOOL_HINTS:
        context.user_data["mode"] = key
    await message.reply_text("🧰 " + key.upper() + "\n\n" + TOOL_HINTS.get(key, "নির্দেশনা পাওয়া যায়নি।"))

async def run_speed_test():
    try:
        import speedtest
        def test():
            st=speedtest.Speedtest(); st.get_best_server(); down=st.download()/1_000_000; up=st.upload()/1_000_000
            return f"🚀 SPEED TEST\n⬇️ Download: {down:.2f} Mbps\n⬆️ Upload: {up:.2f} Mbps\n📡 Ping: {st.results.ping:.0f} ms"
        return await asyncio.to_thread(test)
    except Exception:
        return "Speed test চালানো যায়নি। requirements.txt-এ speedtest-cli যোগ করে redeploy করো।"

async def handle_tool_text(update, context, mode, text_value):
    msg=update.effective_message
    try:
        if mode in ("ytvideo", "ytplaylist"):
            q=text_value
            if mode == "ytplaylist":
                data=await asyncio.to_thread(youtube_request,"search",{"part":"snippet","q":q,"type":"playlist","maxResults":5,"regionCode":"BD"})
                items=data.get("items",[])
                if not items: await msg.reply_text("Playlist পাওয়া যায়নি।"); return
                for it in items:
                    sn=it["snippet"]; pid=it["id"].get("playlistId")
                    await msg.reply_text(f"📂 {sn.get('title')}\n📺 {sn.get('channelTitle')}",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Open playlist",url=f"https://www.youtube.com/playlist?list={pid}")]]))
            else:
                await run_music_search(msg,q)
        elif mode == "ytinfo":
            m=re.search(r"(?:v=|youtu\.be/)([\w-]{11})",text_value)
            if not m: await msg.reply_text("সঠিক YouTube video URL দিন।"); return
            d=await asyncio.to_thread(youtube_request,"videos",{"part":"snippet,statistics,contentDetails","id":m.group(1)})
            it=(d.get("items") or [None])[0]
            if not it: await msg.reply_text("ভিডিও পাওয়া যায়নি।"); return
            sn=it["snippet"]; st=it.get("statistics",{})
            await msg.reply_text(f"🎬 {sn.get('title')}\n📺 {sn.get('channelTitle')}\n👁 Views: {int(st.get('viewCount',0)):,}\n👍 Likes: {st.get('likeCount','N/A')}\n📅 {sn.get('publishedAt','')[:10]}")
        elif mode == "calc":
            expr=text_value.strip()
            if len(expr)>80 or not re.fullmatch(r"[0-9+*/().%\- ]+",expr): raise ValueError("শুধু সাধারণ গণিতের হিসাব লিখুন।")
            result=eval(expr,{"__builtins__":{}},{})
            await msg.reply_text(f"🧮 Result: {result}")
        elif mode == "currency":
            m=re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s+([A-Za-z]{3})\s+([A-Za-z]{3})\s*",text_value)
            if not m: raise ValueError("উদাহরণ: 100 USD BDT")
            amount,src,dst=float(m.group(1)),m.group(2).upper(),m.group(3).upper()
            d=await asyncio.to_thread(lambda: requests.get(f"https://open.er-api.com/v6/latest/{src}",timeout=20).json())
            rate=d.get("rates",{}).get(dst)
            if rate is None: raise ValueError("মুদ্রার কোড পাওয়া যায়নি।")
            await msg.reply_text(f"💱 {amount:g} {src} = {amount*rate:,.2f} {dst}\nRate source: ExchangeRate-API")
        elif mode == "unit":
            a=text_value.lower().split()
            if len(a)!=3: raise ValueError("উদাহরণ: 5 km miles অথবা 20 c f")
            n=float(a[0]); src,dst=a[1],a[2]
            factors={"km":1000,"m":1,"cm":.01,"mm":.001,"mile":1609.344,"miles":1609.344,"ft":.3048,"kg":1,"g":.001,"lb":.45359237,"lbs":.45359237,"l":1,"ml":.001}
            if src in ("c","celsius") and dst in ("f","fahrenheit"): out=n*9/5+32
            elif src in ("f","fahrenheit") and dst in ("c","celsius"): out=(n-32)*5/9
            elif src in factors and dst in factors: out=n*factors[src]/factors[dst]
            else: raise ValueError("সমর্থিত: km/m/miles, kg/g/lb, l/ml, C/F")
            await msg.reply_text(f"📏 {n:g} {src} = {out:.4g} {dst}")
        elif mode == "age":
            dob=datetime.date.fromisoformat(text_value.strip()); today=datetime.date.today()
            years=today.year-dob.year-((today.month,today.day)<(dob.month,dob.day))
            if dob>today: raise ValueError("ভবিষ্যতের তারিখ দেওয়া যাবে না।")
            await msg.reply_text(f"🎂 বয়স: {years} বছর")
        elif mode == "password":
            n=int(text_value.strip())
            if not 8<=n<=64: raise ValueError("৮ থেকে ৬৪ অক্ষর দিন।")
            pwd=''.join(secrets.choice(string.ascii_letters+string.digits+"!@#$%&*-") for _ in range(n))
            await msg.reply_text("🔐 Generated password:\n"+pwd)
        elif mode == "clock":
            from zoneinfo import ZoneInfo
            tz=ZoneInfo(text_value.strip()); now=datetime.datetime.now(tz)
            await msg.reply_text(f"🌍 {text_value}\n{now:%A, %d %B %Y}\n🕒 {now:%I:%M:%S %p}")
        elif mode == "timer":
            n=int(text_value.strip())
            if not 1<=n<=3600: raise ValueError("১-৩৬০০ সেকেন্ড দিন।")
            await msg.reply_text(f"⏱ {n} সেকেন্ডের Timer শুরু হয়েছে।")
            await asyncio.sleep(n)
            await msg.reply_text("⏰ সময় শেষ!")
        elif mode == "weather":
            if not OPENWEATHER_API_KEY: raise ValueError("Weather-এর জন্য Render-এ OPENWEATHER_API_KEY যোগ করতে হবে।")
            d=await asyncio.to_thread(lambda: requests.get("https://api.openweathermap.org/data/2.5/weather",params={"q":text_value,"appid":OPENWEATHER_API_KEY,"units":"metric"},timeout=20).json())
            if str(d.get("cod"))!="200": raise ValueError(d.get("message","শহর পাওয়া যায়নি।"))
            await msg.reply_text(f"🌦 {d['name']}\n🌡 {d['main']['temp']}°C (Feels {d['main']['feels_like']}°C)\n💧 Humidity: {d['main']['humidity']}%\n☁️ {d['weather'][0]['description']}")
        elif mode == "random":
            a=text_value.split(); lo,hi=(int(a[0]),int(a[1]))
            if lo>hi or hi-lo>10**9: raise ValueError("উদাহরণ: 1 100")
            await msg.reply_text(f"🎲 Random: {random.randint(lo,hi)}")
        elif mode == "gif":
            if not GIPHY_API_KEY: raise ValueError("GIF Search-এর জন্য GIPHY_API_KEY Render-এ যোগ করতে হবে।")
            d=await asyncio.to_thread(lambda: requests.get("https://api.giphy.com/v1/gifs/search",params={"api_key":GIPHY_API_KEY,"q":text_value,"limit":5,"rating":"g"},timeout=20).json())
            for it in d.get("data",[]): await msg.reply_animation(it["images"]["original"]["url"])
            if not d.get("data"): await msg.reply_text("GIF পাওয়া যায়নি।")
        elif mode == "qr":
            import qrcode
            img=qrcode.make(text_value); bio=io.BytesIO(); bio.name="qr.png"; img.save(bio,format="PNG"); bio.seek(0)
            await msg.reply_photo(bio,caption="🔳 তোমার QR Code")
        else:
            await msg.reply_text("এই টুলের জন্য ছবি/ভিডিও/ফাইল পাঠাও অথবা গ্রুপ কমান্ড ব্যবহার করো।")
    except Exception as e:
        await msg.reply_text("❌ "+str(e)[:350])

async def media_tool_handler(update, context):
    mode=context.user_data.get("mode"); msg=update.effective_message
    if mode not in ("imagecompress","videocompress","sticker","audio","convert"):
        return False
    try:
        if msg.photo:
            f=await msg.photo[-1].get_file(); b=io.BytesIO(); await f.download_to_memory(out=b); raw=b.getvalue()
            if mode in ("imagecompress","sticker"):
                from PIL import Image
                im=Image.open(io.BytesIO(raw)).convert("RGB")
                if mode=="sticker": im.thumbnail((512,512))
                else: im.thumbnail((1920,1920))
                out=io.BytesIO(); im.save(out,format="JPEG",quality=65,optimize=True); out.seek(0)
                await msg.reply_document(out,filename="compressed.jpg" if mode=="imagecompress" else "sticker_image.jpg")
            else: await msg.reply_text("এই ফাইল টাইপের জন্য উপযুক্ত মোড নির্বাচন করো।")
        elif msg.video or msg.document or msg.audio or msg.voice:
            obj=msg.video or msg.document or msg.audio or msg.voice
            f=await obj.get_file(); suffix=Path(obj.file_name or "upload.bin").suffix or ".bin"
            with tempfile.TemporaryDirectory() as td:
                src=Path(td)/("input"+suffix); dst=Path(td)/"output.mp4"
                await f.download_to_drive(custom_path=str(src))
                if mode=="videocompress":
                    if not shutil.which("ffmpeg"): raise RuntimeError("FFmpeg পাওয়া যায়নি; Render-এ FFmpeg ইনস্টল করতে হবে।")
                    proc=await asyncio.create_subprocess_exec("ffmpeg","-y","-i",str(src),"-vcodec","libx264","-crf","30","-preset","veryfast","-acodec","aac",str(dst),stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
                    await proc.wait()
                    if proc.returncode: raise RuntimeError("ভিডিও compress হয়নি।")
                    await msg.reply_document(str(dst),filename="compressed.mp4")
                elif mode=="audio": await msg.reply_document(str(src),filename="audio_file"+suffix)
                else: raise RuntimeError("এই ফাইলের জন্য এই tool সমর্থিত নয়।")
        else: raise ValueError("ছবি/ভিডিও/ফাইল পাঠাও।")
    except Exception as e: await msg.reply_text("❌ "+str(e)[:300])
    finally: context.user_data.pop("mode",None)
    return True

async def setwelcome_command(update, context):
    if not update.effective_chat or update.effective_chat.type=="private": return
    if not context.args: await update.message.reply_text("ব্যবহার: /setwelcome স্বাগতম {name}"); return
    with db_connect() as con: con.execute("INSERT OR REPLACE INTO group_settings(chat_id,welcome) VALUES(?,?)",(update.effective_chat.id," ".join(context.args)))
    await update.message.reply_text("✅ Welcome message সেট হয়েছে।")

async def antilink_command(update, context):
    if not update.effective_chat or update.effective_chat.type=="private": return
    on=bool(context.args and context.args[0].lower()=="on")
    with db_connect() as con: con.execute("INSERT INTO group_settings(chat_id,anti_link) VALUES(?,?) ON CONFLICT(chat_id) DO UPDATE SET anti_link=excluded.anti_link",(update.effective_chat.id,int(on)))
    await update.message.reply_text("✅ Anti-link ON" if on else "Anti-link OFF")

async def groupinfo_command(update, context):
    chat=update.effective_chat
    await update.message.reply_text(f"👥 {chat.title or chat.full_name}\n🆔 {chat.id}\n👤 Members: {await context.bot.get_chat_member_count(chat.id)}")

async def admins_command(update, context):
    admins=await context.bot.get_chat_administrators(update.effective_chat.id)
    await update.message.reply_text("👮 Group Admins:\n"+"\n".join("• "+(a.user.full_name or str(a.user.id)) for a in admins))

async def group_message_handler(update, context):
    msg=update.effective_message
    if not msg or not update.effective_chat or update.effective_chat.type=="private": return
    if msg.new_chat_members:
        with db_connect() as con: row=con.execute("SELECT welcome FROM group_settings WHERE chat_id=?",(update.effective_chat.id,)).fetchone()
        template=(row[0] if row and row[0] else "স্বাগতম {name}!")
        for u in msg.new_chat_members: await msg.reply_text(template.replace("{name}",u.first_name))
    if msg.text and re.search(r"https?://|t\.me/",msg.text,re.I):
        with db_connect() as con: row=con.execute("SELECT anti_link FROM group_settings WHERE chat_id=?",(update.effective_chat.id,)).fetchone()
        if row and row[0]:
            try:
                member=await context.bot.get_chat_member(update.effective_chat.id,msg.from_user.id)
                if member.status not in ("administrator","creator"): await msg.delete()
            except Exception: logger.exception("Anti-link moderation failed")


# ==================================================
# CALLBACKS
# ==================================================
async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user_id = query.from_user.id

    if data == "tools":
        await query.message.reply_text("🧰 NON-AI TOOLKIT — ২৫টি ফিচার", reply_markup=tools_menu())

    elif data.startswith("tool:"):
        await tool_start(query.message, context, data.split(":",1)[1])

    elif data == "home":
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

    elif data == "music_search":
        context.user_data["mode"] = "music_search"
        await query.message.reply_text("🎵 YOUTUBE MUSIC SEARCH\\n\\nগানের নাম লিখে পাঠাও। যেমন: Habib Bengali song")

    elif data == "viral_songs":
        await viral_songs_command(update, context)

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
            "/start - Main Menu\n/tools - ২৫টি Tools\n/cancel - Cancel"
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
    if await media_tool_handler(update, context): return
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


async def media_file_handler(update, context):
    await media_tool_handler(update, context)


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
    application.add_handler(CommandHandler("tools", tools_command))
    application.add_handler(CommandHandler("cancel", cancel))
    application.add_handler(CommandHandler("prompts", prompts_command))
    application.add_handler(CommandHandler("music", music_search_command))
    application.add_handler(CommandHandler("viral", viral_songs_command))
    application.add_handler(CommandHandler("admin", admin_command))
    application.add_handler(CommandHandler("addprompt", addprompt_command))
    application.add_handler(CommandHandler("delprompt", delprompt_command))
    application.add_handler(CommandHandler("stats", stats_command))
    application.add_handler(CommandHandler("broadcast", broadcast_command))
    application.add_handler(CommandHandler("setwelcome", setwelcome_command))
    application.add_handler(CommandHandler("antilink", antilink_command))
    application.add_handler(CommandHandler("groupinfo", groupinfo_command))
    application.add_handler(CommandHandler("admins", admins_command))
    application.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, group_message_handler))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & filters.ChatType.GROUPS, group_message_handler))
    application.add_handler(MessageHandler((filters.VIDEO | filters.Document.ALL | filters.AUDIO | filters.VOICE) & filters.ChatType.PRIVATE, media_file_handler))
    application.add_handler(CallbackQueryHandler(button_handler))
    application.add_handler(MessageHandler(
        filters.PHOTO & filters.ChatType.PRIVATE, photo_handler
    ))
    application.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE,
        text_message_handler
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
