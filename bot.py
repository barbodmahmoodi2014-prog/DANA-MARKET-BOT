
import html
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone

import requests
import telebot

BOT_TOKEN = os.environ["BOT_TOKEN"]
PRICE_API_URL = os.getenv(
    "PRICE_API_URL",
    "https://nerkhara.com/api/v1/latest.json"
)
POLL_SECONDS = max(60, int(os.getenv("POLL_SECONDS", "600")))
DB_PATH = os.getenv("DB_PATH", "tracker.db")
SOURCE_URL = "https://nerkhara.com/en/api/"

TRACKED = {
    "usd": ("دلار آمریکا", "تومان"),
    "usdt": ("تتر", "تومان"),
    "gold-18k": ("طلای ۱۸ عیار", "تومان"),
    "gold-mesghal": ("مثقال طلا", "تومان"),
    "xau": ("انس جهانی طلا", "دلار"),
    "xag": ("انس جهانی نقره", "دلار"),
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)
log = logging.getLogger("danabot-tracker")

bot = telebot.TeleBot(BOT_TOKEN, threaded=False)
http = requests.Session()
http.headers.update({"User-Agent": "DANABOT-TRACKER/1.0"})
db_lock = threading.RLock()


def connect_db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db():
    with db_lock, connect_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS subscribers (
                chat_id INTEGER PRIMARY KEY
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS prices (
                item_id TEXT PRIMARY KEY,
                price REAL NOT NULL,
                updated_utc TEXT,
                saved_at TEXT NOT NULL
            )
        """)
        conn.commit()


def get_subscribers():
    with db_lock, connect_db() as conn:
        return [
            row[0]
            for row in conn.execute(
                "SELECT chat_id FROM subscribers"
            )
        ]


def get_prices():
    response = http.get(PRICE_API_URL, timeout=20)
    response.raise_for_status()

    payload = response.json()
    items = payload.get("items")

    if not isinstance(items, list):
        raise ValueError("Invalid API response")

    result = {}

    for item in items:
        if not isinstance(item, dict):
            continue

        item_id = item.get("id")
        price = item.get("price")

        if (
            item_id in TRACKED
            and isinstance(price, (int, float))
            and price > 0
            and item.get("stale") is not True
        ):
            result[item_id] = item

    if not result:
        raise ValueError("No fresh prices available")

    return result


def number(value):
    value = float(value)

    if value.is_integer():
        return f"{int(value):,}"

    return f"{value:,.4f}".rstrip("0").rstrip(".")


def fa(value):
    return str(value).translate(
        str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
    )


def save_and_detect(items):
    changes = []
    now = datetime.now(timezone.utc).isoformat()

    with db_lock, connect_db() as conn:
        for item_id, item in items.items():
            current = float(item["price"])
            updated = str(item.get("updated_utc") or "")

            old = conn.execute(
                "SELECT price FROM prices WHERE item_id = ?",
                (item_id,)
            ).fetchone()

            if old is not None and current != float(old[0]):
                changes.append(
                    (item_id, float(old[0]), current, updated)
                )

            conn.execute("""
                INSERT INTO prices(
                    item_id, price, updated_utc, saved_at
                )
                VALUES (?, ?, ?, ?)
                ON CONFLICT(item_id) DO UPDATE SET
                    price=excluded.price,
                    updated_utc=excluded.updated_utc,
                    saved_at=excluded.saved_at
            """, (item_id, current, updated, now))

        conn.commit()

    return changes


def make_message(item_id, old, new, updated):
    name, unit = TRACKED[item_id]

    if new > old:
        arrow = "🔺"
        direction = "افزایش"
    else:
        arrow = "🔻"
        direction = "کاهش"

    stamp = html.escape(
        updated.replace("T", " ")[:16] or "نامشخص"
    )

    return (
        f"{arrow} <b>{name}</b>\n"
        f"قیمت جدید: <b>{fa(number(new))} {unit}</b>\n"
        f"قیمت قبلی: {fa(number(old))} {unit}\n"
        f"{direction}: <b>{fa(number(abs(new-old)))} {unit}</b>\n"
        f"زمان داده: {stamp} UTC\n"
        f'منبع: <a href="{SOURCE_URL}">NerkhAra</a>'
    )


def send_changes(changes):
    subscribers = get_subscribers()

    for item_id, old, new, updated in changes:
        message = make_message(
            item_id, old, new, updated
        )

        for chat_id in subscribers:
            try:
                bot.send_message(
                    chat_id,
                    message,
                    disable_web_page_preview=True
                )
            except Exception:
                log.exception(
                    "Could not send message to %s",
                    chat_id
                )


def tracker_loop():
    while True:
        try:
            items = get_prices()
            changes = save_and_detect(items)

            if changes:
                log.info(
                    "%s price changes detected",
                    len(changes)
                )
                send_changes(changes)
            else:
                log.info("No price changes")

        except Exception:
            log.exception("Price tracking failed")

        time.sleep(POLL_SECONDS)


def main():
    init_db()

    log.info("DANABOT TRACKER started