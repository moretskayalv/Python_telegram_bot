# Telegram-бот: вода + калории + тренировки

## 1) Локальный запуск

### Установка
```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### Переменные окружения
Создайте переменные окружения:

- `BOT_TOKEN` — токен из @BotFather
- `OPENWEATHER_API_KEY` — ключ OpenWeatherMap (не обязателен, но нужен для поправки нормы воды по температуре)

Linux/Mac:
```bash
export BOT_TOKEN="..."
export OPENWEATHER_API_KEY="..."
python bot.py
```

Windows PowerShell:
```powershell
setx BOT_TOKEN "..."
setx OPENWEATHER_API_KEY "..."
python bot.py
```

## 2) Команды бота

- `/set_profile` — настройка профиля (пол, вес, рост, возраст, активность, город, цель калорий)
- `/log_water 300` — добавить воду (мл)
- `/log_food банан` — поиск в OpenFoodFacts, затем бот спросит граммы
- `/log_workout бег 30` — тренировка и сожжённые калории (+рекомендация воды)
- `/check_progress` — прогресс

## 3) Деплой на render.com (через Docker)

1. Запушьте этот проект на GitHub (убедитесь, что токены НЕ в коде).
2. На Render:
   - **New +** → **Web Service**
   - Подключите репозиторий
   - Environment: **Docker**
3. В **Environment Variables** добавьте:
   - `BOT_TOKEN`
   - `OPENWEATHER_API_KEY`
4. Deploy.

> В логах Render вы увидите "Bot started" — это и есть подтверждение успешного билда/запуска.

## 4) Замечания по заданию

- Хранение данных — **в памяти** (dict `users`). При перезапуске сервиса данные сбросятся — это нормально для данного этапа.
- Если захотите улучшить:
  - добавить ежедневный сброс по дате,
  - хранить данные в SQLite/PostgreSQL,
  - строить графики (matplotlib → отправлять как фото),
  - умнее считать тренировки (больше MET, разные интенсивности).
