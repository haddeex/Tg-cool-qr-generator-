import os
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from dotenv import load_dotenv

load_dotenv()


def _db_url(url):
    # asyncpg does not accept Neon's channel_binding parameter
    u = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(u.query) if k != "channel_binding"]
    return urlunsplit(u._replace(query=urlencode(q)))


def _channel(s):
    chat, _, link = s.partition("|")
    chat = chat.strip().replace("https://t.me/", "@")
    if chat.lstrip("-").isdigit():
        return int(chat), link
    return "@" + chat.lstrip("@"), link


BOT_TOKEN = os.environ["BOT_TOKEN"].strip()
DATABASE_URL = _db_url(os.getenv("DATABASE_URL", "").strip())  # empty = temporary database
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
CHANNELS = [_channel(c.strip()) for c in (os.getenv("FORCE_CHANNELS") or os.getenv("FORCE_CHANNELS_ID", "")).split(",") if c.strip()]
CF_ACCOUNT_ID = os.getenv("CF_ACCOUNT_ID", "").strip()
CF_API_TOKEN = os.getenv("CF_API_TOKEN", "").strip()
POLLINATIONS_API_KEY = os.getenv("POLLINATIONS_API_KEY", "").strip()
URL = (os.getenv("RENDER_EXTERNAL_URL") or os.getenv("WEBHOOK_URL") or "").rstrip("/")
PORT = int(os.getenv("PORT", "10000"))

DEVELOPER = "@quitsoul"
FREE_QR, PREMIUM_QR = 10, 500      # QR per day
FREE_AI, PREMIUM_AI = 2, 20        # AI art per day
REF_GOAL, REF_DAYS = 3, 3          # every 3 referrals = 3 days premium
