#!/usr/bin/env python3
"""MyAuto -> Telegram: уведомления об объявлениях со словом «срочно» + оценка цены."""
import json, os, re, statistics, sys, time, urllib.parse, urllib.request

TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
STATE = "seen.json"
LIST_PAGES = 5          # сколько страниц свежих объявлений смотреть
MAX_PRICE_USD = float(os.environ.get("MAX_PRICE_USD", "10000"))  # присылать только до этой цены
MAX_OVER_PCT = 5.0       # дороже медианы аналогов больше чем на столько % не присылать
SEND_UNKNOWN = os.environ.get("SEND_UNKNOWN", "1") == "1"  # присылать, если аналогов мало
COMP_PAGES = 3          # сколько страниц аналогов брать для оценки цены
API = "https://api2.myauto.ge/ru/products"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://www.myauto.ge",
    "Referer": "https://www.myauto.ge/",
}

# срочно / urgent / სასწრაფოდ и латиница (saswrafod, sasrafod и т.п.)
URGENT = re.compile(
    r"срочн|urgent|asap|სასწრაფო|საჩქარო|sas?c?h?wra?f|sasrafo|saswrafo",
    re.IGNORECASE)


def http_json(url, data=None):
    req = urllib.request.Request(url, data=data, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def first(d, *keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, "", 0, "0"):
            return v
    return None


def num(v):
    try:
        return float(str(v).replace(",", "").replace(" ", ""))
    except (TypeError, ValueError):
        return None


def fetch(params, pages):
    items = []
    for p in range(1, pages + 1):
        q = dict(params, Page=p)
        data = http_json(API + "?" + urllib.parse.urlencode(q))
        got = (data.get("data") or {}).get("items") or data.get("items") or []
        if not got:
            break
        items += got
        time.sleep(1)
    return items


def car_id(c):
    return str(first(c, "car_id", "id"))


def price_usd(c):
    return num(first(c, "price_usd"))


def km(c):
    return num(first(c, "car_run_km", "mileage_km", "mileage"))


def year(c):
    return first(c, "prod_year", "year")


def urgent_snippet(c):
    text = " ".join(str(c.get(k) or "") for k in
                    ("car_desc", "description", "title", "extra_features", "comment"))
    m = URGENT.search(text)
    if not m:
        return None
    s, e = max(0, m.start() - 60), min(len(text), m.end() + 80)
    return ("…" if s else "") + text[s:e].replace("\n", " ").strip() + ("…" if e < len(text) else "")


def comparables(c):
    """Похожие объявления: та же марка/модель, год ±1, похожий пробег."""
    man, model, y = first(c, "man_id"), first(c, "model_id"), num(year(c))
    if not (man and model and y):
        return []
    params = {"TypeID": 0, "ForRent": 0, "Mans": f"{man}.{model}",
              "ProdYearFrom": int(y) - 1, "ProdYearTo": int(y) + 1,
              "CurrencyID": 1, "MileageType": 1, "SortOrder": 1}
    try:
        items = fetch(params, COMP_PAGES)
    except Exception as e:
        print("comparables error:", e)
        return []
    my_id, my_km, out = car_id(c), km(c), []
    for x in items:
        if car_id(x) == my_id or str(x.get("man_id")) != str(man) or str(x.get("model_id")) != str(model):
            continue
        p = price_usd(x)
        if not p or p < 500:
            continue
        xk = km(x)
        if my_km and xk and not (0.6 * my_km <= xk <= 1.4 * my_km + 10000):
            continue
        out.append(p)
    return out


def verdict(c):
    p = price_usd(c)
    if not p:
        return "💬 Цена не указана или договорная, оценить нельзя.", None
    # 1) собственная оценка MyAuto, если сайт её отдаёт
    site = num(first(c, "predicted_price", "predictedPrice", "predicted_price_usd"))
    comps = comparables(c)
    lines, d = [], None
    if len(comps) >= 5:
        med = statistics.median(comps)
        d = (p - med) / med * 100
        if d <= -15:   tag = "🟢 НИЖЕ рынка"
        elif d <= -5:  tag = "🟢 Чуть ниже рынка"
        elif d < 5:    tag = "🟡 В рынке"
        elif d < 15:   tag = "🟠 Чуть выше рынка"
        else:          tag = "🔴 ВЫШЕ рынка"
        lines.append(f"{tag}: {d:+.0f}% к медиане аналогов ${med:,.0f} "
                     f"(аналогов: {len(comps)}, от ${min(comps):,.0f} до ${max(comps):,.0f})")
    else:
        lines.append(f"⚪ Мало аналогов ({len(comps)}), уверенно оценить нельзя.")
    if site and site > 500:
        lines.append(f"📊 Оценка самого MyAuto: ${site:,.0f}")
    lines.append("⚠️ Оценка по объявлениям, а не по сделкам. Состояние, комплектацию и "
                 "историю машины проверяйте сами.")
    return "\n".join(lines), d


def tg(method, payload):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    req = urllib.request.Request(url, json.dumps(payload).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def notify(c, snippet, targets, vtext):
    cid = car_id(c)
    link = f"https://www.myauto.ge/ru/pr/{cid}"
    title = " ".join(str(x) for x in (first(c, "man_name", "make"), first(c, "model_name", "car_model", "model"),
                                      year(c)) if x) or f"Объявление {cid}"
    p, k = price_usd(c), km(c)
    head = f"🔥 СРОЧНО: {title}\n"
    if p: head += f"💵 ${p:,.0f}"
    if k: head += f"   🛣 {k:,.0f} км"
    text = (f"{head}\n\n«{snippet}»\n\n{vtext}\n\n{link}")
    for t in list(targets):
        try:
            tg("sendMessage", {"chat_id": t, "text": text[:4000],
                               # превью ссылки (фото и заголовок) показывается над текстом
                               "link_preview_options": {"url": link, "show_above_text": True}})
        except urllib.error.HTTPError as e:
            print("send error", t, e.code)
            if e.code in (400, 403) and str(t) != CHAT_ID:
                targets.discard(t)
                _, g = load_chats()
                json.dump({"offset": load_chats()[0], "chats": sorted(x for x in g if str(x) != str(t))}, open(CHATS, "w"))   # бота убрали из чата
        time.sleep(0.5)


CHATS = "chats.json"


def load_chats():
    try:
        d = json.load(open(CHATS))
        return d.get("offset", 0), set(d.get("chats", []))
    except Exception:
        return 0, set()


def sync_chats():
    """Читает, куда бота добавили. Принимает только группы, куда его добавили вы."""
    offset, chats = load_chats()
    try:
        r = tg("getUpdates", {"offset": offset, "timeout": 0,
                              "allowed_updates": ["my_chat_member", "message"]})
    except Exception as e:
        print("getUpdates error:", e)
        return offset, chats
    for u in r.get("result", []):
        offset = max(offset, u["update_id"] + 1)
        ev = u.get("my_chat_member")
        if ev:
            chat, who, status = ev["chat"], ev["from"]["id"], ev["new_chat_member"]["status"]
            if chat["type"] == "private":
                continue
            if status in ("left", "kicked"):
                chats.discard(chat["id"])
            elif str(who) == CHAT_ID:
                if chat["id"] not in chats:
                    chats.add(chat["id"])
                    try:
                        tg("sendMessage", {"chat_id": chat["id"],
                                           "text": "✅ Бот подключён. Буду присылать срочные объявления MyAuto."})
                    except Exception as e:
                        print("welcome error:", e)
            else:   # добавил кто-то посторонний
                try:
                    tg("leaveChat", {"chat_id": chat["id"]})
                except Exception as e:
                    print("leave error:", e)
            continue
        m = u.get("message")   # запасной вариант: вы написали боту в группе
        if m and m["chat"]["type"] != "private" and str(m.get("from", {}).get("id")) == CHAT_ID:
            chats.add(m["chat"]["id"])
    json.dump({"offset": offset, "chats": sorted(chats)}, open(CHATS, "w"))
    return offset, chats


def load_seen():
    try:
        return set(json.load(open(STATE)))
    except Exception:
        return None


def main():
    if not TOKEN or not CHAT_ID:
        sys.exit("Нет TELEGRAM_TOKEN или TELEGRAM_CHAT_ID (добавьте в GitHub Secrets)")
    _, groups = sync_chats()
    targets = {CHAT_ID} | {str(g) for g in groups}
    seen = load_seen()
    first_run = seen is None
    seen = seen or set()
    items = fetch({"TypeID": 0, "ForRent": 0, "Mans": "", "CurrencyID": 1,
                   "MileageType": 1, "SortOrder": 1}, LIST_PAGES)
    if not items:
        sys.exit("API не вернул объявлений: формат или адрес мог измениться")
    if os.environ.get("DEBUG"):
        print("Поля объявления:", sorted(items[0].keys()))
    new = [c for c in items if car_id(c) not in seen]
    sent = 0
    if not first_run:
        for c in sorted(new, key=lambda c: num(car_id(c)) or 0):
            p = price_usd(c)
            if not p or p > MAX_PRICE_USD:
                continue   # дороже лимита или цена не указана
            sn = urgent_snippet(c)
            if sn:
                vtext, d = verdict(c)
                if d is None and not SEND_UNKNOWN:
                    continue
                if d is not None and d >= MAX_OVER_PCT:
                    print("пропущено, выше рынка:", car_id(c), f"{d:+.0f}%")
                    continue
                notify(c, sn, targets, vtext)
                sent += 1
                time.sleep(1)
    elif os.environ.get("TEST_ALERT"):
        # тест: покажет, как выглядит сообщение, на первом объявлении
        notify(items[0], "тестовое сообщение: срочно", targets, verdict(items[0])[0])
    seen |= {car_id(c) for c in items}
    json.dump(sorted(seen)[-3000:], open(STATE, "w"))
    print(f"Просмотрено {len(items)}, новых {len(new)}, отправлено {sent}, чатов {len(targets)}")


if __name__ == "__main__":
    main()
