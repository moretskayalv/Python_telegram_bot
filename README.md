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
