import asyncio
import contextlib
import hashlib
import html
import io
import json
import logging
import re
import secrets
import zipfile
from datetime import datetime, timezone
from urllib.parse import quote

import aiohttp
import uvicorn
from PIL import Image, ImageColor
from telegram import BotCommand, Update
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as KB
from telegram.constants import ParseMode
from telegram.error import RetryAfter, TelegramError
from telegram.ext import (Application, ApplicationHandlerStop, CallbackQueryHandler, CommandHandler,
                          Defaults, MessageHandler, TypeHandler, filters)

import cards
import config as C
import db
import qr_engine as qr

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # its URLs contain the bot token
log = logging.getLogger("qrbot")

FOOTER = f"👨‍💻 Developer: {C.DEVELOPER}"
ALLOWED = ["message", "callback_query"]
TYPES = ("wifi", "upi", "vcard", "wa", "email", "sms", "phone", "geo")
HELP = {
    "h_types": "🧩 <b>QR Types</b>\nKoi bhi text/link seedha bhejo, ya:\n"
               "/wifi SSID | password | WPA\n/upi name@bank | Name | 100\n/vcard Name | phone | email\n"
               "/wa 919876543210 | message\n/email a@b.com | subject | body\n"
               "/sms +919876543210 | message\n/phone +919876543210\n/geo 25.59 | 85.13",
    "h_art": "✨ <b>AI Art QR</b>\nPresets: /art https://yoursite.com\n"
             "💎 Custom prompt: /art https://yoursite.com | golden dragon in clouds",
    "h_scan": "🔍 QR ya barcode ki photo bhejo, main decode kar dunga.\n"
              "💎 Logo QR: image bhejo, caption: logo https://yoursite.com",
    "h_poster": "🖨 <b>Printable Posters</b> (A6, PDF)\n/standee name@bank | Shop Name | amount (optional)\n"
                "/wificard WiFi Name | password\n/poster Heading | link | Title\n\n"
                "💎 Bulk QR: /bulk likho, phir har nayi line pe ek link (max 20)",
}
CARD_FIELDS = ("Naam", "Designation", "Company", "Phone", "Email", "Website")


def menu():
    return KB([[B("💼 Business Card", callback_data="card"), B("🖨 Posters", callback_data="h_poster")],
               [B("🎨 Styles", callback_data="styles"), B("✨ AI Art", callback_data="h_art")],
               [B("🧩 QR Types", callback_data="h_types"), B("🔍 Scan", callback_data="h_scan")],
               [B("📊 Dashboard", callback_data="me"), B("🎁 Refer", callback_data="refer")],
               [B("💎 Premium", callback_data="premium"),
                B("👨‍💻 Developer", url=f"https://t.me/{C.DEVELOPER.lstrip('@')}")]])


def is_premium(row):
    until = row["premium_until"]
    return row["id"] in C.ADMIN_IDS or bool(until and until > datetime.now(timezone.utc))


async def reply(update, text, **kw):
    return await update.effective_message.reply_text(text, **kw)


# ---------- gate: ban, force-join, referral ----------
async def not_joined(bot, uid):
    missing = []
    for chat, link in C.CHANNELS:
        try:
            member = await bot.get_chat_member(chat, uid)
            if member.status in ("left", "kicked"):
                missing.append(link)
        except TelegramError as e:
            log.warning("Join check failed for %s (is the bot an admin there?): %s", chat, e)
            missing.append(link)
    return missing


async def gate(update, context):
    user, chat = update.effective_user, update.effective_chat
    if not user or user.is_bot or not chat or chat.type != "private":
        raise ApplicationHandlerStop
    text = (update.message and update.message.text) or ""
    ref = None
    if text.startswith("/start ref_"):
        arg = text.split("ref_", 1)[1]
        if arg.isdigit() and int(arg) != user.id:
            ref = int(arg)
    row = await db.upsert(user.id, user.full_name, user.username, ref)
    admin = user.id in C.ADMIN_IDS
    if row["banned"] and not admin:
        await reply(update, "🚫 Tum banned ho.")
        raise ApplicationHandlerStop
    links = [] if admin else await not_joined(context.bot, user.id)
    if links:
        if update.callback_query:
            await update.callback_query.answer("Pehle channel join karo!", show_alert=True)
        else:
            rows = [[B(f"📢 Join Channel {i}", url=url)] for i, url in enumerate(links, 1)]
            rows.append([B("✅ Join Kar Liya", callback_data="check")])
            await reply(update, f"🔒 Bot use karne ke liye pehle channel join karo.\n\n{FOOTER}",
                        reply_markup=KB(rows))
        raise ApplicationHandlerStop
    if row["referred_by"] and not row["ref_credited"]:
        result = await db.credit_referral(user.id)
        if result:
            referrer, count, reward = result
            note = f"🎁 Naya referral! Total: {count}"
            if reward:
                note += f"\n💎 {C.REF_DAYS} din Premium mil gaya!"
            with contextlib.suppress(TelegramError):
                await context.bot.send_message(referrer, note)


# ---------- QR creation ----------
async def deliver(update, context, data):
    uid, msg = update.effective_user.id, update.effective_message
    if not data.strip() or len(data.encode()) > 1000:
        return await reply(update, "❌ Data khali hai ya 1000 bytes se bada hai.")
    row = await db.get(uid)
    premium = is_premium(row)
    if not await db.use(uid, "qr_used", C.PREMIUM_QR if premium else C.FREE_QR):
        return await reply(update, "⏳ Aaj ki limit khatam. /premium ya /refer dekho.")
    style = row["style"] if row["style"] in qr.STYLES else "classic"
    if qr.STYLES[style][5] and not premium:
        style = "classic"
    fg, bg = (row["fg"], row["bg"]) if premium else (None, None)
    png = await asyncio.to_thread(qr.make_qr, data, style, fg, bg)
    await msg.reply_photo(png, caption=f"✅ Style: {'custom' if fg else style}\n{FOOTER}",
                          reply_markup=KB([[B("🎨 Change style", callback_data="styles")]]))
    if premium:
        await msg.reply_document(png, filename="qr-hd.png")
    context.user_data["last"] = data
    await db.add_history(uid, data)


async def make_art(update, context, data, prompt):
    uid, msg = update.effective_user.id, update.effective_message
    if not (C.POLLINATIONS_API_KEY or (C.CF_ACCOUNT_ID and C.CF_API_TOKEN)):
        return await reply(update, "⚠️ AI art abhi configured nahi hai.")
    if not data or len(data.encode()) > 300:
        return await reply(update, "❌ AI art ke liye 1-300 bytes ka link/text do: /art LINK")
    premium = is_premium(await db.get(uid))
    if not await db.use(uid, "ai_used", C.PREMIUM_AI if premium else C.FREE_AI):
        return await reply(update, "⏳ Aaj ki AI art limit khatam. /premium dekho.")
    wait = await reply(update, "🎨 AI art ban rahi hai...")
    try:
        art = await qr.ai_art(context.bot_data["http"], prompt, C.POLLINATIONS_API_KEY,
                              C.CF_ACCOUNT_ID, C.CF_API_TOKEN)
        png = await asyncio.to_thread(qr.blend_art, data, art)
        if png is None:
            await db.refund(uid, "ai_used")
            return await wait.edit_text("⚠️ Ye art scan test pass nahi kar payi. Dusra prompt try karo.")
        await msg.reply_photo(png, caption=f"✨ AI Art QR (scan tested)\n{FOOTER}")
        await msg.reply_document(png, filename="ai-qr.png")
        await db.add_history(uid, data)
        await wait.delete()
    except Exception:
        log.exception("AI art failed")
        await db.refund(uid, "ai_used")
        await wait.edit_text("❌ AI service error ya free quota khatam. Baad mein try karo.")


# ---------- user screens ----------
async def start(update, context):
    context.user_data.pop("wizard", None)
    name = html.escape(update.effective_user.first_name)
    await reply(update, f"👋 Hi <b>{name}</b>!\n\n⚡ <b>AI QR Generator Bot</b>\n"
                        f"Text ya link bhejo, QR ready.\n\n{FOOTER}", reply_markup=menu())


async def styles(update, context):
    buttons = [B(("💎 " if s[5] else "") + name, callback_data=f"s:{name}") for name, s in qr.STYLES.items()]
    await reply(update, "🎨 Style choose karo:",
                reply_markup=KB([buttons[i:i + 2] for i in range(0, len(buttons), 2)]))


async def dashboard(update, context):
    row = await db.get(update.effective_user.id)
    premium, fresh = is_premium(row), row["day"] == db.today()
    total, recent = await db.history(row["id"])
    plan = "💎 Premium" if premium else "🆓 Free"
    if row["premium_until"] and premium:
        plan += f" (till {row['premium_until']:%d %b %Y})"
    items = "\n".join(f"• {html.escape(x)}" for x in recent) or "Abhi kuch nahi"
    await reply(update, f"📊 <b>Dashboard</b>\nID: <code>{row['id']}</code>\nPlan: {plan}\n"
                        f"QR aaj: {row['qr_used'] if fresh else 0}/{C.PREMIUM_QR if premium else C.FREE_QR}\n"
                        f"AI art aaj: {row['ai_used'] if fresh else 0}/{C.PREMIUM_AI if premium else C.FREE_AI}\n"
                        f"Total QR: {total}\nReferrals: {row['refs']}\nStyle: {row['style']}\n\n"
                        f"<b>Recent:</b>\n{items}")


async def refer(update, context):
    link = f"https://t.me/{context.bot.username}?start=ref_{update.effective_user.id}"
    row = await db.get(update.effective_user.id)
    await reply(update, f"🎁 <b>Refer & Earn</b>\nHar {C.REF_GOAL} referrals = {C.REF_DAYS} din Premium.\n"
                        f"Tumhare referrals: {row['refs']}\n\n{link}",
                reply_markup=KB([[B("📤 Share", url=f"https://t.me/share/url?url={quote(link)}")]]))


async def premium_info(update, context):
    await reply(update, f"💎 <b>Premium</b>\n• {C.PREMIUM_QR} QR aur {C.PREMIUM_AI} AI art roz\n"
                        "• Saare styles, custom colours, logo QR\n• Premium card designs, card logo, bulk QR\n• Custom AI prompt, HD file\n\n"
                        f"Code hai? /redeem CODE\nContact: {C.DEVELOPER}\nFree mein pane ke liye /refer")


async def color(update, context):
    uid = update.effective_user.id
    if context.args == ["reset"]:
        await db.update(uid, fg=None, bg=None)
        return await reply(update, "✅ Colours reset.")
    if not is_premium(await db.get(uid)):
        return await reply(update, "💎 Custom colours Premium feature hai.")
    try:
        fg, bg = context.args
        ImageColor.getrgb(fg), ImageColor.getrgb(bg)
    except ValueError:
        return await reply(update, "Use: /color #1a237e #ffffff  (ya /color reset)")
    if not qr.readable(fg, bg):
        return await reply(update, "❌ Contrast kam hai, QR scan nahi hoga.")
    await db.update(uid, fg=fg, bg=bg)
    await reply(update, "✅ Colours saved. Ab text bhejo.")


async def art_cmd(update, context):
    parts = update.message.text.split(maxsplit=1)
    if len(parts) < 2:
        return await reply(update, HELP["h_art"])
    data, _, prompt = (x.strip() for x in parts[1].partition("|"))
    if prompt:
        if not is_premium(await db.get(update.effective_user.id)):
            return await reply(update, "💎 Custom prompt Premium hai. Free presets: /art LINK")
        return await make_art(update, context, data, prompt)
    context.user_data["art"] = data
    await reply(update, "✨ Art style choose karo:",
                reply_markup=KB([[B(n.title(), callback_data=f"a:{n}")] for n in qr.ART_PRESETS]))


async def redeem(update, context):
    if not context.args:
        return await reply(update, "Use: /redeem CODE")
    await reply(update, await db.redeem(update.effective_user.id, context.args[0].upper()))


async def typed(update, context):
    parts = update.message.text.split(maxsplit=1)
    kind = parts[0][1:].split("@")[0].lower()
    if len(parts) < 2:
        return await reply(update, HELP["h_types"])
    await deliver(update, context, qr.build_payload(kind, parts[1].split("|")))


# ---------- business cards, posters, bulk ----------
def card_prompt(step):
    return f"💼 ({step + 1}/6) <b>{CARD_FIELDS[step]}</b> bhejo.\nSkip: -   |   Band karna: /cancel"


def clean_card(values):
    values = [v.strip()[:60] for v in values]
    return (["" if v == "-" else v for v in values] + [""] * 6)[:6]


def theme_buttons(prefix):
    return KB([[B(("💎 " if t[4] else "") + n.title(), callback_data=f"{prefix}:{n}")]
               for n, t in cards.THEMES.items()])


async def card_start(update, context):
    context.user_data["wizard"] = []
    await reply(update, card_prompt(0) + "\n💎 Logo chahiye to kisi bhi step pe logo photo bhej do.")


async def choose_card(update, context, info):
    context.user_data.pop("wizard", None)
    if not info[0]:
        return await reply(update, "❌ Naam zaroori hai. /card")
    context.user_data["card"] = info
    await reply(update, "🎨 Card design choose karo:", reply_markup=theme_buttons("c"))


async def card_cmd(update, context):
    parts = update.message.text.split(maxsplit=1)
    if len(parts) > 1:
        return await choose_card(update, context, clean_card(parts[1].split("|")))
    await card_start(update, context)


async def cancel(update, context):
    for key in ("wizard", "logo", "card"):
        context.user_data.pop(key, None)
    await reply(update, "❎ Cancel ho gaya.")


async def quota(update, theme):
    """Check the premium lock and take one QR from today's quota."""
    uid = update.effective_user.id
    premium = is_premium(await db.get(uid))
    if cards.THEMES[theme][4] and not premium:
        await reply(update, "💎 Ye Premium design hai. /premium")
        return None
    if not await db.use(uid, "qr_used", C.PREMIUM_QR if premium else C.FREE_QR):
        await reply(update, "⏳ Aaj ki limit khatam. /premium ya /refer dekho.")
        return None
    return "premium" if premium else "free"


async def make_card(update, context, theme):
    info, msg = context.user_data.get("card"), update.effective_message
    if not info:
        return await reply(update, "Session expire ho gaya, /card se dobara banao.")
    plan = await quota(update, theme)
    if not plan:
        return
    logo = context.user_data.get("logo") if plan == "premium" else None
    front, back = await asyncio.to_thread(cards.card, info, theme, logo)
    await msg.reply_photo(cards.png(front), caption="💼 Front")
    await msg.reply_photo(cards.png(back), caption=f"Back\n{FOOTER}")
    await msg.reply_document(cards.pdf(front, back), filename="business-card.pdf",
                             caption="🖨 Print-ready: 3.5×2 inch, 300 DPI")
    await db.add_history(update.effective_user.id, "Business card")


async def poster_cmd(update, context):
    parts = update.message.text.split(maxsplit=1)
    cmd = parts[0][1:].split("@")[0].lower()
    values = [v.strip()[:200] for v in parts[1].split("|")] if len(parts) > 1 else []
    a, b, c = (values + ["", "", ""])[:3]
    if not a or (cmd == "poster" and not b):
        return await reply(update, HELP["h_poster"])
    if cmd == "standee":
        if "@" not in a or (c and not re.fullmatch(r"\d+(\.\d{1,2})?", c)):
            return await reply(update, "❌ UPI ID name@bank jaisi ho aur amount sirf number.")
        args = ("SCAN & PAY", qr.build_payload("upi", [a, b, c]), b or a,
                a + (f"  •  ₹{c}" if c else ""), "Kisi bhi UPI app se scan karo")
    elif cmd == "wificard":
        args = ("FREE WI-FI", qr.build_payload("wifi", [a, b, "WPA" if b else "nopass"]), a,
                f"Password: {b}" if b else "No password", "Phone camera se scan karke connect karo")
    else:
        args = (a, b, c, "", "Scan with your phone camera")
    if len(args[1].encode()) > 500:
        return await reply(update, "❌ Data bahut lamba hai.")
    context.user_data["poster"] = args
    await reply(update, "🎨 Poster design choose karo:", reply_markup=theme_buttons("p"))


async def make_poster(update, context, theme):
    args, msg = context.user_data.get("poster"), update.effective_message
    if not args:
        return await reply(update, "Session expire ho gaya, command dobara bhejo.")
    if not await quota(update, theme):
        return
    img = await asyncio.to_thread(cards.poster, *args, theme)
    await msg.reply_photo(cards.png(img), caption=FOOTER)
    await msg.reply_document(cards.pdf(img), filename="poster.pdf", caption="🖨 A6, 300 DPI")
    await db.add_history(update.effective_user.id, "Poster")


async def bulk(update, context):
    uid = update.effective_user.id
    row = await db.get(uid)
    if not is_premium(row):
        return await reply(update, "💎 Bulk QR Premium feature hai. /premium")
    head, *rest = update.message.text.split("\n")
    lines = [x.strip() for x in head.split(maxsplit=1)[1:] + rest if x.strip()][:20]
    if not lines:
        return await reply(update, HELP["h_poster"])
    buf, made = io.BytesIO(), 0
    with zipfile.ZipFile(buf, "w") as archive:
        for i, data in enumerate(lines, 1):
            if len(data.encode()) > 1000:
                continue
            if not await db.use(uid, "qr_used", C.PREMIUM_QR):
                break
            png = await asyncio.to_thread(qr.make_qr, data, row["style"], row["fg"], row["bg"])
            archive.writestr(f"qr-{i:02}.png", png)
            made += 1
    if not made:
        return await reply(update, "❌ Koi QR nahi bana (limit ya data check karo).")
    await update.message.reply_document(buf.getvalue(), filename="bulk-qr.zip",
                                        caption=f"📦 {made}/{len(lines)} QR\n{FOOTER}")


async def text(update, context):
    values = context.user_data.get("wizard")
    if values is not None:
        answer = update.message.text.strip()
        if not values and answer == "-":
            return await reply(update, "Naam zaroori hai.")
        values.append(answer)
        if len(values) < len(CARD_FIELDS):
            return await reply(update, card_prompt(len(values)))
        return await choose_card(update, context, clean_card(values))
    await deliver(update, context, update.message.text)


async def image(update, context):
    msg, uid = update.message, update.effective_user.id
    src = msg.photo[-1] if msg.photo else msg.document
    if (src.file_size or 0) > 5_000_000:
        return await reply(update, "❌ Image 5 MB se chhoti bhejo.")
    raw = bytes(await (await src.get_file()).download_as_bytearray())
    try:
        img = Image.open(io.BytesIO(raw))
        if img.width * img.height > 25_000_000:
            raise ValueError("too large")
        img.load()
    except Exception:
        return await reply(update, "❌ Image read nahi ho payi.")
    first, _, data = (msg.caption or "").strip().partition(" ")
    word, values = first.lower().lstrip("/"), context.user_data.get("wizard")
    if word == "card" or (values is not None and not msg.caption):
        if not is_premium(await db.get(uid)):
            await reply(update, "💎 Card logo Premium feature hai.")
        else:
            img.thumbnail((600, 600))
            context.user_data["logo"] = img.convert("RGBA")
            await reply(update, "✅ Logo add ho gaya.")
        if word == "card" and data:
            return await choose_card(update, context, clean_card(data.split("|")))
        return await reply(update, card_prompt(len(values)) if values is not None else "Ab /card bhejo.")
    if word == "logo" and data:
        row = await db.get(uid)
        if not is_premium(row):
            return await reply(update, "💎 Logo QR Premium feature hai.")
        if len(data.encode()) > 500:
            return await reply(update, "❌ Logo QR ke liye data 500 bytes tak rakho.")
        if not await db.use(uid, "qr_used", C.PREMIUM_QR):
            return await reply(update, "⏳ Aaj ki limit khatam.")
        png = await asyncio.to_thread(qr.make_qr, data, row["style"], row["fg"], row["bg"], img)
        await msg.reply_document(png, filename="logo-qr.png", caption=FOOTER)
        return await db.add_history(uid, data)
    found = await asyncio.to_thread(qr.decode, img)
    if not found:
        return await reply(update, "❌ Koi QR/barcode nahi mila. Saaf photo bhejo.")
    await reply(update, "\n\n".join(f"🔍 <b>{html.escape(f)}</b>\n<code>{html.escape(t[:1000])}</code>"
                                    for f, t in found[:3]) + "\n\n⚠️ Anjaan links kholne se pehle check karo.")


async def button(update, context):
    q = update.callback_query
    await q.answer()
    action, _, arg = q.data.partition(":")
    if action == "s" and arg in qr.STYLES:
        uid = update.effective_user.id
        if qr.STYLES[arg][5] and not is_premium(await db.get(uid)):
            return await reply(update, "💎 Ye Premium style hai. /premium")
        await db.update(uid, style=arg, fg=None, bg=None)
        if context.user_data.get("last"):
            return await deliver(update, context, context.user_data["last"])
        return await reply(update, f"✅ Style set: {arg}. Ab text bhejo.")
    if action == "a" and arg in qr.ART_PRESETS:
        return await make_art(update, context, context.user_data.get("art", ""), qr.ART_PRESETS[arg])
    if action == "c" and arg in cards.THEMES:
        return await make_card(update, context, arg)
    if action == "p" and arg in cards.THEMES:
        return await make_poster(update, context, arg)
    screens = {"card": card_start, "check": start, "styles": styles, "me": dashboard, "refer": refer, "premium": premium_info}
    if action in screens:
        return await screens[action](update, context)
    if action in HELP:
        await reply(update, HELP[action])


# ---------- admin ----------
def admin_only(fn):
    async def wrapper(update, context):
        if update.effective_user.id in C.ADMIN_IDS:
            await fn(update, context)
    return wrapper


@admin_only
async def admin(update, context):
    s = await db.stats()
    await reply(update, f"🛠 <b>Admin Panel</b>\nUsers: {s['users']} (24h: +{s['new']})\n"
                        f"Premium: {s['premium']}\nQR made: {s['qrs']}\nCodes: {s['codes']}\n\n"
                        "/gencode DAYS USES COUNT\n/gencode DAYS USES MYCODE\n/codes\n/delcode CODE\n"
                        "/addprem ID DAYS\n/delprem ID\n/ban ID\n/unban ID\n"
                        "/broadcast (kisi message pe reply karke)")


@admin_only
async def gencode(update, context):
    a = context.args
    try:
        days, uses = int(a[0]), int(a[1]) if len(a) > 1 else 1
        third = a[2] if len(a) > 2 else "1"
        if not (0 < days <= 3650 and 0 < uses <= 100000):
            raise ValueError
    except (ValueError, IndexError):
        return await reply(update, "Use: /gencode DAYS [USES] [COUNT ya CUSTOMNAME]")
    if third.isdigit():
        names = [f"QR-{secrets.token_hex(4).upper()}" for _ in range(min(int(third), 50))]
    else:
        names = [third.upper()[:32]]
    made = [n for n in names if await db.create_code(n, days, uses)]
    if not made:
        return await reply(update, "❌ Code bana nahi (naam pehle se hai?).")
    await reply(update, f"🎟 {days} din, {uses} use(s):\n" +
                "\n".join(f"<code>/redeem {html.escape(n)}</code>" for n in made))


@admin_only
async def codes(update, context):
    rows = await db.codes()
    await reply(update, "\n".join(f"<code>{html.escape(r['code'])}</code> {r['days']}d {r['uses']}/{r['max_uses']}"
                                  for r in rows) or "Koi code nahi.")


@admin_only
async def manage(update, context):
    cmd = update.message.text.split()[0][1:].split("@")[0].lower()
    try:
        if cmd == "delcode":
            done = await db.delete_code(context.args[0].upper())
        else:
            uid = int(context.args[0])
            if cmd == "addprem":
                days = int(context.args[1])
                if not 0 < days <= 3650:
                    raise ValueError
                done = bool(await db.add_premium(uid, days))
            elif cmd == "delprem":
                done = await db.update(uid, premium_until=None)
            else:
                done = await db.update(uid, banned=cmd == "ban")
    except (ValueError, IndexError):
        return await reply(update, "❌ Galat format. /admin dekho.")
    await reply(update, "✅ Done" if done else "❌ Not found")


@admin_only
async def broadcast(update, context):
    source = update.message.reply_to_message
    if not source:
        return await reply(update, "Jo message bhejna hai uspe reply karke /broadcast likho.")
    ids = await db.all_ids()

    async def run():
        sent = 0
        for uid in ids:
            for _ in range(2):
                try:
                    await source.copy(uid)
                    sent += 1
                    break
                except RetryAfter as e:
                    wait = e.retry_after
                    await asyncio.sleep(getattr(wait, "total_seconds", lambda: wait)() + 1)
                except TelegramError:
                    break
            await asyncio.sleep(0.05)
        await reply(update, f"📢 Broadcast complete: {sent}/{len(ids)}")

    await reply(update, f"📢 Sending to {len(ids)} users...")
    context.application.create_task(run())


async def on_error(update, context):
    log.error("Update failed", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        with contextlib.suppress(TelegramError):
            await reply(update, "⚠️ Kuch galat ho gaya, dobara try karo.")


def build():
    app = (Application.builder().token(C.BOT_TOKEN).concurrent_updates(True)
           .defaults(Defaults(parse_mode=ParseMode.HTML)).build())
    app.add_handler(TypeHandler(Update, gate), group=-1)
    commands = {"start": start, "help": start, "styles": styles, "me": dashboard, "refer": refer,
                "premium": premium_info, "color": color, "art": art_cmd, "redeem": redeem,
                "card": card_cmd, "cancel": cancel, "bulk": bulk,
                "admin": admin, "gencode": gencode, "codes": codes, "broadcast": broadcast}
    for name, fn in commands.items():
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(CommandHandler(["delcode", "addprem", "delprem", "ban", "unban"], manage))
    app.add_handler(CommandHandler(list(TYPES), typed))
    app.add_handler(CommandHandler(["standee", "wificard", "poster"], poster_cmd))
    app.add_handler(CallbackQueryHandler(button))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, image))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text))
    app.add_error_handler(on_error)
    return app


async def resolve_channels(bot):
    """Build each force-join link; skip channels the bot cannot see so users are not locked out."""
    ready = []
    for chat, link in C.CHANNELS:
        try:
            info = await bot.get_chat(chat)
            if not link:
                link = (f"https://t.me/{info.username}" if info.username else
                        info.invite_link or (await bot.create_chat_invite_link(chat)).invite_link)
            ready.append((chat, link))
        except TelegramError as e:
            log.warning("FORCE-JOIN OFF for %s: make the bot admin there, then restart (%s)", chat, e)
    C.CHANNELS[:] = ready


SECRET = hashlib.sha256(C.BOT_TOKEN.encode()).hexdigest()
STATE = {}


@contextlib.asynccontextmanager
async def running():
    tg = build()
    async with tg, aiohttp.ClientSession() as http:
        tg.bot_data["http"] = http
        await db.init()
        await resolve_channels(tg.bot)
        await tg.bot.set_my_commands([BotCommand(c, d) for c, d in (
            ("start", "Main menu"), ("card", "Business card"), ("standee", "UPI scan and pay poster"),
            ("wificard", "WiFi poster"), ("poster", "Custom QR poster"), ("bulk", "Bulk QR"), ("cancel", "Cancel"),
            ("styles", "QR styles"), ("art", "AI art QR"),
            ("color", "Custom colours"), ("me", "Dashboard"), ("refer", "Refer and earn"),
            ("redeem", "Redeem code"), ("premium", "Premium"))])
        await tg.start()
        if C.URL:  # Render
            await tg.bot.set_webhook(f"{C.URL}/telegram", secret_token=SECRET, allowed_updates=ALLOWED)
        else:  # local
            await tg.updater.start_polling(allowed_updates=ALLOWED)
        log.info("Bot started (%s)", "webhook" if C.URL else "polling")
        try:
            yield tg
        finally:
            if tg.updater.running:
                await tg.updater.stop()
            await tg.stop()
            await db.close()


async def app(scope, receive, send):
    """ASGI entry point, so both `uvicorn bot:app` and `python bot.py` work."""
    if scope["type"] == "lifespan":
        await receive()
        try:
            async with running() as STATE["tg"]:
                await send({"type": "lifespan.startup.complete"})
                await receive()
        except Exception as e:
            log.exception("Startup failed")
            await send({"type": "lifespan.startup.failed", "message": str(e)})
            return
        await send({"type": "lifespan.shutdown.complete"})
        return
    if scope["type"] != "http":
        return
    body, more = b"", True
    while more:
        message = await receive()
        body += message.get("body", b"")
        more = message.get("more_body", False)
    status = 200
    if scope["path"] == "/telegram" and scope["method"] == "POST":
        if dict(scope["headers"]).get(b"x-telegram-bot-api-secret-token", b"") != SECRET.encode():
            status = 403
        else:
            tg = STATE["tg"]
            await tg.update_queue.put(Update.de_json(json.loads(body), tg.bot))
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"OK"})


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=C.PORT)
