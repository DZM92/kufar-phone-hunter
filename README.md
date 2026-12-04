# Kufar Phone Hunter

Телеграм-бот (@kupars_bot) для Kufar: ищет самые дешёвые смартфоны по критериям
(экран 6''+, RAM 8/12/16 ГБ, память 128–1024 ГБ, NFC, Snapdragon/Apple A) и следит
за «низами рынка» по флагманам. Работает и как периодический монитор, и по командам.

## Файлы
- `kufar_parser.py` — основной скрипт (поиск, Telegram, бот, cron-режим).
- `flagship_lows.py` — анализ низов по флагманам (список моделей в `FLAGSHIP_GROUPS`).
- `requirements.txt` — зависимости (`requests`).
- `.github/workflows/kufar-hunter.yml` — запуск на GitHub Actions (cron).
- `seen_ads.json`, `flagship_state.json`, `bot_state.json` — состояние (коммитятся автоматически).

## Локальный запуск
```bash
pip install -r requirements.txt
export BOT_TOKEN="<токен>"        # Windows PowerShell: $env:BOT_TOKEN="<токен>"
export CHAT_ID="<ваш chat_id>"    # можно не задавать — определится по сообщению боту

python kufar_parser.py --flagships-digest   # разом прислать сводку низов флагманов
python kufar_parser.py --hunt-digest        # разом прислать топ выгодных телефонов
python kufar_parser.py --bot                # интерактивный бот + свой мониторинг (нужен постоянный процесс)
python kufar_parser.py --bot --no-monitor   # только команды, мониторинг оставил в GitHub Actions
python kufar_parser.py --serve              # один cron-тик (для сервера)
# Ежедневно в 9:00 по Минску облако шлёт текстовый дайджест (топ-10 + низы
# флагманов), час настраивается env DAILY_HOUR; разово: --daily-digest
# Канал «🆕 Новинки» (/new, кнопка в меню): свежие подходящие объявления за 26 ч
# ценой до 3000 BYN; мониторинг присылает их сам (до 5 карточек за тик).
# Настройки: NEW_MAX_PRICE, NEW_WINDOW_H, NEW_PER_TICK; разово: --new-digest
```

Команды в боте: `/hunt`, `/flagship`, `/scan`, `/help`.

## Деплой на GitHub Actions (бесплатно)
1. Создайте **публичный** репозиторий (у публичных репо Actions-минуты безлимитны;
   у приватных — 2000 мин/мес, при cron каждые 15 мин этого не хватит).
2. Залейте файлы проекта.
3. Settings → Secrets and variables → Actions → **New repository secret**:
   - `BOT_TOKEN` — токен бота,
   - `CHAT_ID` — ваш chat_id (узнать: `python kufar_parser.py --find-chat`).
4. Готово. Workflow запускается каждые 15 минут:
   - на каждом тике разгребает команды бота (`/hunt`, `/flagship`…);
   - тяжёлый мониторинг — раз в 15 мин (таймер `MONITOR_EVERY_MIN` в `bot_state.json`).

### Нюансы бесплатного хостинга
- **Гибридный автозапуск (рекомендуется).** На Windows: `start-bot.ps1` + ярлык
  `KuparsBot.cmd` в папке «Автозагрузка» (`shell:startup`). Пока ПК включён — бот
  отвечает на кнопки/команды мгновенно (`--bot --no-monitor`, мониторинг ведёт облако).
  Выключили ПК — всё продолжает работать на Actions, команды с задержкой до ~15 мин.
  Требуется `setx BOT_TOKEN ...` / `setx CHAT_ID ...` (или переменные в системе).
- **Задержка команд без локального процесса.** На cron команда отрабатывает на
  ближайшем тике (до ~15 мин), а не мгновенно.
- **Опоздания cron.** GitHub под нагрузкой может запускать расписание с задержкой
  5–15 мин — это норма, таймер мониторинга устойчив к дрожанию.
- **Токен — только в secrets.** В коде он не хранится (`BOT_TOKEN` пустой по умолчанию).
- **Состояние.** `--serve` хранит offset команд и время последнего мониторинга в
  `bot_state.json`, который workflow коммитит обратно; без этого были бы дубли.
