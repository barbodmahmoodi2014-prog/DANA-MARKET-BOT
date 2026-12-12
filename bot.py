
import html
import logging
import os
import sqlite3
import time
from datetime import datetime, timezone

import requests

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]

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

session = requests.Session()
session.headers.update({
    "User-Agent": "DANABOT-TRACKER/1.0"
})


def connect_db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    with connect_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS prices (
                item_id TEXT PRIMARY KEY,
                price REAL NOT NULL
            )
        """)
        conn.commit()


def get_prices():
    response = session.get(PRICE_API_URL, timeout=20)
    response.raise_for_status()

    payload = response.json()
    items = payload.get("items")

    if not isinstance(items, list):
        raise ValueError("Invalid price API response")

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

    with connect_db() as conn:
        for item_id, item in items.items():
            current = float(item["price"])

            old = conn.execute(
                "SELECT price FROM prices WHERE item_id = ?",
                (item_id,)
            ).fetchone()

            if old is not None and current != float(old[0]):
                changes.append((
                    item_id,
                    float(old[0]),
                    current,
                    str(item.get("updated_utc") or "")
                ))

            conn.execute("""
                INSERT INTO prices(item_id, price)
                VALUES (?, ?)
                ON CONFLICT(item_id)
                DO UPDATE SET price=excluded.price
            """, (item_id, current))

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
        f"{direction}: "
        f"<b>{fa(number(abs(new - old)))} {unit}</b>\n"
        f"زمان داده: {stamp} UTC\n"
        f'منبع: <a href="{SOURCE_URL}">NerkhAra</a>'
    )


def send_to_channel(message):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    response = session.post(
        url,
        data={
            "chat_id": CHANNEL_ID,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True
        },
        timeout=20
    )

    response.raise_for_status()

    result = response.json()

    if not result.get("ok"):
        raise RuntimeError("Telegram rejected the message")


def tracker_loop():
    while True:
        try:
            items = get_prices()
            changes = save_and_detect(items)

            for item_id, old, new, updated in changes:
                message = make_message(
                    item_id, old, new, updated
                )
                send_to_channel(message)
                log.info("Notification sent: %s", item_id)

            if not changes:
                log.info("No price changes")

        except Exception:
            log.exception("Tracking cycle failed")

        time.sleep(POLL_SECONDS)


def main():
    init_db()
    log.info("DANABOT TRACKER started")
    tracker_loop()


if __name__ == "__main__":
    main()
