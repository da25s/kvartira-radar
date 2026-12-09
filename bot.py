#!/usr/bin/env python3
"""SS.LV -> Telegram: присылает новые объявления о сдаче квартир по твоему фильтру.

Запуск:
  python bot.py              — работает постоянно, проверяет каждые N минут (на своём ПК)
  python bot.py --once       — одна проверка и выход (для GitHub Actions)
  python bot.py --chat-id    — показать твой chat_id (сначала напиши боту что-нибудь)
  python bot.py --test       — прислать в Телеграм 3 последних подходящих объявления

Токен и chat_id берутся из переменных окружения TG_TOKEN / TG_CHAT_ID
или из config.json (поля "token" / "chat_id").
Нужен только Python 3.8+, без дополнительных библиотек.
"""
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
SEEN_PATH = os.path.join(HERE, "seen.json")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


# ---------- утилиты ----------

def http_get(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept-Language": "ru,lv;q=0.9,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def clean(s):
    s = re.sub(r"<br\s*/?>", ", ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", html.unescape(s)).replace("\xa0", " ").strip(" ,")


def num(s):
    """'1,200 €/мес.' -> 1200.0 ; '50' -> 50.0 ; 'Другое' -> None"""
    m = re.search(r"\d[\d\s,.]*", s or "")
    if not m:
        return None
    t = m.group(0).replace(" ", "").replace(",", "").rstrip(".")
    try:
        return float(t)
    except ValueError:
        return None


# ---------- парсинг ss.lv ----------

ROW_RE = re.compile(r'<tr[^>]*\bid="tr_(\d+)"[^>]*>(.*?)</tr>', re.S | re.I)
CELL_RE = re.compile(r'<td[^>]*class="[^"]*msga2-o[^"]*"[^>]*>(.*?)</td>', re.S | re.I)


def parse_list(page):
    ads = []
    for ad_id, row in ROW_RE.findall(page):
        link = re.search(r'href="(/msg/[^"]+?\.html)"', row)
        cells = [clean(c) for c in CELL_RE.findall(row)]
        if not link or len(cells) < 3:
            continue
        title = re.search(r'class="am"[^>]*>(.*?)</a>', row, re.S)
        img = re.search(r'<img[^>]+src="([^"]+)"', row)
        price_txt = cells[-1]
        # колонка "комнаты" — первая, где просто число или "Другое/Citi"
        ri = next((i for i, c in enumerate(cells[:-1])
                   if re.fullmatch(r"\d{1,2}|Citi|Другое|Cits", c)), None)
        if ri is None:
            continue
        ads.append({
            "id": ad_id,
            "url": "https://www.ss.lv" + link.group(1),
            "title": clean(title.group(1)) if title else "",
            "img": img.group(1) if img else "",
            "address": ", ".join(cells[:ri]),
            "rooms": num(cells[ri]),
            "m2": num(cells[ri + 1]) if ri + 1 < len(cells) - 1 else None,
            "floor": cells[ri + 2] if ri + 2 < len(cells) - 1 else "",
            "price": num(price_txt),
            "price_txt": price_txt,
        })
    return ads


def in_range(v, lo, hi):
    if v is None:
        return lo is None and hi is None
    if lo is not None and v < lo:
        return False
    if hi is not None and v > hi:
        return False
    return True


def matches(ad, f):
    if f.get("only_monthly", True) and not re.search(r"мес|mēn", ad["price_txt"], re.I):
        return False  # отсекаем посуточную аренду и т.п.
    if not in_range(ad["price"], f.get("price_min"), f.get("price_max")):
        return False
    if not in_range(ad["rooms"], f.get("rooms_min"), f.get("rooms_max")):
        return False
    if not in_range(ad["m2"], f.get("m2_min"), f.get("m2_max")):
        return False
    text = (ad["title"] + " " + ad["address"]).lower()
    if any(w.lower() in text for w in f.get("exclude_words", [])):
        return False
    return True


# ---------- Telegram ----------

def tg(token, method, **params):
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=data)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def fmt(ad, district):
    e = html.escape
    parts = [f"<b>{e(ad['price_txt'])}</b>"]
    if ad["rooms"]:
        parts.append(f"{int(ad['rooms'])} комн.")
    if ad["m2"]:
        parts.append(f"{ad['m2']:g} м²")
    if ad["floor"]:
        parts.append(f"эт. {e(ad['floor'])}")
    lines = ["🏠 " + " · ".join(parts),
             f"📍 {e(ad['address'])} ({e(district)})"]
    if ad["title"]:
        lines.append(e(ad["title"][:200]))
    lines.append(ad["url"])
    return "\n".join(lines)


def send(token, chat_id, text):
    try:
        tg(token, "sendMessage", chat_id=chat_id, text=text, parse_mode="HTML")
    except Exception as ex:  # не роняем бота из-за одного сообщения
        print("Ошибка отправки в Telegram:", ex)
    time.sleep(1.1)  # лимиты Telegram


# ---------- основная логика ----------

def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default


def save_seen(seen):
    with open(SEEN_PATH, "w", encoding="utf-8") as fh:
        json.dump(seen[-5000:], fh)


def norm(s):
    s = unicodedata.normalize("NFKD", s.lower())
    return re.sub(r"[^a-zа-я]", "", "".join(c for c in s if not unicodedata.combining(c)))


def resolve_districts(cfg):
    """Находит адреса районов на ss.lv по названию: 'Ilguciems' -> нужный slug.
    Работает даже если на сайте название с вариантом в скобках."""
    city = cfg.get("city", "riga")
    wanted = cfg.get("districts", ["all"])
    try:
        page = http_get(f"https://www.ss.lv/ru/real-estate/flats/{city}/")
    except Exception as ex:
        print("Не смог открыть список районов:", ex)
        return [(d, d) for d in wanted]
    found = {}
    for slug, name in re.findall(
            rf'href="/ru/real-estate/flats/{city}/([a-z0-9-]+)/"[^>]*>(.*?)</a>', page, re.S):
        found.setdefault(slug, clean(name))
    out = []
    for d in wanted:
        q = norm(d)
        if d in found or d == "all":
            out.append((d, found.get(d, d)))
            continue
        hit = next((s for s, n in found.items()
                    if q and (q in norm(s) or q in norm(n) or norm(s) in q)), None)
        if hit:
            out.append((hit, found[hit]))
        else:
            print(f"Район '{d}' не найден на ss.lv. Есть: " + "; ".join(f"{k}={v}" for k, v in found.items()))
    return out


def fetch_all(cfg):
    city = cfg.get("city", "riga")
    out = []
    for d, _name in resolve_districts(cfg):
        url = f"https://www.ss.lv/ru/real-estate/flats/{city}/{d}/hand_over/"
        try:
            page = http_get(url)
        except Exception as ex:
            print(f"Не смог открыть {url}: {ex}")
            continue
        ads = parse_list(page)
        print(f"{d}: найдено {len(ads)} объявлений на странице")
        out += [(d, a) for a in ads]
    return out


def check(cfg, token, chat_id, test=False):
    first_run = not os.path.exists(SEEN_PATH)
    seen = load_json(SEEN_PATH, [])
    seen_set = set(seen)
    f = cfg.get("filter", {})
    found = fetch_all(cfg)

    if test:
        hits = [(d, a) for d, a in found if matches(a, f)][:3]
        send(token, chat_id, f"🔎 Тест: подходит {len(hits)} из {len(found)} на первых страницах")
        for d, a in hits:
            send(token, chat_id, fmt(a, d))
        return

    new = [(d, a) for d, a in found if a["id"] not in seen_set]
    if first_run and not cfg.get("send_existing_on_start", False):
        names = [n for _, n in resolve_districts(cfg)]
        send(token, chat_id, "✅ Бот запущен. Слежу за районами: "
             + (", ".join(names) or "— ни один не найден, проверь config.json!")
             + ". Пришлю, как появится новое.")
        new_hits = []
    else:
        new_hits = [(d, a) for d, a in new if matches(a, f)]

    for d, a in reversed(new_hits):  # старые первыми
        send(token, chat_id, fmt(a, d))
    for _, a in new:
        if a["id"] not in seen_set:
            seen.append(a["id"])
            seen_set.add(a["id"])
    save_seen(seen)
    print(f"Новых: {len(new)}, подходят под фильтр и отправлены: {len(new_hits)}")


def main():
    cfg = load_json(CONFIG_PATH, {})
    token = os.environ.get("TG_TOKEN") or cfg.get("token", "")
    chat_id = os.environ.get("TG_CHAT_ID") or str(cfg.get("chat_id", ""))
    if not token:
        sys.exit("Нет токена бота: задай TG_TOKEN или поле token в config.json")

    if "--chat-id" in sys.argv:
        upd = tg(token, "getUpdates").get("result", [])
        chats = {u["message"]["chat"]["id"]: u["message"]["chat"].get("first_name", "")
                 for u in upd if "message" in u}
        print(chats or "Пусто. Напиши своему боту любое сообщение и запусти снова.")
        return
    if not chat_id:
        sys.exit("Нет chat_id: запусти  python bot.py --chat-id  и впиши его в config.json")

    if "--test" in sys.argv:
        check(cfg, token, chat_id, test=True)
    elif "--once" in sys.argv:
        check(cfg, token, chat_id)
    else:
        every = max(2, int(cfg.get("interval_minutes", 5)))
        print(f"Работаю. Проверка каждые {every} мин. Остановить: Ctrl+C")
        while True:
            try:
                check(cfg, token, chat_id)
            except Exception as ex:
                print("Ошибка проверки:", ex)
            time.sleep(every * 60)


if __name__ == "__main__":
    main()
