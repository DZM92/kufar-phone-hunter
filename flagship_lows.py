#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Сводка по «низам рынка» флагманов на Kufar: минимальные адекватные цены по моделям.
Использует тот же публичный API, что и kufar_parser (импортирует клиент и хелперы).

Запуск:  python flagship_lows.py [--json out.json]
"""
import argparse
import json
import os
import re
import statistics
import sys
import time

from kufar_parser import KufarClient, fmt_byn, param, PAGE_SIZE

REQUEST_DELAY = 1.2
PAGES = 4          # по 50 самых дешёвых объявлений на запрос (нулевые цены магазинов проскакиваем)
MIN_PRICE_BYN = 30  # отсекаем откровенный мусор (1 рубль и т.п.)
SUS_FACTOR = 0.45   # объявление подозрительно, если цена ниже SUS_FACTOR * медианы

# label | поисковый запрос | regex проверки названия | regex исключений сверх общего
# Список для мониторинга в боте (узкий, по запросу пользователя):
FLAGSHIP_GROUPS = [
    ("OnePlus 16",           "oneplus 16",        r"one\s*-?\s*plus\s*16\b",              r""),
    ("Honor Magic 9 Pro Max","magic 9 pro max",   r"magic\s*-?\s*9\s*pro\s*-?\s*max",     r""),
    ("OPPO Find X9 Ultra",   "find x9 ultra",     r"x9\s*ultra",                          r""),
    ("vivo X300 Ultra",      "vivo x300 ultra",   r"x300\s*ultra",                        r"\bfe\b|x300\s*,|x300\s+x300"),
    ("Xiaomi 17 Ultra",      "xiaomi 17 ultra",   r"17\s*ultra",                          r"1[45]\s*ultra"),
    # iPhone — строго 16/17/18 Pro Max с привязкой к бренду (посторонние
    # «17 Pro Max» у других марок не должны попадать в группу).
    ("iPhone 16 Pro Max",    "iphone 16 pro max", r"(?:iphone|айфон)[\s\-]*16[\s\-]*(?:pro|про)[\s\-]*(?:max|макс)", r""),
    ("iPhone 17 Pro Max",    "iphone 17 pro max", r"(?:iphone|айфон)[\s\-]*17[\s\-]*(?:pro|про)[\s\-]*(?:max|макс)", r""),
    ("iPhone 18 Pro Max",    "iphone 18 pro max", r"(?:iphone|айфон)[\s\-]*18[\s\-]*(?:pro|про)[\s\-]*(?:max|макс)", r""),
    # Любые модели с топовым чипом: ищем полным текстом (чип обычно в описании),
    # поэтому проверка названия — «принять всё, что вернул запрос».
    # iPhone сюда не пускаем: для Apple допустимы только три Pro Max-группы выше.
    ("SD 8 Elite Extreme Gen 6", "snapdragon 8 elite extreme", r".",                     r"iphone|айфон"),
]

# Расширенный список для ручного анализа (python flagship_lows.py --all):
GROUPS = [
    ("OnePlus 16",            "oneplus 16",       r"one\s*-?\s*plus\s*16\b",              r""),
    ("OnePlus 15 (фон)",      "oneplus 15",       r"one\s*-?\s*plus\s*15\b",              r""),
    ("Honor Magic 9 Pro Max", "magic 9 pro max",  r"magic\s*-?\s*9\s*pro\s*-?\s*max",     r""),
    ("Honor Magic 8 Pro",     "honor magic",      r"magic\s*-?\s*8\s*pro\b",              r"air"),
    ("Honor Magic 8 Pro Air", "honor magic",      r"magic\s*-?\s*8\s*pro\s*air",          r""),
    ("Honor Magic 7 Pro",     "honor magic 7",    r"magic\s*-?\s*7\s*pro\b",              r"ultimate"),
    ("OPPO Find X9 Ultra",    "find x9 ultra",    r"x9\s*ultra",                          r""),
    ("OPPO Find X9",          "oppo x9",          r"x9\s*pro\b|find\s*x9\b",              r"ultra"),
    ("vivo X300 Ultra",       "vivo x300 ultra",  r"x300\s*ultra",                        r"\bfe\b|x300\s*,|x300\s+x300"),
    ("vivo X300 Pro",         "vivo x300",        r"x300\s*pro\b",                        r"ultra|\bfe\b"),
    ("Xiaomi 17 Ultra",       "xiaomi 17 ultra",  r"17\s*ultra",                          r"1[45]\s*ultra"),
    ("Xiaomi 17 Pro",         "xiaomi 17",        r"(?<!note\s)17\s*pro\b",               r"ultra|max|note|redmi"),
    ("iPhone 16 Pro Max",     "iphone 16 pro max", r"(?:iphone|айфон)[\s\-]*16[\s\-]*(?:pro|про)[\s\-]*(?:max|макс)", r""),
    ("iPhone 17 Pro Max",     "iphone 17 pro max", r"(?:iphone|айфон)[\s\-]*17[\s\-]*(?:pro|про)[\s\-]*(?:max|макс)", r""),
    ("iPhone 18 Pro Max",     "iphone 18 pro max", r"(?:iphone|айфон)[\s\-]*18[\s\-]*(?:pro|про)[\s\-]*(?:max|макс)", r""),
]

EXCLUDE = re.compile(
    r"скупка|выкуп|ремонт|запчасти|разблок|прокат|аренда|icloud"
    r"|стекл|чехол|бампер|рамк[аи]\b|аккумулятор|батаре[яи]|тачскрин|дисплей|экран[ау ]"
    r"|плёнк|пленк|зарядн|кабел|адаптер|холдер|держател|крышк|задн[аия]\s*крышк", re.I)
# реплики, «мини», муляжи и андроид-поделки — не настоящие флагманы
FAKE = re.compile(r"реплик|replic|коп[иі][ия]|муляж|\bmini\b|мини\b|андроид|android\s*iphone|multiple camera|не\s*оригинал|non[\s-]*original", re.I)
TRADEIN = re.compile(r"обмен|трейд", re.I)

# ── Скан описаний: объявления с дефектами в рассылку не попадают (просьба
# пользователя от 05.12). Ищем по заголовку + полному тексту описания. ──
DEFECT_CHECK_TOP = int(os.getenv("DEFECT_CHECK_TOP", "6"))  # сколько самых дешёвых проверять на группу
# Царапины сюда НЕ включены сознательно: они есть у 90% б/у, фильтр съел бы и
# нормальные предложения. Добавим по одной фразе, если захотите.
DEFECT_RX = re.compile(
    r"биты[ймаяееоыху]|разбит\w*|трещин\w*|тресн[уио]\w*|скол(?:а|и|ов|у|ом|ик[аи]?|ики)?(?![ь])"
    r"|залит\w*|утоплен\w*|пот[ёe]к\w*|деград\w*|выгор[её]л\w*|выгара?ет"
    r"|пятн\w*\s+(?:на\s+)?экран|(?:чёрн|черн|тёмн|темн)\w*\s+пятн"
    r"|не\s+работает|не\s+включ|не\s+реагирует|не\s+отвеча|нерабоч\w*|не\s+держит|плохо\s+держит"
    r"|не\s+заряжа|не\s+ловит|не\s+видит\s+(?:sim|сеть|карту)|нет\s+(?:звука|связи|сет)"
    r"|хрипит|отходит|откле[ии]\w*|перестал|нужен\s+ремонт|требуется\s+ремонт"
    r"|дефект\w*|недостатк\w*|нюанс\w*|неисправ\w*|после\s+воды|вход\w*\s+в\s+воду", re.I)
# Отрицание засчитывается ТОЛЬКО когда «нет/без/не» стоит вплотную к конкретному
# дефектному слову, с любой стороны: «без дефектов», «дефектов нет», «не битый»,
# «без сколов». Простое «не» в фразе реальный дефект («не включается») НЕ глушит.
NEG_RX = re.compile(
    r"(?:без|не|нет|никак\w*|никаких|отсутству\w*|не\s+было|не\s+обнаружено)\s+"
    r"(?:каких[-\s]?либо\s+|абсолютно\s+|особых\s+|явных\s+|критич\w+\s+|существенн\w+\s+)?"
    r"[а-яё']{0,6}?(?:дефект|недостатк|скол|трещин|нюанс|бит|залит|утоплен|откле|выгор|неисправн)"
    r"|(?:дефект|недостатк|скол|трещин|нюанс|бит|залит|утоплен|откле|выгор|неисправн)"
    r"\w*\s+(?:абсолютно\s+)?(?:не|нет)\b",
    re.I)
BATT_RX = re.compile(r"(?:акб|батар[ея]|батарейк[аи]|аккумулятор[ау]?)\D{0,12}?(\d{2,3})\s*(?:%|процент)", re.I)
_BODY_CACHE = {}


def get_ad_body(client, ad_id):
    """Полный текст описания объявления (Kufar не отдаёт его в поиске — берём из
    JSON внутри страницы). Пустая строка при любой ошибке: недоступное описание
    не должно блокировать рассылку."""
    if ad_id in _BODY_CACHE:
        return _BODY_CACHE[ad_id]
    body = ""
    try:
        r = client.session.get(f"https://www.kufar.by/item/{ad_id}", timeout=30)
        if r.status_code == 200:
            m = re.search(r'"body"\s*:\s*"((?:[^"\\]|\\.)*)"', r.text)
            if m:
                try:
                    body = json.loads('"' + m.group(1) + '"')
                except ValueError:
                    body = m.group(1)
        time.sleep(REQUEST_DELAY)
    except Exception as e:            # сеть/парсинг — считаем «дефектов не видно»
        log = getattr(client, "log", None)
        if log:
            log.warning("описание %s: %s", ad_id, e)
    _BODY_CACHE[ad_id] = body
    return body


def defect_reason(client, ad):
    """Причина-маркер дефекта по заголовку+описанию либо '' (чисто).
    Текст режем на короткие фразы: отрицание («дефектов нет», «не битый»)
    обнуляет срабатывание только внутри своей фразы."""
    text = (ad["subject"] + ". " + get_ad_body(client, ad["id"])).lower()
    for clause in re.split(r"[.,;!\n?:]", text):
        m = DEFECT_RX.search(clause)
        if m and not NEG_RX.search(clause):
            return m.group(0)[:24]
    mb = BATT_RX.search(text)
    if mb and 20 <= int(mb.group(1)) <= 89:
        return "акб " + mb.group(1) + "%"
    return ""


CATS = ("17010", "17020")   # обе подкатегории смартфонов Kufar


def collect(client, query):
    ads = {}
    for cat in CATS:                      # обе подкатегории смартфонов
        cursor = None
        for _ in range(PAGES):
            p = {"cat": cat, "lang": "ru", "size": PAGE_SIZE, "sort": "prc.a", "query": query}
            if cursor:
                p["cursor"] = cursor
            data = client._get(p)
            time.sleep(REQUEST_DELAY)
            if not data:
                break
            for ad in data.get("ads") or []:
                aid = ad.get("ad_id")
                try:
                    price = float(ad.get("price_byn")) / 100.0
                except (TypeError, ValueError):
                    continue
                if not aid or price < MIN_PRICE_BYN or aid in ads:
                    continue
                subject = (ad.get("subject") or "").strip()
                if EXCLUDE.search(subject):
                    continue
                images = ad.get("images") or []
                ads[aid] = {
                    "id": aid,
                    "price": price, "subject": subject,
                    "link": ad.get("ad_link") or f"https://www.kufar.by/item/{aid}",
                    "ram": param(ad, "phablet_phones_ram"), "mem": param(ad, "phablet_phones_memory"),
                    "cond": param(ad, "condition"), "region": param(ad, "region"),
                    "time": (ad.get("list_time") or "")[:10],
                    "photo": ("https://rms.kufar.by/v1/list_thumbs_2x/" + images[0]["path"])
                             if images and images[0].get("path") else None,
                }
            pages = (data.get("pagination") or {}).get("pages") or []
            nxt = next((x for x in pages if x.get("label") == "next"), None)
            cursor = nxt.get("token") if nxt else None
            if not cursor:
                break
    return list(ads.values())


def analyze_group(client, group):
    """Собирает и очищает статистику по одной модели.
    group: (label, query, rx, rx_exclude) -> dict с полями label/matched/median/clean/ads."""
    label, query, rx, rx_exclude = group
    rx_i = re.compile(rx, re.I)
    rx_ex = re.compile(rx_exclude, re.I) if rx_exclude else None
    all_ads = collect(client, query)
    matched = [a for a in all_ads if rx_i.search(a["subject"])
               and not (rx_ex and rx_ex.search(a["subject"]))
               and not FAKE.search(a["subject"])]
    matched.sort(key=lambda a: a["price"])
    prices = [a["price"] for a in matched]
    med = statistics.median(prices) if prices else 0
    for a in matched:
        a["suspicious"] = med > 0 and a["price"] < SUS_FACTOR * med
        a["tradein"] = bool(TRADEIN.search(a["subject"]))
    clean = [a for a in matched if not a["suspicious"] and not a["tradein"]]
    # Скан описаний самых дешёвых кандидатов: с дефектами — в рассылку не идёт.
    head, tail = clean[:DEFECT_CHECK_TOP], clean[DEFECT_CHECK_TOP:]
    dropped = []
    for a in head:
        a["defect"] = defect_reason(client, a)
        if a["defect"]:
            dropped.append("%s р. %s → %s" % (a["price"], a["subject"][:38], a["defect"]))
    clean = [a for a in head if not a["defect"]] + tail
    return {"label": label, "query": query, "matched": len(matched),
            "median": med, "clean": clean, "ads": matched, "dropped": dropped}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default="flagship_lows.json")
    ap.add_argument("--all", action="store_true", help="расширенный список моделей")
    args = ap.parse_args()

    client = KufarClient()
    out = {}
    for group in (GROUPS if args.all else FLAGSHIP_GROUPS):
        res = analyze_group(client, group)
        label, ads_all = res["label"], res["ads"]
        out[label] = {"query": res["query"], "matched": res["matched"],
                      "median": res["median"], "ads": res["ads"]}
        print(f"\n=== {label} (запрос '{res['query']}', совпадений {res['matched']})")
        if not ads_all:
            print("  нет объявлений")
            continue
        med = res["median"]
        print(f"  минимум: {fmt_byn(min(a['price'] for a in ads_all)*100)} | медиана: {fmt_byn(med*100)}"
              + (f" | чистый минимум: {fmt_byn(min(a['price'] for a in res['clean'])*100)}" if res["clean"] else ""))
        for a in ads_all[:5]:
            flags = " (!подозрительно)" if a["suspicious"] else ""
            flags += " [обмен?]" if a["tradein"] else ""
            spec = " ".join(x for x in (a["ram"], a["mem"], a["cond"]) if x)
            print(f"  {fmt_byn(a['price']*100):>14} {flags} | {spec[:40]} | {a['region'][:18]} | {a['subject'][:60]} | {a['link']}")

    with open(args.json, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"\nJSON: {args.json}")


if __name__ == "__main__":
    main()
