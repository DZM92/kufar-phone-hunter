#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Kufar Phone Hunter — парсер Kufar (kufar.by) для поиска самых выгодных смартфонов
с отправкой оповещений в Telegram-бота.

Критерии поиска (по умолчанию):
  * Диагональ экрана: 6'' и более
  * Встроенная память: 128 / 256 / 512 / 1024 ГБ (1 ТБ)
  * Оперативная память: 8 / 12 / 16 ГБ
  * Наличие NFC
  * Процессор: Qualcomm Snapdragon (полнотекстовый поиск) или Apple A-series (бренд Apple)

API Kufar (неофициальный, публичный, без авторизации):
  GET https://api.kufar.by/search-api/v2/search/rendered-paginated
      ?cat=17010            — категория «Мобильные телефоны»
      &ppm=<код>            — память:  20=128ГБ 25=256ГБ 30=512ГБ 35=1ТБ+
      &ppr=<код>            — RAM:     30=8ГБ   45=12ГБ  50=16ГБ
      &ppd=30               — диагональ 6'' и более
      &phnfc=1              — NFC: да
      &pb=5                 — бренд Apple
      &query=snapdragon     — полнотекстовый поиск (учитывает описание)
      &prc=<коп>            — цена «от» в копейках
      &sort=prc.a           — сортировка: сначала дешевле
      &size=50&cursor=<tok> — пагинация
  Цена price_byn в ответе — в копейках (15000 = 150,00 BYN).

Запуск:
  python kufar_parser.py                 # один цикл: собрать, отослать новые
  python kufar_parser.py --daemon        # цикл каждые POLL_MINUTES минут
  python kufar_parser.py --dry-run       # без отправки в Telegram
  python kufar_parser.py --find-chat     # показать chat_id по входящим сообщениям бота
"""

import argparse
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta

import requests

# ─────────────────────────── Конфигурация ────────────────────────────
# Токен берётся из переменной окружения BOT_TOKEN (в GitHub Actions — из secrets).
# Дефолт пустой: НЕ храните реальный токен в коде, особенно в публичном репозитории.
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHAT_ID = os.getenv("CHAT_ID", "")            # пусто = определить автоматически через getUpdates

# Правила пользователя: дешёвые телефоны на Snapdragon, САМЫЕ дешёвые, до 250 р.
MIN_PRICE_BYN = float(os.getenv("MIN_PRICE_BYN", "50"))    # отсекает «продам за 1 рубль»/наценки
MAX_PRICE_BYN = float(os.getenv("MAX_PRICE_BYN", "250"))   # жёсткий потолок «дешёвых» каналов
TOP_N = int(os.getenv("TOP_N", "10"))                      # максимум объявлений за цикл
MAX_PER_MODEL = int(os.getenv("MAX_PER_MODEL", "2"))       # не более N объявлений одной модели
POLL_MINUTES = int(os.getenv("POLL_MINUTES", "25"))
MONITOR_EVERY_MIN = int(os.getenv("MONITOR_EVERY_MIN", "15"))  # как часто тяжёлый мониторинг в режиме --serve
DAILY_HOUR = int(os.getenv("DAILY_HOUR", "9"))   # час (Минск, UTC+3) ежедневной сводки-отчёта

# ── 🆕 Новинки: свежие публикации/поднятия, подходящие по критериям ──
NEW_MAX_PRICE = float(os.getenv("NEW_MAX_PRICE", "250"))  # потолок канала «дешёвые» (BYN); по правилу — только самое дешёвое до 250
NEW_WINDOW_H = float(os.getenv("NEW_WINDOW_H", "26"))      # окно свежести, часов
NEW_PER_TICK = int(os.getenv("NEW_PER_TICK", "5"))         # карточек за один тик
NEW_PAGES = int(os.getenv("NEW_PAGES", "3"))               # страниц ленты по дате (×100)
NEW_STATE_FILE = "new_ads.json"
PAGE_SIZE = 50                                             # макс. размер страницы API Kufar
PAGES_PER_QUERY = int(os.getenv("PAGES_PER_QUERY", "3"))    # страниц на каждый запрос
REQUEST_DELAY = float(os.getenv("REQUEST_DELAY", "1.2"))   # пауза между запросами к Kufar, сек
STATE_FILE = os.getenv("STATE_FILE", "seen_ads.json")
FLAGSHIP_STATE_FILE = os.getenv("FLAGSHIP_STATE", "flagship_state.json")
BOT_STATE_FILE = os.getenv("BOT_STATE", "bot_state.json")
# «низ обновился вниз»: не меньше чем на max(DROP_MIN_BYN, 1% от прежнего низа)
DROP_MIN_BYN = float(os.getenv("DROP_MIN_BYN", "10"))

# Две подкатегории смартфонов на Kufar: 17010 «Смартфоны» и 17020 «Мобильные
# телефоны» (свалка). Реальные флагманы встречаются в обеих — сканим обе.
CATS_PHONE = ("17010", "17020")
CAT_PHONE = CATS_PHONE[0]                                  # backwards compat
DIAGONAL_PPD = "30"                                        # 6'' и более
NFC_PHNFC = "1"                                            # NFC — да
BRAND_APPLE_PB = "5"

STORAGE_PPM = {128: "20", 256: "25", 512: "30", 1024: "35"}   # 1024 = «1 ТБ и более»
RAM_PPR = {8: "30", 12: "45", 16: "50"}

OK_STORAGE_GB = set(STORAGE_PPM)                             # {128,256,512,1024}
OK_RAM_GB = set(RAM_PPR)                                     # {8,12,16}
# iPhone допускается только в 16/17/18 Pro Max (уточнение пользователя) — иные
# модели/поколения Apple в рассылку не попадают. Слово «iphone» в заголовке не
# обязательно: ветку уже отсекает is_apple (бренд=Apple или «айфон» в названии).
APPLE_OK_RX = re.compile(r"1[678][\s\-]*(?:pro|про)[\s\-]*(?:max|макс)", re.I)
STATE_MAX_ENTRIES = 8000                                     # сколько id хранить в seen_ads.json
# Автосборка памяти: записи об объявлениях, которых нет в выдаче дольше PURGE_DAYS
# суток, удаляются из seen_ads.json и new_ads.json (и, следом, из коммита состояния
# в репозитории). Живые лоты продлевают отметку и не удаляются — повторов не будет.
PURGE_DAYS = float(os.getenv("PURGE_DAYS", "7"))

# Спам/мусор в заголовках (редактируется при необходимости)
EXCLUDE_TITLE_RES = [
    re.compile(r"\bобменя(?:ю|ет)?\b", re.I),
    re.compile(r"^обмен\b", re.I),
    re.compile(r"\bскупка\b|\bвыкуп(?:аем|а)?\b", re.I),
    re.compile(r"\bремонт\b|\bзапчасти\b|\bсоставл(?:яю)?\b", re.I),
    re.compile(r"\bразблок", re.I),
]

SEARCH_API = "https://api.kufar.by/search-api/v2/search/rendered-paginated"
TG_API = f"https://api.telegram.org/bot{BOT_TOKEN}"

HEADERS_KUFAR = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept": "application/json",
    "Referer": "https://www.kufar.by/",
}

log = logging.getLogger("kufar")

# ─────────────────────────── Вспомогательные ────────────────────────────

def parse_gb(text: str):
    """'128 ГБ' -> 128, '1 ТБ и более' -> 1024, '12  ГБ' -> 12, None если не распознано."""
    if not text:
        return None
    t = text.replace("\u00a0", " ").lower()
    m = re.search(r"(\d+)\s*(гб|гбайт|gb|tb|тб)", t)
    if not m:
        return None
    val = int(m.group(1))
    return val * 1024 if m.group(2) in ("tb", "тб") else val


def param(ad: dict, p_name: str):
    """Значение vl параметра объявления по имени p."""
    for p in ad.get("ad_parameters") or []:
        if p.get("p") == p_name:
            return p.get("vl")
    return None


def fmt_byn(kopecks) -> str:
    try:
        v = float(kopecks) / 100.0
    except (TypeError, ValueError):
        return "?"
    return f"{v:,.2f}".replace(",", " ").replace(".", ",") + " BYN"


# ─────────────────────────── Сбор объявлений ────────────────────────────

class KufarClient:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(HEADERS_KUFAR)

    def _get(self, params: dict):
        for attempt in range(1, 4):
            try:
                r = self.session.get(SEARCH_API, params=params, timeout=30)
                if r.status_code == 200:
                    return r.json()
                log.warning("Kufar HTTP %s: %s", r.status_code, r.text[:200])
                if r.status_code in (403, 429):
                    time.sleep(10 * attempt)
            except requests.RequestException as e:
                log.warning("Kufar request error (attempt %s): %s", attempt, e)
            time.sleep(2 * attempt)
        return None


def build_queries():
    """Матрица запросов дешёвого канала: только Snapdragon (правило пользователя:
    «дешёвые до 250 BYN по процессорам Snapdragon, самые дешёвые»). Apple в
    дешёвом канале не ищем — iPhone представлен только группами флагманов."""
    queries = []
    for cat in CATS_PHONE:
        for storage, ppm in STORAGE_PPM.items():
            for ram, ppr in RAM_PPR.items():
                base = {"cat": cat, "lang": "ru", "size": PAGE_SIZE, "sort": "prc.a",
                        "ppd": DIAGONAL_PPD, "phnfc": NFC_PHNFC, "ppm": ppm, "ppr": ppr}
                # ВНИМАНИЕ: параметр prc в API = ТОЧНОЕ совпадение цены, а не «от».
                # MIN/MAX_PRICE_BYN отсекаются на стороне клиента (normalize_ad).
                q_snap = dict(base, query="snapdragon")
                queries.append((f"c{cat} snap {storage}/{ram}", q_snap))
    return queries


def fetch_all(limit_queries: int = 0) -> dict:
    """Возвращает {ad_id: нормализованное объявление} по всем конфигурациям фильтров."""
    client = KufarClient()
    ads = {}
    queries = build_queries()
    if limit_queries:
        queries = queries[:limit_queries]
    for label, params in queries:
        cursor = None
        for page in range(PAGES_PER_QUERY):
            p = dict(params)
            if cursor:
                p["cursor"] = cursor
            data = client._get(p)
            time.sleep(REQUEST_DELAY)
            if not data:
                break
            page_ads = data.get("ads") or []
            log.info("%-26s -> %s шт (total=%s)", label, len(page_ads), data.get("total"))
            for ad in page_ads:
                norm = normalize_ad(ad)
                if norm:
                    ads[norm["id"]] = norm
            pages = (data.get("pagination") or {}).get("pages") or []
            nxt = next((x for x in pages if x.get("label") == "next"), None)
            cursor = nxt.get("token") if nxt else None
            if not cursor:
                break
    return ads


def normalize_ad(ad: dict):
    """Валидация по характеристикам продавца + нормализация. None — объявление не подходит."""
    ad_id = ad.get("ad_id") or ad.get("list_id")
    subject = (ad.get("subject") or "").strip()
    try:
        price = float(ad.get("price_byn")) / 100.0
    except (TypeError, ValueError):
        return None
    if not ad_id or not subject:
        return None
    if price < MIN_PRICE_BYN:
        return None
    if MAX_PRICE_BYN and price > MAX_PRICE_BYN:
        return None
    if any(rx.search(subject) for rx in EXCLUDE_TITLE_RES):
        return None

    ram = parse_gb(param(ad, "phablet_phones_ram"))
    storage = parse_gb(param(ad, "phablet_phones_memory"))
    nfc = (param(ad, "phablet_phones_nfc") or "").strip()
    diag_txt = param(ad, "phablet_phones_diagonal") or ""
    brand = (param(ad, "phones_brand") or "").strip()
    model = (param(ad, "phones_model") or "").strip()

    if ram not in OK_RAM_GB:
        return None
    # память: 128/256/512 или «1 ТБ и более» (любая >= 1024)
    if not (storage in (128, 256, 512) or (storage and storage >= 1024)):
        return None
    if nfc.lower() not in ("да", "yes", "true"):
        return None
    # Диагональ: фильтр ppd=30 уже даёт «6'' и более», но сверяем, если продавец указал число
    mdiag = re.search(r"(\d+[.,]?\d*)", diag_txt)
    if mdiag and float(mdiag.group(1).replace(",", ".")) < 6.0:
        return None

    is_apple = brand.lower() == "apple" or re.search(r"\biphone\b|\bайфон\b", subject, re.I)
    if is_apple:
        # iPhone шлём строго 16/17/18 Pro Max (прямое указание пользователя);
        # остальные модели/поколения Apple отбраковываются, даже если проходят
        # по RAM/памяти/NFC/диагонали.
        if not APPLE_OK_RX.search(subject):
            return None
        cpu = "Apple A-series"
    elif re.search(r"snapdragon|снан?др?а?гон", subject, re.I):
        cpu = "Snapdragon"
    else:
        # Ветку Apple ищём по бренду, Snapdragon-ветку — полным текстом Kufar;
        # если объявление прилетело из snapdragon-запроса, но в названии слова нет —
        # совпадение в описании, считаем валидным.
        cpu = "Snapdragon (в описании)"

    region = param(ad, "region") or ""
    city = param(ad, "area") or ""
    cond = param(ad, "condition") or ""
    images = ad.get("images") or []
    photo = None
    if images and images[0].get("path"):
        photo = "https://rms.kufar.by/v1/list_thumbs_2x/" + images[0]["path"]

    model_key = (f"{brand} {model}".strip().lower() or subject.lower()[:40])
    return {
        "id": int(ad_id),
        "subject": subject,
        "price": price,
        "usd": (float(ad["price_usd"]) / 100.0) if ad.get("price_usd") else None,
        "link": ad.get("ad_link") or f"https://www.kufar.by/item/{ad_id}",
        "ram": ram, "storage": storage,
        "storage_txt": param(ad, "phablet_phones_memory") or f"{storage} ГБ",
        "diag_txt": diag_txt, "cpu": cpu, "is_apple": is_apple,
        "brand": brand, "model": model, "model_key": model_key,
        "region": region, "city": city, "cond": cond,
        "time": ad.get("list_time") or "",
        "photo": photo,
    }


def rank_offers(ads: dict) -> list:
    """Сортировка по возрастанию цены, не более MAX_PER_MODEL одной модели, топ TOP_N."""
    items = sorted(ads.values(), key=lambda a: a["price"])
    per_model, result = {}, []
    for a in items:
        c = per_model.get(a["model_key"], 0)
        if c >= MAX_PER_MODEL:
            continue
        per_model[a["model_key"]] = c + 1
        result.append(a)
        if len(result) >= TOP_N:
            break
    return result


# ─────────────────────────── Состояние (дедупликация) ───────────────────

def load_state(path: str = None) -> dict:
    try:
        with open(path or STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    except OSError:
        return {}


def save_state(state: dict, path: str = None, max_entries: int = None):
    path = path or STATE_FILE
    cap = max_entries or STATE_MAX_ENTRIES
    if len(state) > cap:
        # обрезаем только когда значения сравнимы (seen_ads: id->ts); словарные
        # состояния (flagship/bot) малы и под лимит не попадают
        try:
            state = dict(sorted(state.items(), key=lambda kv: kv[1])[-cap:])
        except TypeError:
            state = dict(list(state.items())[-cap:])
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, path)  # атомарная запись — не бьём файл при обрыве


def refresh_and_prune(state: dict, active_ids, days: float = None,
                      path: str = None) -> int:
    """Самоочистка памяти. Объявления, которые всё ещё в выдаче (active_ids),
    продлеваем на «сейчас», чтобы живой дешёвый лот не удалился и не прислался
    повторно. Удаляем лишь то, чего нет в выдаче дольше `days` суток. Возвращает
    число удалённых записей. Файл перезаписывается только при изменениях."""
    days = PURGE_DAYS if days is None else days
    if days <= 0:                                    # PURGE_DAYS=0 — очистка отключена
        return 0
    now = int(time.time())
    changed = False
    for aid in active_ids:
        key = str(aid)
        if key in state and state[key] != now:
            state[key] = now
            changed = True
    cutoff = now - int(days * 86400)
    stale = [k for k, v in state.items()
             if isinstance(v, (int, float)) and v < cutoff]
    for k in stale:
        del state[k]
    if stale:
        log.info("Самоочистка: удалено %s записей старше %s сут — %s",
                 len(stale), int(days), path or STATE_FILE)
    if stale or changed:
        save_state(state, path)
    return len(stale)


def startup_purge():
    """Однократная сборка мусора при старте процесса (и на ПК-боте, и на серверном
    тике): вычищаем записи об объявлениях старше PURGE_DAYS суток. Здесь без сети и
    без активного множества — чистим строго по возрасту. Мониторинг-цикл затем
    продлевает живые лоты (refresh_and_prune), так что повтор не вырастет сам собой;
    недельный лот, живущий на площадке дольше недели, — сознательная плата за чистоту."""
    if PURGE_DAYS <= 0:
        return 0
    total = 0
    now = int(time.time())
    cutoff = now - int(PURGE_DAYS * 86400)
    for path in (STATE_FILE, NEW_STATE_FILE):
        st = load_state(path)
        if not st:
            continue
        stale = [k for k, v in st.items()
                 if isinstance(v, (int, float)) and v < cutoff]
        for k in stale:
            del st[k]
        if stale:
            save_state(st, path)
            total += len(stale)
    if total:
        log.info("Стартовая самоочистка: удалено %s записей старше %s сут", total,
                 int(PURGE_DAYS))
    return total


# ─────────────────────────── Telegram ───────────────────────────────────

# Разрешённые типы апдейтов. Важно: без явного callback_query Telegram может
# запомнить allowed_updates=["message"] и молча выбрасывать клики по кнопкам.
ALLOWED_UPDATES = json.dumps(["message", "edited_message", "callback_query"])


def tg_call(method: str, payload: dict, files=None, timeout: int = 30):
    for attempt in (1, 2, 3):
        try:
            r = requests.post(f"{TG_API}/{method}", data=payload, files=files, timeout=timeout)
            data = r.json()
            if data.get("ok"):
                return data
            if r.status_code == 429:
                wait = data.get("parameters", {}).get("retry_after", 5)
                log.warning("Telegram flood-control, ждём %s c", wait)
                time.sleep(wait + 1)
                continue
            log.error("Telegram %s -> %s: %s", method, r.status_code, str(data)[:300])
            return None
        except (requests.RequestException, ValueError) as e:
            log.warning("Telegram error (attempt %s): %s", attempt, e)
            time.sleep(2 * attempt)
    return None


def find_chat_id():
    """Определяет chat_id по последним входящим сообщениям бота."""
    data = tg_call("getUpdates", {"timeout": 5, "allowed_updates": ALLOWED_UPDATES})
    if not data:
        return None
    chats = {}
    for upd in data.get("result") or []:
        msg = upd.get("message") or upd.get("channel_post") or {}
        chat = msg.get("chat")
        if chat:
            chats[int(msg["date"])] = chat
    if not chats:
        return None
    _, chat = max(chats.items())
    log.info("Найден чат: id=%s type=%s title=%s", chat.get("id"), chat.get("type"),
             chat.get("title") or chat.get("username"))
    return chat["id"]


def resolve_chat_id():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN не задан. Экспортируйте переменную окружения BOT_TOKEN "
                           "(в GitHub Actions — repository secret).")
    if CHAT_ID:
        return CHAT_ID
    cid = find_chat_id()
    if not cid:
        raise RuntimeError(
            "CHAT_ID не задан и бот ещё не получал сообщений. "
            "Напишите любое сообщение боту @kupars_bot, затем повторите запуск."
        )
    return cid


def ad_caption(a: dict, idx: int = None) -> str:
    prefix = f"{idx}. " if idx else ""
    lines = [
        f"📱 <b>{prefix}{a['subject']}</b>",
        f"💰 <b>{fmt_byn(a['price'] * 100)}</b>" + (f" (≈ ${a['usd']:.0f})" if a.get("usd") else ""),
        f"🧠 RAM {a['ram']} ГБ · 💾 {a['storage_txt']}",
        f"🖥 {a['diag_txt'] or 'экран 6''+'} · NFC ✅",
        f"⚙️ Процессор: {a['cpu']}",
    ]
    geo = ", ".join(x for x in (a["region"], a["city"]) if x)
    if geo or a["cond"]:
        lines.append("📍 " + " · ".join(x for x in (geo, a["cond"]) if x))
    if a["time"]:
        try:
            dt = datetime.strptime(a["time"], "%Y-%m-%dT%H:%M:%SZ")
            lines.append(f"🕒 {dt.strftime('%d.%m %H:%M')}")
        except ValueError:
            pass
    lines.append(f'🔗 <a href="{a["link"]}">Открыть на Kufar</a>')
    return "\n".join(lines)


def send_offer(chat_id, a: dict, idx: int):
    cap = ad_caption(a, idx)
    if a.get("photo"):
        r = tg_call("sendPhoto", {"chat_id": chat_id, "photo": a["photo"],
                                  "caption": cap, "parse_mode": "HTML"})
        if r:
            return True
    return bool(tg_call("sendMessage", {"chat_id": chat_id, "text": cap,
                                        "parse_mode": "HTML", "disable_web_page_preview": "true"}))


def send_text(chat_id, text: str, keyboard: str = None):
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if keyboard:
        payload["reply_markup"] = keyboard
    return tg_call("sendMessage", payload)


# ─────────────────────────── Основной цикл ────────────────────────────

def _filter_defects(client, ads, state) -> list:
    """Оставляет только объявления без дефектов. Дефектные помечаем «виденными»
    (state), чтобы не перекачивать их описание каждый тик."""
    from flagship_lows import defect_reason
    if os.getenv("HUNT_DEFECT_SCAN", "1") != "1":
        return ads
    kept = []
    for a in ads:
        why = defect_reason(client, a)
        if why:
            state[str(a["id"])] = int(time.time())
            save_state(state)
            log.info("Пропуск (дефект: %s): %s | %s", why, a["subject"][:50], a["link"])
        else:
            kept.append(a)
    return kept


def run_cycle(dry_run: bool = False, limit_queries: int = 0) -> int:
    state = load_state()
    first_run = not state
    log.info("Сбор объявлений с Kufar ...")
    ads = fetch_all(limit_queries=limit_queries)
    log.info("Всего подходящих объявлений: %s", len(ads))
    if not dry_run:
        # память: живые лоты продлеваем, исчезнувшие >7 сут удаляем из seen_ads
        refresh_and_prune(state, ads.keys())
    top = rank_offers(ads)
    new = [a for a in top if str(a["id"]) not in state]
    client = KufarClient()
    if new and not dry_run:
        new = _filter_defects(client, new, state)

    if dry_run:
        from flagship_lows import defect_reason
        print("\n=== DRY RUN: топ объявлений ===")
        for i, a in enumerate(top, 1):
            tag = "NEW" if str(a["id"]) not in state else "old"
            d = defect_reason(client, a) if str(a["id"]) not in state else ""
            mark = ("  ⚠ дефект: " + d) if d else ""
            print(f"{i:2d}. [{tag}] {a['subject']} | {fmt_byn(a['price']*100)} | "
                  f"RAM {a['ram']} | {a['storage_txt']} | {a['cpu']} | {a['region']}{mark} | {a['link']}")
        print(f"\nНовых: {len(new)} из {len(top)} (всего подошло {len(ads)})")
        return len(new)

    chat_id = resolve_chat_id()
    if not new:
        log.info("Новых чистых объявлений нет — ничего не отправляем.")
        return 0

    header = ("🔍 <b>Kufar: {} новых выгодных предложений</b>\n"
              "Критерии: экран 6''+, RAM 8/12/16 ГБ, память 128–1024 ГБ, NFC, "
              "процессор Snapdragon, до {} BYN. С дефектами не шлю.").format(
        len(new), f"{MAX_PRICE_BYN:g}")
    if first_run:
        header = ("⚡ <b>Kufar Phone Hunter запущен</b>\n"
                  "Первый отбор — {} самых дешёвых подходящих объявлений.\n"
                  "Далее буду присылать только новые находки.").format(len(new))
    send_text(chat_id, header)
    time.sleep(1)

    sent = 0
    for i, a in enumerate(new, 1):
        if send_offer(chat_id, a, i):
            sent += 1
        state[str(a["id"])] = int(time.time())
        save_state(state)
        time.sleep(2.5)  # мягкий темп для Telegram
    log.info("Отправлено %s из %s", sent, len(new))
    return sent


def run_flagship_cycle(dry_run: bool = False) -> int:
    """Мониторинг низов рынка по флагманам. Оповещаем только когда низ по модели
    опустился ниже previously-зафиксированного (или модель появилась впервые)."""
    import flagship_lows  # ленивый импорт — избегаем циклической зависимости
    client = flagship_lows.KufarClient()
    state = load_state(FLAGSHIP_STATE_FILE)
    first_run = not state
    log.info("Мониторинг флагманов: %s моделей ...", len(flagship_lows.FLAGSHIP_GROUPS))
    header = "📉 <b>Kufar — низ рынка флагманов</b>\n" if first_run else ""
    lines, events = [], []
    for group in flagship_lows.FLAGSHIP_GROUPS:
        res = flagship_lows.analyze_group(client, group)
        label = res["label"]
        clean = res["clean"]
        best = clean[0] if clean else None
        if dry_run:
            if best:
                lines.append(f"  {label:<20} низ {fmt_byn(best['price']*100)} | "
                             f"типично {fmt_byn(res['median']*100)} | {res['matched']} шт | {best['link']}")
            else:
                lines.append(f"  {label:<20} — нет чистых предложений ({res['matched']} всего)")
        if not best:
            continue
        prev = state.get(label)
        prev_price = prev.get("price") if prev else None
        new_low = (prev is None)
        dropped = (prev_price is not None and best["price"] < prev_price - max(1.0, DROP_MIN_BYN))
        if new_low or dropped:
            spec = " ".join(x for x in (best["ram"], best["mem"], best["cond"]) if x)
            region = best["region"] or ""
            text = (f"📉 <b>{label}</b> — низ рынка "
                    + (f"опустился {fmt_byn(prev_price*100)} → " if prev_price else "зафиксирован: ")
                    + f"<b>{fmt_byn(best['price']*100)}</b>\n"
                    + (f"{spec} · {region}\n" if (spec or region) else "")
                    + f'{best["subject"][:80]}\n🔗 <a href="{best["link"]}">Открыть на Kufar</a>')
            events.append(text)
        # состояние храним монотонно: только вниз, чтобы не алертить на возврат цены
        if prev is None or best["price"] < prev.get("price", 1e18):
            state[label] = {"price": best["price"], "updated": int(time.time())}
    if dry_run:
        print("\n=== Флагманы (dry run) ===")
        print("\n".join(lines))
        print("first_run =", first_run)
        return len(events)
    if not events:
        log.info("Новых минимумов по флагманам нет.")
        return 0
    save_state(state, FLAGSHIP_STATE_FILE, max_entries=1000)
    chat_id = resolve_chat_id()
    if first_run:
        send_text(chat_id, header + "⚡ Первый срез низов рынка по флагманам. "
                  "Далее буду писать, только когда цена по какой-то модели опустится ниже.")
        time.sleep(1)
    for txt in events:
        send_text(chat_id, txt)
        time.sleep(2.0)
    log.info("Флагманы: отправлено %s оповещений", len(events))
    return len(events)


# ───────── Сводки по требованию + интерактивный бот ─────────

def flagship_caption(label: str, a: dict, idx: int) -> str:
    from html import escape as esc
    lines = [
        f"👑 <b>{esc(label)}</b> — {idx}-й по низу",
        f"📱 <b>{esc(a['subject'])}</b>",
        f"💰 <b>{fmt_byn(a['price'] * 100)}</b>",
    ]
    spec = " · ".join(x for x in (a.get("ram"), a.get("mem"), a.get("cond")) if x)
    if spec:
        lines.append("🧠 " + esc(spec))
    geo = " · ".join(x for x in (a.get("region"), a.get("time")) if x)
    if geo:
        lines.append("📍 " + esc(geo))
    lines.append(f'🔗 <a href="{a["link"]}">Открыть на Kufar</a>')
    return "\n".join(lines)


def send_flagship_card(chat_id, label, a, idx):
    cap = flagship_caption(label, a, idx)
    if a.get("photo"):
        r = tg_call("sendPhoto", {"chat_id": chat_id, "photo": a["photo"],
                                  "caption": cap, "parse_mode": "HTML"})
        if r:
            return True
    return bool(tg_call("sendMessage", {"chat_id": chat_id, "text": cap,
                                        "parse_mode": "HTML", "disable_web_page_preview": "true"}))


def ad_family(subject: str) -> str:
    """Сигнатура модели: первые два «словесных» токена названия.
    'OnePlus 16 12/256' и 'Oneplus 16 256-512-1ТБ' -> 'oneplus16'."""
    stop = {"apple", "смартфон", "телефон", "новый", "новая", "новое",
            "оригинал", "куплю", "продам", "x2", "pro", "max", "ultra"}
    toks = re.findall(r"[a-z0-9а-я]+", (subject or "").lower())
    out = []
    for t in toks:
        if t in stop:
            continue
        if t.isdigit() and not out:      # название не должно начинаться с цифры
            continue
        out.append(t)
        if len(out) == 2:
            break
    return "".join(out)


def send_flagship_digest(chat_id=None, dry_run=False, top_per_model: int = 2) -> int:
    """Полная сводка низов по флагманам карточками. Возвращает число отправленных карточек."""
    import flagship_lows  # ленивый импорт
    client = flagship_lows.KufarClient()
    blocks, shown, shown_fam = [], set(), set()
    for group in flagship_lows.FLAGSHIP_GROUPS:
        res = flagship_lows.analyze_group(client, group)
        # одна модель/объявление — одна группа: модельные идут вперёд, chip-группа
        # (SD 8 Elite Extreme) показывает только то, что ещё не показали
        fresh = [a for a in res["clean"]
                 if a.get("id") not in shown
                 and ad_family(a["subject"]) not in shown_fam]
        clean = fresh[:top_per_model]
        shown.update(a.get("id") for a in clean)
        shown_fam.update(f for f in (ad_family(a["subject"]) for a in clean) if f)
        blocks.append((res, clean))
        log.info("Digest: %-22s низ=%s", res["label"],
                 fmt_byn(clean[0]["price"] * 100) if clean else "—")
    if dry_run:
        for res, clean in blocks:
            print(f"\n== {res['label']} (совпадений {res['matched']}, медиана {fmt_byn(res['median'] * 100)})")
            for i, a in enumerate(clean, 1):
                print(f"  {i}. {fmt_byn(a['price'] * 100)} | {a['subject'][:60]} | {a['link']}")
        return sum(len(c) for _, c in blocks)
    if chat_id is None:
        chat_id = resolve_chat_id()
    send_text(chat_id, "👑 <b>Kufar — сводка низов по флагманам</b>\n"
                       "По 2 самых дешёвых чистых объявления на модель. Отсечены реплики, "
                       "зависшие iCloud, обмены и подозрительные цены.")
    time.sleep(1)
    sent = 0
    for res, clean in blocks:
        if not clean:
            if res["clean"]:
                send_text(chat_id, f"👑 <b>{res['label']}</b> — всё уже показано "
                                   f"в группах выше (дубли не повторяю)")
            else:
                send_text(chat_id, f"👑 <b>{res['label']}</b> — чистых предложений нет "
                                   f"(всего совпадений {res['matched']}, всё отсеяно)")
            continue
        for i, a in enumerate(clean, 1):
            if send_flagship_card(chat_id, res["label"], a, i):
                sent += 1
            time.sleep(2.0)
    return sent


def hunt_now(chat_id=None, dry_run=False, limit_queries: int = 0) -> int:
    """Скан выгодных телефонов (первый вариант) по требованию: текущий топ, без учёта seen."""
    ads = fetch_all(limit_queries=limit_queries)
    top = rank_offers(ads)
    if not dry_run:
        top = _filter_defects(KufarClient(), top, load_state())
    if dry_run:
        for i, a in enumerate(top, 1):
            print(f"{i:2d}. {fmt_byn(a['price'] * 100)} | {a['subject'][:60]} | {a['link']}")
        return len(top)
    if chat_id is None:
        chat_id = resolve_chat_id()
    send_text(chat_id, f"🔎 <b>Ручной скан Kufar</b> — топ-{len(top)} выгодных предложений")
    time.sleep(1)
    sent = 0
    state = load_state()
    for i, a in enumerate(top, 1):
        if send_offer(chat_id, a, i):
            sent += 1
        state[str(a["id"])] = int(time.time())
        save_state(state)
        time.sleep(2.5)
    return sent


MENU_TEXT = ("🤖 <b>Kufar Phone Hunter</b>\n\n"
             "Слежу за Kufar круглосуточно:\n"
             "📱 выгодные телефоны — экран 6''+, RAM 8/12/16 ГБ,\n"
             "     память 128–1024 ГБ, NFC, Snapdragon или Apple A\n"
             "👑 низы рынка флагманов — 8 моделей\n\n"
             "Выберите действие 👇 или напишите команду текстом.")

KB_MENU = ('{"inline_keyboard":['
           '[{"text":"🔎 Выгодные телефоны","callback_data":"/hunt"},'
           '{"text":"👑 Низы флагманов","callback_data":"/flagship"}],'
           '[{"text":"🆕 Новинки за сутки","callback_data":"/new"},'
          '{"text":"📋 Сканировать всё","callback_data":"/scan"}],'
           '[{"text":"📊 Статус","callback_data":"/status"},'
           '{"text":"ℹ️ Справка","callback_data":"/help"}]]}')

KB_BACK = '{"inline_keyboard":[[{"text":"🤖 Главное меню","callback_data":"/menu"}]]}'

HELP_TEXT = ("ℹ️ <b>Как пользоваться</b>\n\n"
             "🔎 <b>Выгодные телефоны</b> (/hunt) — топ самых дешёвых по моим критериям.\n"
             "👑 <b>Низы флагманов</b> (/flagship) — по 2 самых дешёвых «чистых» "
             "объявления на каждую модель: OnePlus 16, Honor Magic 9 Pro Max, "
             "OPPO Find X9 Ultra, vivo X300 Ultra, Xiaomi 17 Ultra, "
             "iPhone 16/17/18 Pro Max.\n"
              f"🆕 <b>Новинки</b> (/new) — всё свежее за сутки (до {NEW_MAX_PRICE:g} р.), "
             "мониторинг присылает их сам.\n"
             "📋 <b>Сканировать всё</b> (/scan) — оба скана подряд.\n"
             "📊 <b>Статус</b> (/status) — когда был последний прогон и что я знаю.\n\n"
             "Я также пишу сам: при появлении новых выгодных предложений и когда "
             "низ рынка по флагману опускается.")


def send_menu(chat_id):
    return send_text(chat_id, MENU_TEXT, keyboard=KB_MENU)


def setup_commands():
    """Родной список команд Telegram (подсказка при вводе '/'). Идемпотентно."""
    payload = json.dumps([
        {"command": "start", "description": "Главное меню"},
        {"command": "hunt", "description": "Выгодные телефоны сейчас"},
        {"command": "flagship", "description": "Низы флагманов сейчас"},
        {"command": "new", "description": "Новинки за 24 часа"},
        {"command": "scan", "description": "Оба скана"},
        {"command": "status", "description": "Статус мониторинга"},
        {"command": "help", "description": "Справка"},
    ])
    tg_call("setMyCommands", {"commands": payload})


def send_status(chat_id):
    b = load_state(BOT_STATE_FILE)
    seen = load_state()
    flag = load_state(FLAGSHIP_STATE_FILE)
    last = b.get("last_monitor")
    last_s = (time.strftime("%d.%m %H:%M UTC", time.gmtime(last)) if last
              else "ещё не запускался")
    lows = "\n".join(f"  {k}: {v['price']:,.0f} BYN".replace(",", " ")
                     for k, v in sorted(flag.items(), key=lambda kv: kv[1].get("price", 0)))
    send_text(chat_id,
              f"📊 <b>Статус</b>\n"
              f"⏱ Последний полный прогон: {last_s}\n"
              f"🔁 Мониторинг: каждые {MONITOR_EVERY_MIN} мин\n"
              f"👀 Известно объявлений: {len(seen)}\n"
              f"👑 Зафиксированные низы флагманов:\n{lows or '  —'}",
              keyboard=KB_BACK)


def handle_command(cmd: str, chat_id):
    cmd = cmd.lower()
    if cmd in ("/start", "/menu"):
        send_menu(chat_id)
    elif cmd == "/help":
        send_text(chat_id, HELP_TEXT, keyboard=KB_BACK)
    elif cmd == "/status":
        send_status(chat_id)
    elif cmd == "/hunt":
        send_text(chat_id, "⏳ Сканирую телефоны, это ~2 минуты…", keyboard=KB_BACK)
        log.info("/hunt: отправлено %s карточек", hunt_now(chat_id))
    elif cmd in ("/flagship", "/flagmans", "/flagman"):
        send_text(chat_id, "⏳ Сканирую флагманы, это ~1 минута…", keyboard=KB_BACK)
        log.info("/flagship: отправлено %s карточек", send_flagship_digest(chat_id))
    elif cmd in ("/new", "/новинки"):
        send_text(chat_id, "⏳ Сканирую новинки за сутки…", keyboard=KB_BACK)
        n = monitor_new_arrivals(chat_id, per_tick=10)
        log.info("/new: отправлено %s карточек", n)
        if n == 0:
            send_text(chat_id, "За последние сутки новых подходящих нет — рынок тише.", keyboard=KB_BACK)
    elif cmd == "/scan":
        send_text(chat_id, "⏳ Запускаю оба скана…", keyboard=KB_BACK)
        handle_command("/hunt", chat_id)
        handle_command("/flagship", chat_id)
    else:
        send_text(chat_id, f"Не знаю команду {cmd}. Выберите кнопку 👇", keyboard=KB_MENU)


def process_update(upd: dict, allowed: int) -> bool:
    """Обрабатывает один update: текстовую команду или нажатие кнопки. True — если команда."""
    cq = upd.get("callback_query")
    if cq:
        chat = (cq.get("message") or {}).get("chat") or {}
        data = (cq.get("data") or "").strip()
        if chat.get("id") == allowed and data.startswith("/"):
            tg_call("answerCallbackQuery",
                    {"callback_query_id": cq["id"], "text": "Выполняю…"})
            cmd = data.split()[0].split("@")[0]
            log.info("Кнопка: %s", cmd)
            handle_command(cmd, allowed)
            return True
        return False
    msg = upd.get("message") or {}
    chat = msg.get("chat") or {}
    text = (msg.get("text") or "").strip()
    if chat.get("id") == allowed and text:
        if text.startswith("/"):
            cmd = text.split()[0].split("@")[0]
            log.info("Команда: %s", cmd)
            handle_command(cmd, allowed)
            return True
        send_menu(allowed)  # любой не-командный текст → показываем меню
    return False


def run_bot(no_monitor: bool = False):
    """Интерактивный режим: команды пользователя + периодический мониторинг.
    no_monitor=True — только команды (мониторинг ведёт GitHub Actions; иначе два
    процесса с разными state-файлами будут дублировать оповещения)."""
    chat_id = resolve_chat_id()
    allowed = int(chat_id)
    setup_commands()
    offset = int(load_state(BOT_STATE_FILE).get("offset", 0))
    next_periodic = time.time() + POLL_MINUTES * 60
    log.info("Бот-режим: chat %s, offset %s, мониторинг: %s", allowed, offset,
             "выключен (только команды)" if no_monitor else f"каждые {POLL_MINUTES} мин")
    while True:
        try:
            if not no_monitor and time.time() >= next_periodic:
                run_cycle()
                run_flagship_cycle()
                next_periodic = time.time() + POLL_MINUTES * 60
            # long-poll 25 с на сервере + запас в requests; allowed_updates включает
            # callback_query — иначе клики по кнопкам Telegram молча выбрасывает
            data = tg_call("getUpdates",
                           {"offset": offset + 1, "timeout": 25,
                            "allowed_updates": ALLOWED_UPDATES}, timeout=45)
            if data is None:
                time.sleep(3)   # сеть/Telegram штормит — не крутиться впустую
            for upd in (data or {}).get("result") or []:
                offset = max(offset, int(upd["update_id"]))
                save_state({"offset": offset}, BOT_STATE_FILE, max_entries=10)
                try:
                    process_update(upd, allowed)
                except Exception as e:  # noqa: BLE001
                    log.error("Ошибка обработки апдейта: %s", e, exc_info=True)
        except Exception as e:  # noqa: BLE001
            log.error("Цикл бота: %s", e, exc_info=True)
            time.sleep(10)


def drain_commands(allowed=None, max_batch: int = 20) -> int:
    """Один проход по очереди getUpdates: обрабатывает накопившиеся команды и выходит.
    Подходит для cron (без бесконечного цикла). Возвращает число обработанных команд."""
    if allowed is None:
        allowed = int(resolve_chat_id())
    bstate = load_state(BOT_STATE_FILE)
    offset = int(bstate.get("offset", 0))
    handled = 0
    data = tg_call("getUpdates",
                   {"offset": offset + 1, "timeout": 0, "limit": max_batch,
                    "allowed_updates": ALLOWED_UPDATES})
    for upd in (data or {}).get("result") or []:
        offset = max(offset, int(upd["update_id"]))
        try:
            if process_update(upd, allowed):
                handled += 1
        except Exception as e:  # noqa: BLE001 — один апдейт не должен ронять тик
            log.error("Ошибка обработки апдейта: %s", e)
    bstate["offset"] = offset
    save_state(bstate, BOT_STATE_FILE, max_entries=50)
    return handled


def minsk_now():
    """(YYYY-MM-DD, hour) по Минску (UTC+3, без DST — фиксированный оффсет)."""
    t = time.gmtime(time.time() + 3 * 3600)
    return f"{t.tm_year:04d}-{t.tm_mon:02d}-{t.tm_mday:02d}", t.tm_hour


def build_daily_digest() -> str:
    """Текст ежедневного отчёта: топ выгодных телефонов + текущие низы флагманов."""
    from html import escape as esc
    lines = [f"📊 <b>Ежедневный дайджест Kufar — {minsk_now()[0]}</b>"]
    top = rank_offers(fetch_all())
    lines.append("\n🔎 <b>Выгодные телефоны — топ-10</b>")
    for i, a in enumerate(top, 1):
        lines.append(f"{i}. <a href=\"{a['link']}\">{a['price']:,.0f}".replace(",", " ")
                     + f" BYN</a> — {esc(a['subject'])[:55]}")
    import flagship_lows
    client = flagship_lows.KufarClient()
    lines.append("\n👑 <b>Низы флагманов</b>")
    for group in flagship_lows.FLAGSHIP_GROUPS:
        res = flagship_lows.analyze_group(client, group)
        if res["clean"]:
            best = res["clean"][0]
            lines.append("👑 " + esc(res["label"]) + f" — <a href=\"{best['link']}\">"
                         + f"{best['price']:,.0f}".replace(",", " ") + " BYN</a> "
                         + esc(best["subject"])[:40])
        else:
            lines.append("👑 " + esc(res["label"]) + " — нет чистых предложений")
    return "\n".join(lines)


def maybe_daily_digest(allowed: int) -> bool:
    """Шлёт дайджест раз в сутки, начиная с DAILY_HOUR по Минску. Факт отправки —
    в bot_state.json(last_daily=дата), повтор в тот же день исключён."""
    day, hour = minsk_now()
    if hour < DAILY_HOUR and os.getenv("DAILY_FORCE") != "1":
        return False
    bstate = load_state(BOT_STATE_FILE)
    if bstate.get("last_daily") == day and os.getenv("DAILY_FORCE") != "1":
        return False
    text = build_daily_digest()
    if not send_text(allowed, text):
        log.error("Ежедневный дайджест не отправлен — повторим на следующем тике")
        return False
    bstate = load_state(BOT_STATE_FILE)
    bstate["last_daily"] = day
    save_state(bstate, BOT_STATE_FILE, max_entries=50)
    log.info("Ежедневный дайджест отправлен (%s)", day)
    return True


def fetch_new_arrivals() -> dict:
    """{str(id): объявление} из ленты по дате (sort=lst.d) за последние NEW_WINDOW_H ч.
    Проходит базовые критерии (normalize_ad), Snapdragon/Apple — явно в заголовке
    или описании; цена не выше NEW_MAX_PRICE."""
    client = KufarClient()
    cutoff = datetime.utcnow() - timedelta(hours=NEW_WINDOW_H)
    out = {}
    for cat in CATS_PHONE:
        cursor = None
        for _page in range(NEW_PAGES):
            params = {"cat": cat, "lang": "ru", "size": 100, "sort": "lst.d"}
            if cursor:
                params["cursor"] = cursor
            data = client._get(params)
            time.sleep(REQUEST_DELAY)
            if not data:
                break
            stop = False
            for ad in data.get("ads") or []:
                try:
                    dt = datetime.strptime(ad.get("list_time") or "",
                                           "%Y-%m-%dT%H:%M:%SZ")
                except ValueError:
                    continue
                if dt < cutoff:
                    stop = True
                    break
                norm = normalize_ad(ad)
                if not norm or norm["price"] > NEW_MAX_PRICE:
                    continue
                text = norm["subject"] + " " + (ad.get("body") or ad.get("body_short") or "")
                if not (norm["is_apple"] or re.search(r"snapdragon|снапд?ра?гон", text, re.I)):
                    continue
                out[str(norm["id"])] = norm
            if stop:
                break
            plist = (data.get("pagination") or {}).get("pages") or []
            nxt = next((x for x in plist if x.get("label") == "next"), None)
            cursor = nxt.get("token") if nxt else None
            if not cursor:
                break
    return out


def monitor_new_arrivals(chat_id, per_tick: int = None) -> int:
    """Канал «🆕 Новинки»: шлём свежие подходящие объявления, которые ещё не показывали.
    Первый запуск — только NEW_PER_TICK самых дешёвых, остальное запоминаем (без шторма)."""
    limit = NEW_PER_TICK if per_tick is None else per_tick
    found = fetch_new_arrivals()
    state = load_state(NEW_STATE_FILE)
    # тот же самоочиститель: из канала «Новинки» окна старше недели всё равно
    # не возвращаются — чистим смело, дублей это не рождает
    refresh_and_prune(state, found.keys(), path=NEW_STATE_FILE)
    first_run = not state
    fresh = [a for i, a in found.items() if i not in state]
    fresh.sort(key=lambda a: a["price"])
    log.info("Новинки: в окне %s, не показано %s", len(found), len(fresh))
    if not fresh:
        return 0
    batch = fresh[:limit]
    if first_run:
        for i in found:
            state[i] = int(time.time())
        save_state(state, NEW_STATE_FILE)
        log.info("Первый запуск: %s старых новинок запомнены без отправки",
                 len(found) - len(batch))
    cap = f"{NEW_MAX_PRICE:,.0f}".replace(",", " ")
    send_text(chat_id, f"🆕 <b>Новинки Куфара</b> (за {int(NEW_WINDOW_H)} ч, до {cap} р.) — "
                       f"{len(batch)} из {len(fresh)} новых")
    sent = 0
    for i, a in enumerate(batch, 1):
        if send_offer(chat_id, a, i):
            sent += 1
        if not first_run:
            state[str(a["id"])] = int(time.time())
            save_state(state, NEW_STATE_FILE)
        time.sleep(2.5)
    log.info("Новинки: отправлено %s из %s", sent, len(batch))
    return sent


def serve_once():
    """Один cron-тик: всегда разгребаем команды, а тяжёлый мониторинг — по таймеру
    (не чаще раза в MONITOR_EVERY_MIN, время последнего прогона хранится в bot_state.json)."""
    allowed = int(resolve_chat_id())
    setup_commands()
    drain_commands(allowed)
    bstate = load_state(BOT_STATE_FILE)
    last = float(bstate.get("last_monitor", 0))
    now = time.time()
    if now - last >= MONITOR_EVERY_MIN * 60 - 30:   # -30с запас на дрожание cron
        log.info("Мониторинг (прошло %.0f мин)", (now - last) / 60 if last else -1)
        run_cycle()
        run_flagship_cycle()
        monitor_new_arrivals(allowed)
        bstate = load_state(BOT_STATE_FILE)          # перечитываем: команды могли обновить offset
        bstate["last_monitor"] = now
        save_state(bstate, BOT_STATE_FILE, max_entries=50)
    else:
        log.info("Мониторинг пропущен: прошло %.1f мин из %s", (now - last) / 60, MONITOR_EVERY_MIN)
    maybe_daily_digest(allowed)


def main():
    ap = argparse.ArgumentParser(description="Kufar Phone Hunter")
    ap.add_argument("--daemon", action="store_true", help=f"цикл каждые {POLL_MINUTES} мин")
    ap.add_argument("--dry-run", action="store_true", help="не отправлять в Telegram")
    ap.add_argument("--find-chat", action="store_true", help="показать chat_id по сообщениям бота")
    ap.add_argument("--limit-queries", type=int, default=0, help="для теста: только N первых запросов")
    ap.add_argument("--flagships-only", action="store_true", help="только мониторинг низов флагманов")
    ap.add_argument("--hunter-only", action="store_true", help="только подборка выгодных телефонов")
    ap.add_argument("--flagships-digest", action="store_true", help="разово: сводка низов по флагманам (карточки)")
    ap.add_argument("--hunt-digest", action="store_true", help="разово: топ выгодных телефонов (карточки)")
    ap.add_argument("--daily-digest", action="store_true", help="разово: ежедневный текстовый дайджест")
    ap.add_argument("--new-digest", action="store_true", help="разово: новинки за 24 часа (карточки)")
    ap.add_argument("--bot", action="store_true", help="бот: команды /hunt /flagship + периодический мониторинг")
    ap.add_argument("--no-monitor", action="store_true", help="в паре с --bot: только команды, без своего мониторинга")
    ap.add_argument("--serve", action="store_true",
                    help="один cron-тик: разгрести команды + мониторинг по таймеру (для GitHub Actions)")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname).3s %(message)s")

    startup_purge()          # память: подчищаем недельный мусор до любой работы

    if args.find_chat:
        cid = find_chat_id()
        print(f"chat_id: {cid}" if cid else
              "Сообщений боту нет. Напишите что-нибудь боту @kupars_bot и повторите.")
        return

    if args.flagships_digest:
        log.info("Сводка по флагманам: %s карточек",
                 send_flagship_digest(dry_run=args.dry_run))
        return

    if args.hunt_digest:
        log.info("Охота: %s карточек",
                 hunt_now(dry_run=args.dry_run, limit_queries=args.limit_queries))
        return

    if args.daily_digest:
        sent = maybe_daily_digest(int(resolve_chat_id()))
        log.info("Ежедневный дайджест: %s", "отправлен" if sent else "пропущен (уже был сегодня)")
        return

    if args.new_digest:
        n = monitor_new_arrivals(int(resolve_chat_id()), per_tick=10)
        log.info("Новинки: %s карточек", n)
        return

    if args.bot:
        try:
            run_bot(no_monitor=args.no_monitor)
        except BaseException as be:  # noqa: BLE001 — падение бота всегда должно быть видно в логе
            log.exception("БОТ УПАЛ: %s", be)
            raise

    if args.serve:
        serve_once()
        return

    while True:
        try:
            if not args.flagships_only:
                run_cycle(dry_run=args.dry_run, limit_queries=args.limit_queries)
            if not args.hunter_only:
                run_flagship_cycle(dry_run=args.dry_run)
        except Exception as e:  # noqa: BLE001 — цикл не должен падать
            log.error("Цикл завершился ошибкой: %s", e)
            if not args.daemon:
                raise
        if not args.daemon:
            break
        log.info("Следующий цикл через %s мин", POLL_MINUTES)
        time.sleep(POLL_MINUTES * 60)


if __name__ == "__main__":
    main()
