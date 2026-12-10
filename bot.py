#!/usr/bin/env python3
"""Квартирный Радар: SS.LV -> Telegram. Новые объявления «Сдают» по фильтру
каждого пользователя. Настройки меняются командами прямо в Телеграме.

Запуск:
  python bot.py              — работает постоянно (на своём ПК)
  python bot.py --loop 270   — работает 270 секунд и выходит (GitHub Actions)
  python bot.py --once       — одна проверка и выход

TG_TOKEN — токен бота, TG_CHAT_ID — chat_id владельца (переменные окружения
или поля "token"/"chat_id" в config.json). Только стандартная библиотека Python.
"""
import base64
import hashlib
import hmac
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
STATE_PATH = os.path.join(HERE, "state.bin")
OLD_SEEN_PATH = os.path.join(HERE, "seen.json")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
CHECK_EVERY = 120  # секунд между проверками ss.lv

HELP = """🏠 <b>КВАРТИРНЫЙ РАДАР</b>
Присылаю новые объявления «Сдают» с ss.lv, как только они появляются.
━━━━━━━━━━━━━━
⚙️ <b>Мой фильтр</b> — посмотреть и поменять кнопками
🔎 <b>Показать сейчас</b> — 3 последних подходящих
⏸ <b>Пауза</b> / ▶️ <b>Включить</b> — уведомления
👥 <b>Пригласить друга</b> — у него будут свои настройки
━━━━━━━━━━━━━━
⌨️ <b>Можно и командами:</b>
💶 <code>/price 200 400</code> — цена в месяц
🚪 <code>/rooms 2</code> — комнат от 2
📐 <code>/area 40</code> — площадь от 40 м²
📍 <code>/districts Иманта, Дзирциемс</code> — районы"""


MAIN_KB = {"keyboard": [["⚙️ Мой фильтр", "🔎 Показать сейчас"],
                        ["⏸ Пауза", "▶️ Включить"],
                        ["👥 Пригласить друга", "❓ Помощь"]],
           "resize_keyboard": True, "is_persistent": True}
BUTTON_CMDS = {"⚙️ Мой фильтр": "/settings", "🔎 Показать сейчас": "/test", "⏸ Пауза": "/pause",
               "▶️ Включить": "/resume", "👥 Пригласить друга": "/invite", "❓ Помощь": "/help"}
POPULAR = ["imanta", "ilguciems", "dzeguzhkalns", "zolitude", "zasulauks", "agenskalns", "centre",
           "teika", "purvciems", "plyavnieki", "kengarags", "ziepniekkalns", "yugla", "mezhciems",
           "shampeteris-pleskodale", "dreilini"]


def btn(text, data):
    return {"text": text, "callback_data": data}


# ---------------- утилиты ----------------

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
    m = re.search(r"\d[\d\s,.]*", s or "")
    if not m:
        return None
    t = m.group(0).replace(" ", "").replace(",", "").rstrip(".")
    try:
        return float(t)
    except ValueError:
        return None


def norm(s):
    s = unicodedata.normalize("NFKD", s.lower())
    return re.sub(r"[^a-zа-яё]", "", "".join(c for c in s if not unicodedata.combining(c)))


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default


# ---------------- зашифрованное состояние ----------------
# Репозиторий публичный, поэтому список пользователей и их фильтры
# храним зашифрованными (ключ выводится из токена бота).

def _stream(key, nonce, n):
    out = b""
    i = 0
    while len(out) < n:
        out += hashlib.sha256(key + nonce + i.to_bytes(8, "big")).digest()
        i += 1
    return out[:n]


def save_state(state, token):
    if ALBUMS:  # фото для кнопки «Все фото» храним для последних 300 объявлений
        al = state.setdefault("albums", {})
        al.update(ALBUMS)
        ALBUMS.clear()
        for k in list(al)[:-300]:
            al.pop(k)
    key = hashlib.sha256(("state:" + token).encode()).digest()
    raw = json.dumps(state, ensure_ascii=False).encode()
    nonce = os.urandom(16)
    ct = bytes(a ^ b for a, b in zip(raw, _stream(key, nonce, len(raw))))
    mac = hmac.new(key, nonce + ct, hashlib.sha256).digest()
    with open(STATE_PATH, "wb") as fh:
        fh.write(base64.b64encode(nonce + mac + ct))


def load_state(token):
    try:
        with open(STATE_PATH, "rb") as fh:
            blob = base64.b64decode(fh.read())
    except FileNotFoundError:
        return None
    key = hashlib.sha256(("state:" + token).encode()).digest()
    nonce, mac, ct = blob[:16], blob[16:48], blob[48:]
    if not hmac.compare_digest(mac, hmac.new(key, nonce + ct, hashlib.sha256).digest()):
        print("state.bin не расшифровывается (сменился токен?) — начинаю заново")
        return None
    return json.loads(bytes(a ^ b for a, b in zip(ct, _stream(key, nonce, len(ct)))))


# ---------------- ss.lv ----------------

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
        img = re.search(r'<img[^>]+?(?:data-src|src)="(https?://i\.ss\.[a-z]+/gallery/[^"]+)"', row)
        price_txt = cells[-1]
        ri = next((i for i, c in enumerate(cells[:-1])
                   if re.fullmatch(r"\d{1,2}|Citi|Другое|Cits", c)), None)
        if ri is None:
            continue
        ads.append({
            "id": ad_id,
            "url": "https://www.ss.lv" + link.group(1),
            "img": re.sub(r"\.th\d\.", ".800.", img.group(1)) if img else "",
            "thumb": img.group(1) if img else "",
            "title": clean(title.group(1)) if title else "",
            "address": ", ".join(cells[:ri]),
            "rooms": num(cells[ri]),
            "m2": num(cells[ri + 1]) if ri + 1 < len(cells) - 1 else None,
            "floor": cells[ri + 2] if ri + 2 < len(cells) - 1 else "",
            "price": num(price_txt),
            "price_txt": price_txt,
        })
    return ads


_index_cache = {}


def district_index(city):
    """slug -> 'Русское название / Latviešu nosaukums'"""
    if city in _index_cache:
        return _index_cache[city]
    found = {}
    for lang in ("ru", "lv"):
        try:
            page = http_get(f"https://www.ss.lv/{lang}/real-estate/flats/{city}/")
        except Exception as ex:
            print("Не смог открыть список районов:", ex)
            continue
        for slug, name in re.findall(
                rf'href="/{lang}/real-estate/flats/{city}/([a-z0-9-]+)/"[^>]*>(.*?)</a>', page, re.S):
            if slug in ("search", "rss", "other"):
                continue
            n = clean(name)
            found[slug] = found[slug] + " / " + n if slug in found and n not in found[slug] else found.get(slug, n)
    if found:
        _index_cache[city] = found
    return found


def resolve(city, words):
    idx = district_index(city)
    slugs, bad = [], []
    for w in words:
        w = w.strip()
        q = norm(w)
        if not q:
            continue
        hit = None
        if w in idx:
            hit = w
        else:
            hit = next((s for s, n in idx.items() if q == norm(s)), None) or \
                  next((s for s, n in idx.items() if q in norm(n) or q in norm(s)), None)
        (slugs if hit else bad).append(hit or w)
    return list(dict.fromkeys(slugs)), bad


def dname(state, slug):
    n = state["dnames"].get(slug, slug)
    return n.split(" / ")[0]


def in_range(v, lo, hi):
    if v is None:
        return lo is None and hi is None
    return not ((lo is not None and v < lo) or (hi is not None and v > hi))


def matches(ad, f):
    if f.get("only_monthly", True) and not re.search(r"мес|mēn", ad["price_txt"], re.I):
        return False
    if not in_range(ad["price"], f.get("price_min"), f.get("price_max")):
        return False
    if not in_range(ad["rooms"], f.get("rooms_min"), f.get("rooms_max")):
        return False
    if not in_range(ad["m2"], f.get("m2_min"), f.get("m2_max")):
        return False
    text = (ad["title"] + " " + ad["address"]).lower()
    return not any(w.lower() in text for w in f.get("exclude_words", []))


# ---------------- Telegram ----------------

class TG:
    def __init__(self, token):
        self.token = token

    def call(self, method, timeout=30, **params):
        data = urllib.parse.urlencode(
            {k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in params.items()}).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{self.token}/{method}", data=data)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)

    def send(self, chat_id, text, **extra):
        try:
            self.call("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
                      disable_web_page_preview=extra.pop("no_preview", False), **extra)
        except Exception as ex:
            print("Ошибка отправки:", ex)
        time.sleep(0.5)


LINE = "━━━━━━━━━━━━━━"


def map_query(address):
    """'Kurzemes pr. 94' -> 'Kurzemes prospekts 94, Rīga, Latvia'; 'Anniņmuižas 38' -> '... iela 38 ...'"""
    a = address.split(",")[-1].strip() or address
    a = re.sub(r"\bpr\.?(?=\s|$)", "prospekts", a)
    a = re.sub(r"\bbulv\.?(?=\s|$)", "bulvāris", a)
    a = re.sub(r"\bgatve\b|\bg\.(?=\s)", "gatve", a)
    if not re.search(r"iela|prospekts|bulvāris|gatve|dambis|šoseja|laukums|krastmala|ceļš|aleja", a, re.I):
        a = re.sub(r"\s+(\d)", r" iela \1", a, count=1) if re.search(r"\d", a) else a + " iela"
    return a + ", Rīga, Latvia"


def ad_buttons(ad, n_photos=0):
    maps = "https://www.google.com/maps/search/?api=1&query=" + urllib.parse.quote(map_query(ad["address"]))
    rows = [[{"text": "🔗 Открыть объявление", "url": ad["url"]},
             {"text": "🗺 На карте", "url": maps}]]
    if n_photos > 1:
        rows.append([{"text": f"📸 Все фото ({n_photos})", "callback_data": "ph:" + ad["id"]}])
    return {"inline_keyboard": rows}


def fetch_photos(ad):
    """Все фото объявления (до 10) со страницы объявления, в размере 800px."""
    photos = [ad["img"]] if ad.get("img") else []
    try:
        page = http_get(ad["url"])
    except Exception as ex:
        print("Не смог открыть объявление для фото:", ex)
        return photos
    folder = ad["thumb"].rsplit("/", 1)[0] + "/" if ad.get("thumb") else None
    for url in re.findall(r'https?://i\.ss\.[a-z]+/gallery/[^"\'\s)]+?\.(?:t|th2|800|1200)\.jpg', page):
        if folder and not url.startswith(folder):
            continue  # чужие картинки (реклама, похожие объявления)
        big = re.sub(r"\.(?:t|th2|1200)\.jpg$", ".800.jpg", url)
        photos.append(big)
    out, ids = [], set()
    for u in photos:  # одна и та же фотка бывает под двумя адресами — оставляем одну
        m = re.search(r"(\d+)\.\d+\.jpg$", u)
        key = m.group(1) if m else u
        if key not in ids:
            ids.add(key)
            out.append(u)
    return out[:10]


ALBUMS = {}  # id объявления -> список фото (для кнопки «Все фото»)


def send_ad(tg, chat_id, ad, district, header="🆕 НОВАЯ КВАРТИРА", photos=None):
    """Одна квартира = одно сообщение: обложка + описание + кнопки."""
    text = fmt(ad, district, header)
    photos = fetch_photos(ad) if photos is None else photos
    if len(photos) > 1:
        ALBUMS[ad["id"]] = photos
    kb = ad_buttons(ad, len(photos))
    for photo in dict.fromkeys(([photos[0]] if photos else []) + ([ad["thumb"]] if ad.get("thumb") else [])):
        try:
            tg.call("sendPhoto", chat_id=chat_id, photo=photo, caption=text[:1024],
                    parse_mode="HTML", reply_markup=kb)
            time.sleep(0.5)
            return
        except Exception as ex:
            print("Фото не отправилось:", ex)
    tg.send(chat_id, text, reply_markup=kb, no_preview=True)


def fmt(ad, district, header="🆕 НОВАЯ КВАРТИРА"):
    e = html.escape
    lines = [f"<b>{header}</b>", f"📍 <b>{e(district)}</b>", LINE,
             f"💶 <b>{e(ad['price_txt'])}</b>"]
    info = []
    if ad["rooms"]:
        r = int(ad["rooms"])
        info.append(f"🚪 {r} " + ("комната" if r == 1 else "комнаты" if r < 5 else "комнат"))
    if ad["m2"]:
        info.append(f"📐 {ad['m2']:g} м²")
    if info:
        lines.append("   ".join(info))
    if ad["floor"]:
        lines.append(f"🏢 Этаж {e(ad['floor'])}")
    if ad["address"]:
        lines.append(f"🏠 {e(ad['address'])}")
    if ad["title"]:
        t = ad["title"] if len(ad["title"]) <= 160 else ad["title"][:157].rsplit(" ", 1)[0] + "…"
        lines += [LINE, f"<i>{e(t)}</i>"]
    return "\n".join(lines)


# ---------------- бот ----------------

class Bot:
    def __init__(self, cfg, token, owner):
        self.cfg, self.token, self.owner = cfg, token, str(owner)
        self.tg = TG(token)
        self.city = cfg.get("city", "riga")
        self.invite_code = hashlib.sha256(("invite:" + token).encode()).hexdigest()[:12]
        self.state = load_state(token) or self.new_state()
        self.state.setdefault("dnames", {})
        self.state.setdefault("known", [])
        if self.owner not in self.state["users"]:
            self.add_user(self.owner, "владелец", announce=False)
        self.username = None

    def new_state(self):
        seen = load_json(OLD_SEEN_PATH, [])  # перенос со старой версии
        return {"users": {}, "seen": seen, "known": [], "offset": 0, "dnames": {}}

    def add_user(self, chat_id, name, announce=True):
        f = dict(self.cfg.get("filter", {}))
        self.state["users"][chat_id] = {
            "name": name, "paused": False, "filter": f,
            "districts": list(self.cfg.get("districts", ["imanta"]))}
        if announce:
            self.tg.send(chat_id, "👋 <b>Готово! Ты подписан на Квартирный Радар.</b>\n\n" + HELP,
                         reply_markup=MAIN_KB)
            self.tg.send(chat_id, self.settings_text(chat_id), reply_markup=self.settings_kb(chat_id))

    # ----- проверка ss.lv -----
    def check(self, test_chat=None):
        users = self.state["users"]
        wanted = sorted({d for u in users.values() for d in u["districts"]})
        seen = set(self.state["seen"])
        known = set(self.state["known"])
        if any(d not in self.state["dnames"] for d in wanted):
            idx = district_index(self.city)
            for d in wanted:
                if d in idx:
                    self.state["dnames"][d] = idx[d]
        found = []
        for d in wanted:
            try:
                ads = parse_list(http_get(f"https://www.ss.lv/ru/real-estate/flats/{self.city}/{d}/hand_over/"))
            except Exception as ex:
                print(f"Не смог открыть район {d}: {ex}")
                continue
            print(f"{d}: {len(ads)} объявлений на странице" + (f", фото: {ads[0]['img']}" if ads else ""))
            found += [(d, a) for a in ads]
            if d not in known:  # новый район: текущие объявления считаем старыми
                seen |= {a["id"] for a in ads}
                known.add(d)

        if test_chat:
            u = users[test_chat]
            hits = [(d, a) for d, a in found if d in u["districts"] and matches(a, u["filter"])][:3]
            self.tg.send(test_chat, f"🔎 Из {len(found)} последних объявлений в твоих районах подходит "
                                    f"{len(hits)}." + (" Вот 3 последних для примера (они могут быть и не сегодняшние — "
                                    "это просто проверка фильтра; сами уведомления приходят только о новых):" if hits else ""))
            for d, a in hits:
                send_ad(self.tg, test_chat, a, dname(self.state, d), header="🔎 ПРИМЕР ПОД ТВОЙ ФИЛЬТР")
            return

        new = [(d, a) for d, a in found if a["id"] not in seen]
        sent = 0
        for d, a in reversed(new):
            for cid, u in users.items():
                if not u["paused"] and d in u["districts"] and matches(a, u["filter"]):
                    if "photos" not in a:
                        a["photos"] = fetch_photos(a)
                    send_ad(self.tg, cid, a, dname(self.state, d), photos=a["photos"])
                    sent += 1
        old = set(self.state["seen"])
        seen |= {a["id"] for _, a in new}
        self.state["seen"] = (self.state["seen"] + sorted(seen - old))[-6000:]
        self.state["known"] = sorted(known)
        print(f"Новых объявлений: {len(new)}, отправлено сообщений: {sent}")
        return len(new), sent

    # ----- команды -----
    def settings_text(self, cid):
        u = self.state["users"][cid]
        f = u["filter"]
        if any(d not in self.state["dnames"] for d in u["districts"]):
            for sl, n in district_index(self.city).items():
                self.state["dnames"].setdefault(sl, n)

        def rng(lo, hi, unit=""):
            if lo is None and hi is None:
                return "не важно"
            if hi is None:
                return f"от {lo:g}{unit}"
            if lo is None:
                return f"до {hi:g}{unit}"
            return f"{lo:g}–{hi:g}{unit}" if lo != hi else f"{lo:g}{unit}"
        ds = ", ".join(dname(self.state, d) for d in u["districts"]) or "—"
        return ("⚙️ <b>ТВОЙ ФИЛЬТР</b>\n" + LINE + "\n"
                f"📍 <b>Районы:</b> {html.escape(ds)}\n"
                f"💶 <b>Цена:</b> {rng(f.get('price_min'), f.get('price_max'), ' €')} в месяц\n"
                f"🚪 <b>Комнат:</b> {rng(f.get('rooms_min'), f.get('rooms_max'))}\n"
                f"📐 <b>Площадь:</b> {rng(f.get('m2_min'), f.get('m2_max'), ' м²')}\n"
                + LINE + "\n"
                f"🔔 Уведомления: {'⏸ <b>на паузе</b>' if u['paused'] else '✅ <b>включены</b>'}\n\n"
                "👇 Нажми, что хочешь поменять")

    def settings_kb(self, cid):
        paused = self.state["users"][cid]["paused"]
        return {"inline_keyboard": [
            [btn("💶 Цена", "m:price"), btn("🚪 Комнаты", "m:rooms")],
            [btn("📐 Площадь", "m:area"), btn("📍 Районы", "m:dist")],
            [btn("▶️ Включить уведомления", "resume") if paused else btn("⏸ Пауза", "pause")]]}

    def handle_callback(self, cq):
        cid = str(cq["message"]["chat"]["id"])
        mid = cq["message"]["message_id"]
        data = cq.get("data", "")
        users = self.state["users"]
        try:
            self.tg.call("answerCallbackQuery", callback_query_id=cq["id"],
                         text="" if data.startswith("m:") else "📸 Загружаю фото…" if data.startswith("ph:") else "✅ Сохранено")
        except Exception:
            pass
        if cid not in users:
            return
        if data.startswith("ph:"):
            photos = self.state.setdefault("albums", {}).get(data[3:]) or ALBUMS.get(data[3:])
            if not photos:
                return self.tg.send(cid, "Фото этого объявления уже недоступны — открой его на ss.lv 🔗")
            try:
                self.tg.call("sendMediaGroup", chat_id=cid, media=[{"type": "photo", "media": x} for x in photos],
                             reply_to_message_id=mid, timeout=60)
            except Exception as ex:
                print("Альбом не отправился:", ex)
                self.tg.send(cid, "Не получилось загрузить фото — открой объявление на ss.lv 🔗")
            return
        u, f = users[cid], users[cid]["filter"]

        def edit(text, kb):
            try:
                self.tg.call("editMessageText", chat_id=cid, message_id=mid, text=text,
                             parse_mode="HTML", reply_markup=kb)
            except Exception as ex:
                if "not modified" not in str(ex):
                    self.tg.send(cid, text, reply_markup=kb)

        back = [btn("⬅️ Назад", "back")]
        if data == "m:price":
            edit("💶 <b>Сколько готов платить в месяц?</b>\n\nСвоя сумма: <code>/price 250 450</code>", {
                "inline_keyboard": [[btn("до 300 €", "p::300"), btn("до 400 €", "p::400"), btn("до 500 €", "p::500")],
                                    [btn("200–400 €", "p:200:400"), btn("300–500 €", "p:300:500"),
                                     btn("400–600 €", "p:400:600")],
                                    [btn("Любая цена", "p::")], back]})
        elif data == "m:rooms":
            edit("🚪 <b>Сколько комнат?</b>", {
                "inline_keyboard": [[btn("1+", "r:1:"), btn("2+", "r:2:"), btn("3+", "r:3:")],
                                    [btn("Только 1", "r:1:1"), btn("Только 2", "r:2:2"), btn("Только 3", "r:3:3")],
                                    [btn("Любое число", "r::")], back]})
        elif data == "m:area":
            edit("📐 <b>Площадь от скольки м²?</b>", {
                "inline_keyboard": [[btn("30+", "a:30"), btn("40+", "a:40"), btn("50+", "a:50"), btn("60+", "a:60")],
                                    [btn("Не важно", "a:0")], back]})
        elif data == "m:dist" or data.startswith("d:") or data.startswith("dp:"):
            page = 0
            if data.startswith("dp:"):
                page = int(data[3:])
            elif data.startswith("d:"):
                slug, _, pg = data[2:].partition(":")
                page = int(pg or 0)
                if slug in u["districts"]:
                    if len(u["districts"]) > 1:
                        u["districts"].remove(slug)
                else:
                    u["districts"].append(slug)
            idx = district_index(self.city)
            for sl, n in idx.items():
                self.state["dnames"].setdefault(sl, n)
            # все районы Риги: сначала выбранные, потом популярные, потом остальные по алфавиту
            rest = sorted((x for x in idx if x not in POPULAR), key=lambda x: dname(self.state, x))
            order = list(dict.fromkeys(u["districts"] + [x for x in POPULAR if x in idx] + rest))
            per = 16
            pages = max(1, (len(order) + per - 1) // per)
            page = min(page, pages - 1)
            chunk = order[page * per:(page + 1) * per]
            rows, row = [], []
            for sl in chunk:
                row.append(btn(("✅ " if sl in u["districts"] else "▫️ ") + dname(self.state, sl),
                               f"d:{sl}:{page}"))
                if len(row) == 2:
                    rows.append(row)
                    row = []
            if row:
                rows.append(row)
            nav = []
            if page > 0:
                nav.append(btn("◀️ Назад", f"dp:{page - 1}"))
            if pages > 1:
                nav.append(btn(f"{page + 1}/{pages}", f"dp:{page}"))
            if page < pages - 1:
                nav.append(btn("Ещё ▶️", f"dp:{page + 1}"))
            if nav:
                rows.append(nav)
            rows.append([btn("✔️ Готово", "back")])
            chosen = ", ".join(dname(self.state, x) for x in u["districts"])
            edit("📍 <b>Районы Риги</b> — нажимай, чтобы включить ✅ или выключить ▫️\n\n"
                 f"Сейчас выбраны: <b>{html.escape(chosen)}</b>", {"inline_keyboard": rows})
        else:
            if data.startswith("p:"):
                lo, hi = data[2:].split(":")
                f["price_min"], f["price_max"] = (float(lo) if lo else None), (float(hi) if hi else None)
            elif data.startswith("r:"):
                lo, hi = data[2:].split(":")
                f["rooms_min"], f["rooms_max"] = (float(lo) if lo else None), (float(hi) if hi else None)
            elif data.startswith("a:"):
                f["m2_min"], f["m2_max"] = (float(data[2:]) or None), None
            elif data == "pause":
                u["paused"] = True
            elif data == "resume":
                u["paused"] = False
            edit(self.settings_text(cid), self.settings_kb(cid))

    def handle(self, msg):
        cid = str(msg["chat"]["id"])
        text = (msg.get("text") or "").strip()
        if not text:
            return
        text = BUTTON_CMDS.get(text, text)
        cmd, _, arg = text.partition(" ")
        cmd = cmd.split("@")[0].lower()
        arg = arg.strip()
        users = self.state["users"]

        if cmd == "/start":
            if cid in users:
                self.tg.send(cid, HELP, reply_markup=MAIN_KB)
            elif arg == self.invite_code:
                name = msg["chat"].get("first_name") or msg["chat"].get("username") or cid
                self.add_user(cid, name)
                self.tg.send(self.owner, f"👤 К боту подключился новый пользователь: {html.escape(name)}")
            else:
                self.tg.send(cid, "🔒 Это личный бот. Попроси у владельца ссылку-приглашение.")
            return
        if cid not in users:
            self.tg.send(cid, "🔒 Это личный бот. Попроси у владельца ссылку-приглашение.")
            return

        u, f = users[cid], users[cid]["filter"]
        nums = [float(x) for x in re.findall(r"\d+(?:[.,]\d+)?", arg.replace(",", "."))]

        if cmd in ("/help", "/menu"):
            self.tg.send(cid, HELP, reply_markup=MAIN_KB)
        elif cmd == "/settings":
            self.tg.send(cid, self.settings_text(cid), reply_markup=self.settings_kb(cid))
        elif cmd == "/price":
            if not nums:
                return self.tg.send(cid, "Напиши так: <code>/price 200 400</code>")
            f["price_min"], f["price_max"] = (nums[0], nums[1]) if len(nums) > 1 else (None, nums[0])
            if f["price_min"] is not None and f["price_min"] > f["price_max"]:
                f["price_min"], f["price_max"] = f["price_max"], f["price_min"]
            self.tg.send(cid, "✅ Сохранил.\n\n" + self.settings_text(cid), reply_markup=self.settings_kb(cid))
        elif cmd == "/rooms":
            if not nums:
                return self.tg.send(cid, "Напиши так: <code>/rooms 2</code> (от 2) или <code>/rooms 2 3</code>")
            f["rooms_min"] = nums[0] or None
            f["rooms_max"] = nums[1] if len(nums) > 1 else None
            self.tg.send(cid, "✅ Сохранил.\n\n" + self.settings_text(cid), reply_markup=self.settings_kb(cid))
        elif cmd == "/area":
            if not nums:
                return self.tg.send(cid, "Напиши так: <code>/area 40</code> или <code>/area 0</code> — не важно")
            f["m2_min"] = nums[0] or None
            f["m2_max"] = nums[1] if len(nums) > 1 else None
            self.tg.send(cid, "✅ Сохранил.\n\n" + self.settings_text(cid), reply_markup=self.settings_kb(cid))
        elif cmd == "/districts":
            idx = district_index(self.city)
            if not arg:
                allnames = ", ".join(sorted(n.split(" / ")[0] for n in idx.values()))
                return self.tg.send(cid, "Напиши районы через запятую, например:\n"
                                         "<code>/districts Иманта, Ильгюциемс, Дзирциемс</code>\n\n"
                                         f"Все районы Риги на ss.lv: {html.escape(allnames)}")
            slugs, bad = resolve(self.city, re.split(r"[,;\n]+", arg))
            if not slugs:
                return self.tg.send(cid, "Не нашёл таких районов на ss.lv: " + html.escape(", ".join(bad))
                                    + "\nОтправь /districts без слов, чтобы увидеть список.")
            for s in slugs:
                self.state["dnames"][s] = idx.get(s, s)
            u["districts"] = slugs
            extra = ("\n⚠️ Не нашёл: " + html.escape(", ".join(bad))) if bad else ""
            self.tg.send(cid, "✅ Сохранил." + extra + "\n\n" + self.settings_text(cid),
                         reply_markup=self.settings_kb(cid))
        elif cmd == "/pause":
            u["paused"] = True
            self.tg.send(cid, "⏸ <b>Уведомления на паузе.</b>\nВключить — кнопка «▶️ Включить» внизу.")
        elif cmd == "/resume":
            u["paused"] = False
            self.tg.send(cid, "✅ <b>Уведомления включены.</b> Пришлю, как появится новое.")
        elif cmd == "/test":
            self.tg.send(cid, "🔎 Смотрю ss.lv…")
            self.check(test_chat=cid)
        elif cmd == "/check":
            self.tg.send(cid, "🔄 Проверяю ss.lv…")
            r = self.check()
            new, sent = r if r else (0, 0)
            self.tg.send(cid, f"Готово. Новых объявлений с прошлой проверки: {new}. "
                              + ("Подходящие я уже прислал выше." if sent else "Подходящих под фильтр нет."))
        elif cmd == "/invite":
            uname = self.username or "твой_бот"
            self.tg.send(cid, "Отправь эту ссылку другу. Он нажмёт «Start», и у него будут свои настройки:\n"
                              f"https://t.me/{uname}?start={self.invite_code}", no_preview=True)
        elif cmd == "/users" and cid == self.owner:
            lines = [f"• {html.escape(v['name'])} — <code>{k}</code>" + (" ⏸" if v["paused"] else "")
                     for k, v in users.items()]
            self.tg.send(cid, "👥 Пользователи:\n" + "\n".join(lines) + "\n\nУдалить: <code>/kick id</code>")
        elif cmd == "/kick" and cid == self.owner:
            if arg in users and arg != self.owner:
                users.pop(arg)
                self.tg.send(cid, "Удалил.")
            else:
                self.tg.send(cid, "Нет такого id (или это ты сам).")
        else:
            self.tg.send(cid, "Не понял 🤔 Список команд: /help")

    def setup_menu(self):
        try:
            self.username = self.tg.call("getMe")["result"]["username"]
            cmds = [("settings", "Мой фильтр"), ("price", "Цена: /price 200 400"),
                    ("rooms", "Комнаты: /rooms 2"), ("area", "Площадь: /area 40"),
                    ("districts", "Районы"), ("test", "Показать подходящие сейчас"),
                    ("check", "Проверить ss.lv сейчас"), ("pause", "Пауза"), ("resume", "Включить"),
                    ("invite", "Пригласить друга"), ("help", "Помощь")]
            self.tg.call("setMyCommands", commands=[{"command": c, "description": d} for c, d in cmds])
        except Exception as ex:
            print("setup_menu:", ex)

    def get_updates(self, wait):
        params = urllib.parse.urlencode({"offset": self.state["offset"], "timeout": wait,
                                         "allowed_updates": json.dumps(["message", "callback_query"])})
        url = f"https://api.telegram.org/bot{self.token}/getUpdates?{params}"
        try:
            with urllib.request.urlopen(url, timeout=wait + 15) as r:
                return json.load(r).get("result", [])
        except Exception as ex:
            print("getUpdates:", ex)
            time.sleep(3)
            return []

    def process_updates(self, wait):
        for upd in self.get_updates(wait):
            self.state["offset"] = upd["update_id"] + 1
            try:
                if "message" in upd:
                    self.handle(upd["message"])
                elif "callback_query" in upd:
                    self.handle_callback(upd["callback_query"])
            except Exception as ex:
                print("Ошибка команды:", ex)

    def run(self, seconds=None):
        self.setup_menu()
        if seconds == 0:  # --once
            try:
                self.process_updates(0)
                self.check()
            finally:
                save_state(self.state, self.token)
            return
        end = time.time() + seconds if seconds else None
        next_check = 0
        try:
            while end is None or time.time() < end - 5:
                if time.time() >= next_check:
                    try:
                        self.check()
                    except Exception as ex:
                        print("Ошибка проверки:", ex)
                    next_check = time.time() + CHECK_EVERY
                    save_state(self.state, self.token)
                left = (end - time.time() - 5) if end else 50
                wait = int(max(0, min(50, next_check - time.time(), left)))
                self.process_updates(wait)
        finally:
            save_state(self.state, self.token)


def main():
    cfg = load_json(CONFIG_PATH, {})
    token = os.environ.get("TG_TOKEN") or cfg.get("token", "")
    owner = os.environ.get("TG_CHAT_ID") or str(cfg.get("chat_id", ""))
    if not token or not owner:
        sys.exit("Нужны TG_TOKEN и TG_CHAT_ID (переменные окружения или config.json)")
    bot = Bot(cfg, token, owner)
    if "--send-test" in sys.argv:  # одно тестовое объявление владельцу, состояние не меняем
        u = bot.state["users"][bot.owner]
        for d in u["districts"]:
            ads = [a for a in parse_list(http_get(
                f"https://www.ss.lv/ru/real-estate/flats/{bot.city}/{d}/hand_over/")) if matches(a, u["filter"])]
            if ads:
                bot.state["dnames"].setdefault(d, district_index(bot.city).get(d, d))
                print("Фото в объявлении:", len(fetch_photos(ads[0])), fetch_photos(ads[0])[:3])
                send_ad(bot.tg, bot.owner, ads[0], dname(bot.state, d), header="🧪 ТЕСТОВОЕ ОБЪЯВЛЕНИЕ")
                bot.tg.send(bot.owner, "👇 Внизу появилось меню с кнопками. «⚙️ Мой фильтр» — поменять настройки нажатиями.",
                            reply_markup=MAIN_KB)
                print("Тест отправлен:", ads[0]["url"])
                return
        bot.tg.send(bot.owner, "🧪 Тест: сейчас на первых страницах нет квартир под твой фильтр.")
        return
    if "--once" in sys.argv:
        bot.run(0)
    elif "--loop" in sys.argv:
        bot.run(int(sys.argv[sys.argv.index("--loop") + 1]))
    else:
        print("Работаю. Остановить: Ctrl+C")
        bot.run()


if __name__ == "__main__":
    main()
