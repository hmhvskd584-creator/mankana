#!/usr/bin/env python3
"""Оповещения в Telegram о новых «срочных» объявлениях MyAuto.ge.

Запускается по расписанию в GitHub Actions (.github/workflows/bot.yml).
Токен и chat id берутся из секретов репозитория, в код их не вписывайте.
"""
import html
import json
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

TOKEN = os.getenv("TELEGRAM_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

MAX_PAGES = 5       # сколько страниц свежих объявлений смотреть за раз
PAUSE = 1.5         # пауза между запросами к сайту, чтобы не нагружать его
SEEN_FILE = Path(__file__).with_name("seen.json")

API = "https://api2.myauto.ge/ka/products"
HEADERS = {"User-Agent": "Mozilla/5.0 (personal listing alert)", "Accept": "application/json"}

URGENT = re.compile(
    r"(?<![а-яё])(?<!не )срочн"                      # срочно, срочная (не «бессрочный»)
    r"|\bsrochn"                                     # srochno
    r"|(?<!not )\burgent"                            # urgent, urgently
    r"|სასწრაფ(?!ო\s+დახმარ)"                        # срочно (не «скорая помощь»)
    r"|\bsas(?:w|ts|c)ra[fp]",                       # saswrafod, sastsrapod
    re.IGNORECASE,
)


def get_json(url, data=None):
    body = urllib.parse.urlencode(data).encode() if data else None
    request = urllib.request.Request(url, data=body, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def telegram(method, **params):
    return get_json(f"https://api.telegram.org/bot{TOKEN}/{method}", params or None)


def texts(value):
    """Все строки внутри объявления, в любом поле."""
    if isinstance(value, str):
        yield html.unescape(re.sub(r"<[^>]+>", " ", value))
    elif isinstance(value, dict):
        for item in value.values():
            yield from texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from texts(item)


def find_urgent(listing):
    for text in texts(listing):
        match = URGENT.search(text)
        if match:
            start = max(match.start() - 60, 0)
            return " ".join(text[start:match.end() + 120].split())
    return None


def fresh_listings():
    for page in range(1, MAX_PAGES + 1):
        query = urllib.parse.urlencode({"Page": page, "SortOrder": 1})
        items = get_json(f"{API}?{query}")["data"]["items"]
        if not items:
            return
        yield from items
        time.sleep(PAUSE)


def message(listing, car_id, snippet):
    lines = ["🔥 <b>Срочное объявление</b>"]
    if listing.get("prod_year"):
        lines.append(f"Год: {listing['prod_year']}")
    if listing.get("price_usd"):
        lines.append(f"Цена: ${listing['price_usd']}")
    if listing.get("car_run_km"):
        lines.append(f"Пробег: {listing['car_run_km']} км")
    lines.append(f"<i>{html.escape(snippet)}</i>")
    lines.append(f"https://www.myauto.ge/ka/pr/{car_id}")
    return "\n".join(lines)


def check(seen, notify=True):
    """Проверяет новые объявления. При notify=False только запоминает их."""
    for item in fresh_listings():
        car_id = str(item["car_id"])
        if car_id in seen:
            continue
        if notify:
            snippet = find_urgent(item)
            listing = item
            if not snippet:  # полное описание есть на странице объявления
                try:
                    listing = get_json(f"{API}/{car_id}")["data"]["info"]
                    snippet = find_urgent(listing)
                    time.sleep(PAUSE)
                except Exception as error:
                    print(f"{car_id}: не открылось ({error}), повторю позже")
                    continue
            if snippet:
                telegram("sendMessage", chat_id=CHAT_ID, parse_mode="HTML",
                         text=message(listing, car_id, snippet))
                time.sleep(1)
        seen[car_id] = int(time.time())
        save(seen)


def save(seen):
    newest = dict(sorted(seen.items(), key=lambda pair: pair[1])[-20000:])
    temp = SEEN_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(newest))
    temp.replace(SEEN_FILE)


def main():
    """Одна проверка. Расписание задаётся в GitHub Actions."""
    if not TOKEN or not CHAT_ID:
        raise SystemExit("Добавьте секреты TELEGRAM_TOKEN и TELEGRAM_CHAT_ID.")
    seen = json.loads(SEEN_FILE.read_text()) if SEEN_FILE.exists() else {}
    first_run = not seen
    check(seen, notify=not first_run)
    if first_run:
        if not seen:
            raise SystemExit("MyAuto не вернул ни одного объявления.")
        telegram("sendMessage", chat_id=CHAT_ID,
                 text="✅ Бот запущен, буду присылать новые срочные объявления")
    print("проверено")


if __name__ == "__main__":
    main()
