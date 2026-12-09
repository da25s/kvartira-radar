# SS.LV → Telegram бот для квартир

Присылает в Телеграм новые объявления «Сдают» с ss.lv по твоему фильтру.

## 1. Создай бота (2 минуты)
1. В Телеграме открой **@BotFather** → `/newbot` → придумай имя → получишь **токен** (вида `123456:ABC...`).
2. Открой своего нового бота и нажми **Start** (напиши ему что-нибудь).
3. Узнай свой chat_id: открой в браузере
   `https://api.telegram.org/bot<ТОКЕН>/getUpdates`
   и найди `"chat":{"id": 123456789` — это число и есть chat_id.

## 2. Настрой фильтр — `config.json`
- `districts` — районы, как в адресе ss.lv. Открой нужный район на ss.lv и посмотри ссылку:
  `ss.lv/ru/real-estate/flats/riga/`**imanta**`/` → пиши `"imanta"`. Несколько: `["imanta", "zolitude"]`. Вся Рига: `["all"]`.
- `price_min` / `price_max` — цена в месяц, €.
- `rooms_min` / `rooms_max` — комнаты.
- `m2_min` / `m2_max` — площадь (`null` = не важно).
- `exclude_words` — слова, при которых объявление пропускать, например `["посредник", "starpniecība"]`.

## 3а. Вариант «бесплатно 24/7» — GitHub Actions (компьютер можно выключить)
1. Зарегистрируйся на github.com → **New repository** → **Public** (для публичных минуты бесплатные без лимита).
2. Загрузи файлы: `bot.py`, `config.json`, и `.github/workflows/check.yml`
   (на телефоне: Add file → Create new file → в имени набери `.github/workflows/check.yml` и вставь содержимое).
3. **ВАЖНО:** токен в `config.json` НЕ пиши (репозиторий публичный). Вместо этого:
   Settings → Secrets and variables → Actions → New repository secret:
   `TG_TOKEN` = токен, `TG_CHAT_ID` = chat_id.
4. Вкладка **Actions** → включи workflows → «ss.lv check» → **Run workflow**.
   Придёт сообщение «✅ Бот запущен». Дальше проверка идёт сама каждые ~10 минут.

## 3б. Вариант «на своём компьютере»
1. Установи Python с python.org (галочка «Add to PATH»).
2. Впиши `token` и `chat_id` в `config.json`.
3. В папке с ботом: `python bot.py` — работает, пока окно открыто (проверка каждые 5 минут).

## Полезные команды
- `python bot.py --test` — прислать 3 последних подходящих объявления (проверить фильтр).
- `python bot.py --chat-id` — показать chat_id.
- При первом запуске старые объявления не присылаются (чтобы не заспамить), только новые.
  Удали `seen.json`, чтобы начать «с нуля».
