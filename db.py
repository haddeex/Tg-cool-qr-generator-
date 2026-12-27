import asyncio
import logging
from datetime import datetime, timedelta, timezone

import asyncpg

import config as C

pool = temp_server = None
IST = timezone(timedelta(hours=5, minutes=30))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id BIGINT PRIMARY KEY, name TEXT, username TEXT, joined TIMESTAMPTZ DEFAULT now(),
  premium_until TIMESTAMPTZ, banned BOOLEAN DEFAULT FALSE,
  referred_by BIGINT, ref_credited BOOLEAN DEFAULT FALSE, refs INT DEFAULT 0,
  style TEXT DEFAULT 'classic', fg TEXT, bg TEXT,
  day DATE, qr_used INT DEFAULT 0, ai_used INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS codes(
  code TEXT PRIMARY KEY, days INT, max_uses INT, uses INT DEFAULT 0, created TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS redemptions(
  code TEXT REFERENCES codes(code) ON DELETE CASCADE, user_id BIGINT, PRIMARY KEY(code, user_id));
CREATE TABLE IF NOT EXISTS history(
  id BIGSERIAL PRIMARY KEY, user_id BIGINT, data TEXT, created TIMESTAMPTZ DEFAULT now());
CREATE INDEX IF NOT EXISTS history_user ON history(user_id);
"""


def today():
    return datetime.now(IST).date()


async def init():
    global pool, temp_server
    dsn = C.DATABASE_URL
    if not dsn:
        import pgserver
        logging.getLogger("qrbot").warning("DATABASE_URL not set: TEMPORARY database, data is lost on restart")
        temp_server = await asyncio.to_thread(pgserver.get_server, "/tmp/qrbot-pg")
        dsn = temp_server.get_uri()
    pool = await asyncpg.create_pool(dsn, min_size=0, max_size=5,
                                     statement_cache_size=0, max_inactive_connection_lifetime=60)
    await pool.execute(SCHEMA)


async def close():
    await pool.close()


async def upsert(uid, name, username, ref):
    return await pool.fetchrow(
        "INSERT INTO users(id,name,username,referred_by) VALUES($1,$2,$3,(SELECT id FROM users WHERE id=$4)) "
        "ON CONFLICT(id) DO UPDATE SET name=$2, username=$3 RETURNING *", uid, name, username, ref)


async def get(uid):
    return await pool.fetchrow("SELECT * FROM users WHERE id=$1", uid)


async def update(uid, **fields):  # column names come only from our code
    sets = ",".join(f"{k}=${i}" for i, k in enumerate(fields, 2))
    return await pool.execute(f"UPDATE users SET {sets} WHERE id=$1", uid, *fields.values()) != "UPDATE 0"


async def use(uid, col, limit):
    """Atomically take one unit of today's quota."""
    await pool.execute("UPDATE users SET day=$2, qr_used=0, ai_used=0 WHERE id=$1 AND day IS DISTINCT FROM $2",
                       uid, today())
    return await pool.fetchval(
        f"UPDATE users SET {col}={col}+1 WHERE id=$1 AND {col}<$2 RETURNING 1", uid, limit) is not None


async def refund(uid, col):
    await pool.execute(f"UPDATE users SET {col}=GREATEST({col}-1,0) WHERE id=$1", uid)


async def add_premium(uid, days, conn=None):
    return await (conn or pool).fetchval(
        "UPDATE users SET premium_until=GREATEST(COALESCE(premium_until,now()),now())+make_interval(days=>$2) "
        "WHERE id=$1 RETURNING premium_until", uid, days)


async def credit_referral(uid):
    async with pool.acquire() as c, c.transaction():
        ref = await c.fetchval("UPDATE users SET ref_credited=TRUE WHERE id=$1 AND NOT ref_credited "
                               "AND referred_by IS NOT NULL RETURNING referred_by", uid)
        if not ref:
            return None
        count = await c.fetchval("UPDATE users SET refs=refs+1 WHERE id=$1 RETURNING refs", ref)
        if count is None:
            return None
        reward = count % C.REF_GOAL == 0
        if reward:
            await add_premium(ref, C.REF_DAYS, c)
        return ref, count, reward


async def create_code(code, days, uses):
    return await pool.fetchval("INSERT INTO codes(code,days,max_uses) VALUES($1,$2,$3) "
                               "ON CONFLICT DO NOTHING RETURNING 1", code, days, uses) is not None


async def redeem(uid, code):
    async with pool.acquire() as c, c.transaction():
        row = await c.fetchrow("SELECT * FROM codes WHERE code=$1 FOR UPDATE", code)
        if not row:
            return "❌ Invalid code."
        if row["uses"] >= row["max_uses"]:
            return "❌ Code already fully used."
        if not await c.fetchval("INSERT INTO redemptions VALUES($1,$2) ON CONFLICT DO NOTHING RETURNING 1", code, uid):
            return "❌ Tum ye code pehle use kar chuke ho."
        await c.execute("UPDATE codes SET uses=uses+1 WHERE code=$1", code)
        until = await add_premium(uid, row["days"], c)
        return f"🎉 {row['days']} din Premium add ho gaya! Valid till {until:%d %b %Y}."


async def codes():
    return await pool.fetch("SELECT * FROM codes ORDER BY created DESC LIMIT 30")


async def delete_code(code):
    return await pool.execute("DELETE FROM codes WHERE code=$1", code) != "DELETE 0"


async def add_history(uid, data):
    label = "WiFi QR (hidden)" if data.startswith("WIFI:") else data[:50]
    await pool.execute("INSERT INTO history(user_id,data) VALUES($1,$2)", uid, label)


async def history(uid):
    total = await pool.fetchval("SELECT count(*) FROM history WHERE user_id=$1", uid)
    rows = await pool.fetch("SELECT data FROM history WHERE user_id=$1 ORDER BY id DESC LIMIT 5", uid)
    return total, [r["data"] for r in rows]


async def all_ids():
    return [r["id"] for r in await pool.fetch("SELECT id FROM users WHERE NOT banned")]


async def stats():
    return await pool.fetchrow(
        "SELECT (SELECT count(*) FROM users) users,"
        "(SELECT count(*) FROM users WHERE joined>now()-interval '1 day') new,"
        "(SELECT count(*) FROM users WHERE premium_until>now()) premium,"
        "(SELECT count(*) FROM history) qrs,(SELECT count(*) FROM codes) codes")
