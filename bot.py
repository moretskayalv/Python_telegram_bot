import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message

# ----------------------------
# Конфиг из переменных окружения
# ----------------------------
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
OPENWEATHER_API_KEY = os.getenv("OPENWEATHER_API_KEY", "").strip()

if not BOT_TOKEN:
    raise RuntimeError("Не задан BOT_TOKEN. Добавьте переменную окружения BOT_TOKEN.")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("water_calorie_bot")

# ----------------------------
# In-memory "база"
# ----------------------------
users: Dict[int, Dict[str, Any]] = {}

DEFAULTS = {
    "water_goal": None,
    "calorie_goal": None,
    "logged_water": 0,        # мл
    "logged_calories": 0.0,   # ккал
    "burned_calories": 0.0,   # ккал
    "extra_water_from_workouts": 0,  # мл (рекомендация)
}

# ----------------------------
# FSM состояния
# ----------------------------
class ProfileStates(StatesGroup):
    sex = State()
    weight = State()
    height = State()
    age = State()
    activity = State()
    city = State()
    calorie_goal_manual = State()

class FoodStates(StatesGroup):
    waiting_grams = State()

# ----------------------------
# Утилиты расчётов
# ----------------------------
def ensure_user(user_id: int) -> Dict[str, Any]:
    if user_id not in users:
        users[user_id] = {**DEFAULTS}
    else:
        for k, v in DEFAULTS.items():
            users[user_id].setdefault(k, v)
    return users[user_id]

def parse_float(s: str) -> Optional[float]:
    s = s.strip().replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None

def parse_int(s: str) -> Optional[int]:
    s = s.strip()
    try:
        return int(s)
    except ValueError:
        return None

def calc_water_goal_ml(weight_kg: float, activity_min: int, temp_c: Optional[float]) -> int:
    """Базовая: weight*30 мл/кг + 500 мл за каждые 30 минут активности + 750 мл если >25°C."""
    base = weight_kg * 30.0
    activity_add = (activity_min // 30) * 500
    heat_add = 750 if (temp_c is not None and temp_c > 25.0) else 0
    return int(round(base + activity_add + heat_add))

def mifflin_st_jeor(weight_kg: float, height_cm: float, age: int, sex: str) -> float:
    """BMR по Mifflin-St Jeor."""
    sex = sex.lower()
    s = 5 if sex in ("м", "муж", "male", "m", "man", "мужской") else -161
    return 10 * weight_kg + 6.25 * height_cm - 5 * age + s

def activity_multiplier(activity_min: int) -> float:
    """Грубая оценка коэффициента активности по минутам в день."""
    if activity_min <= 30:
        return 1.2
    if activity_min <= 60:
        return 1.375
    if activity_min <= 90:
        return 1.55
    return 1.725

def calc_calorie_goal(weight_kg: float, height_cm: float, age: int, sex: str, activity_min: int) -> int:
    bmr = mifflin_st_jeor(weight_kg, height_cm, age, sex)
    tdee = bmr * activity_multiplier(activity_min)
    return int(round(tdee))

MET = {
    "бег": 9.8,
    "ходьба": 3.5,
    "велосипед": 7.5,
    "вело": 7.5,
    "силовая": 6.0,
    "тренажерный": 6.0,
    "плавание": 8.0,
    "йога": 3.0,
    "hiit": 10.0,
    "интервальная": 10.0,
    "танцы": 6.5,
}

def calc_workout_calories(weight_kg: float, workout_type: str, minutes: int) -> float:
    met = MET.get(workout_type.lower(), 5.0)
    return met * weight_kg * (minutes / 60.0)

def extra_water_for_workout_ml(minutes: int) -> int:
    """Рекомендация: +200 мл на каждые 30 минут."""
    return (minutes // 30) * 200

# ----------------------------
# API: Погода
# ----------------------------
async def get_temperature_c(city: str) -> Optional[float]:
    """OpenWeatherMap current weather, metric. Возвращает температуру в °C."""
    if not OPENWEATHER_API_KEY:
        return None
    city = city.strip()
    if not city:
        return None

    url = "https://api.openweathermap.org/data/2.5/weather"
    params = {"q": city, "appid": OPENWEATHER_API_KEY, "units": "metric", "lang": "ru"}
    timeout = aiohttp.ClientTimeout(total=10)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url, params=params) as resp:
            if resp.status != 200:
                txt = await resp.text()
                logger.warning("Weather API error %s: %s", resp.status, txt[:200])
                return None
            data = await resp.json()
            return float(data["main"]["temp"])

# ----------------------------
# API: OpenFoodFacts
# ----------------------------
@dataclass
class FoodInfo:
    name: str
    kcal_per_100g: float

async def search_food_kcal(food_query: str) -> Optional[FoodInfo]:
    """
    Ищет продукт в OpenFoodFacts и возвращает примерную калорийность на 100г.
    Важно: OFF в основном про штрихкоды, но у них есть search endpoint.
    """
    q = food_query.strip()
    if not q:
        return None

    url = "https://world.openfoodfacts.org/cgi/search.pl"
    params = {
        "search_terms": q,
        "search_simple": 1,
        "action": "process",
        "json": 1,
        "page_size": 5,
    }
    timeout = aiohttp.ClientTimeout(total=12)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url, params=params) as resp:
            if resp.status != 200:
                txt = await resp.text()
                logger.warning("OFF API error %s: %s", resp.status, txt[:200])
                return None
            data = await resp.json()

    products = data.get("products", []) or []
    for p in products:
        # Пытаемся взять "energy-kcal_100g", либо "energy_100g" (кДж) и конвертнуть
        nutr = p.get("nutriments") or {}
        kcal = nutr.get("energy-kcal_100g")
        if kcal is None:
            # energy_100g обычно в kJ. 1 kcal = 4.184 kJ => kcal = kJ / 4.184
            kj = nutr.get("energy_100g")
            if kj is not None:
                try:
                    kcal = float(kj) / 4.184
                except Exception:
                    kcal = None

        if kcal is None:
            continue

        try:
            kcal = float(kcal)
        except Exception:
            continue

        name = (
            p.get("product_name_ru")
            or p.get("product_name")
            or p.get("generic_name_ru")
            or p.get("generic_name")
            or q
        ).strip() or q
        return FoodInfo(name=name, kcal_per_100g=kcal)

    return None

# ----------------------------
# Middleware: логирование сообщений
# ----------------------------
from aiogram.dispatcher.middlewares.base import BaseMiddleware

class LoggingMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if isinstance(event, Message):
            logger.info("USER %s | %s", event.from_user.id if event.from_user else "?", event.text)
        return await handler(event, data)

# ----------------------------
# Хендлеры
# ----------------------------
async def cmd_start(message: Message):
    ensure_user(message.from_user.id)
    await message.answer(
        "Привет! Я помогу посчитать дневную норму воды и калорий, а также вести учёт.\n\n"
        "Команды:\n"
        "/set_profile — настроить профиль\n"
        "/log_water <мл> — записать воду\n"
        "/log_food <продукт> — записать еду (через OpenFoodFacts)\n"
        "/log_workout <тип> <мин> — записать тренировку\n"
        "/check_progress — посмотреть прогресс\n"
        "/help — подсказка\n\n"
        "Подсказка: сначала сделай /set_profile 🙂"
    )

async def cmd_help(message: Message):
    await cmd_start(message)

# ---- /set_profile (FSM) ----
async def cmd_set_profile(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(ProfileStates.sex)
    await message.answer("Настройка профиля.\nВведите пол (м/ж):")

async def profile_sex(message: Message, state: FSMContext):
    sex = message.text.strip().lower()
    if sex not in ("м", "муж", "мужской", "m", "male", "man", "ж", "жен", "женский", "f", "female", "woman"):
        await message.answer("Пожалуйста, введите 'м' или 'ж'.")
        return
    await state.update_data(sex=sex)
    await state.set_state(ProfileStates.weight)
    await message.answer("Введите ваш вес (кг):")

async def profile_weight(message: Message, state: FSMContext):
    w = parse_float(message.text)
    if w is None or w <= 0 or w > 400:
        await message.answer("Не похоже на вес 🙂 Введите число в кг, например 80.")
        return
    await state.update_data(weight=w)
    await state.set_state(ProfileStates.height)
    await message.answer("Введите ваш рост (см):")

async def profile_height(message: Message, state: FSMContext):
    h = parse_float(message.text)
    if h is None or h < 50 or h > 260:
        await message.answer("Введите рост в см, например 175.")
        return
    await state.update_data(height=h)
    await state.set_state(ProfileStates.age)
    await message.answer("Введите ваш возраст:")

async def profile_age(message: Message, state: FSMContext):
    age = parse_int(message.text)
    if age is None or age < 5 or age > 120:
        await message.answer("Введите возраст числом, например 26.")
        return
    await state.update_data(age=age)
    await state.set_state(ProfileStates.activity)
    await message.answer("Сколько минут активности у вас в день? (пример: 45)")

async def profile_activity(message: Message, state: FSMContext):
    m = parse_int(message.text)
    if m is None or m < 0 or m > 1440:
        await message.answer("Введите количество минут в день числом, например 45.")
        return
    await state.update_data(activity=m)
    await state.set_state(ProfileStates.city)
    await message.answer("В каком городе вы находитесь? (например: Moscow)")

async def profile_city(message: Message, state: FSMContext):
    city = message.text.strip()
    if len(city) < 2:
        await message.answer("Введите город текстом, например Moscow.")
        return
    await state.update_data(city=city)
    await state.set_state(ProfileStates.calorie_goal_manual)
    await message.answer(
        "Хотите задать цель калорий вручную?\n"
        "Если да — отправьте число (например 2500).\n"
        "Если нет — отправьте 'нет' и я рассчитаю автоматически."
    )

async def profile_calorie_goal_manual(message: Message, state: FSMContext):
    txt = message.text.strip().lower()
    data = await state.get_data()

    user = ensure_user(message.from_user.id)
    sex = data["sex"]
    weight = float(data["weight"])
    height = float(data["height"])
    age = int(data["age"])
    activity = int(data["activity"])
    city = data["city"]

    manual = None
    if txt not in ("нет", "no", "n"):
        val = parse_int(txt)
        if val is None or val < 800 or val > 7000:
            await message.answer("Если задаёте вручную, введите число (пример 2500) или 'нет'.")
            return
        manual = val

    # Получаем температуру (если ключ задан). Если не получилось — считаем без поправки на жару.
    temp = await get_temperature_c(city)
    water_goal = calc_water_goal_ml(weight, activity, temp)
    calorie_goal = manual if manual is not None else calc_calorie_goal(weight, height, age, sex, activity)

    user.update({
        "sex": sex,
        "weight": weight,
        "height": height,
        "age": age,
        "activity": activity,
        "city": city,
        "water_goal": water_goal,
        "calorie_goal": calorie_goal,
    })

    # Сброс дневных логов при перенастройке (можно убрать, если не хотите)
    user["logged_water"] = 0
    user["logged_calories"] = 0.0
    user["burned_calories"] = 0.0
    user["extra_water_from_workouts"] = 0

    await state.clear()

    temp_str = f"{temp:.1f}°C" if temp is not None else "не удалось получить"
    await message.answer(
        "Профиль сохранён ✅\n\n"
        f"Город: {city} (температура: {temp_str})\n"
        f"Норма воды: {water_goal} мл\n"
        f"Цель калорий: {calorie_goal} ккал\n\n"
        "Теперь можно:\n"
        "/log_water 300\n"
        "/log_food банан\n"
        "/log_workout бег 30\n"
        "/check_progress"
    )

def require_profile(user: Dict[str, Any]) -> Tuple[bool, str]:
    needed = ["weight", "height", "age", "activity", "city", "water_goal", "calorie_goal", "sex"]
    missing = [k for k in needed if k not in user or user.get(k) is None]
    if missing:
        return False, "Сначала настрой профиль командой /set_profile."
    return True, ""

# ---- /log_water ----
async def cmd_log_water(message: Message, command: CommandObject):
    user = ensure_user(message.from_user.id)
    ok, msg = require_profile(user)
    if not ok:
        await message.answer(msg)
        return

    if not command.args:
        await message.answer("Использование: /log_water <мл>\nНапример: /log_water 300")
        return

    amount = parse_int(command.args)
    if amount is None or amount <= 0 or amount > 5000:
        await message.answer("Введите количество воды в мл, например: /log_water 300")
        return

    user["logged_water"] += amount
    goal = int(user["water_goal"])
    left = max(0, goal - user["logged_water"])
    await message.answer(
        f"💧 Записано: {amount} мл.\n"
        f"Итого: {user['logged_water']} мл из {goal} мл.\n"
        f"Осталось: {left} мл."
    )

# ---- /log_food ----
async def cmd_log_food(message: Message, command: CommandObject, state: FSMContext):
    user = ensure_user(message.from_user.id)
    ok, msg = require_profile(user)
    if not ok:
        await message.answer(msg)
        return

    if not command.args:
        await message.answer("Использование: /log_food <название продукта>\nНапример: /log_food банан")
        return

    query = command.args.strip()
    await message.answer("Ищу продукт в OpenFoodFacts…")

    info = await search_food_kcal(query)
    if info is None:
        await message.answer(
            "Не нашёл калорийность в OpenFoodFacts 😕\n"
            "Попробуйте уточнить запрос (например 'banana' или 'banan') "
            "или выберите другой продукт."
        )
        return

    await state.set_state(FoodStates.waiting_grams)
    await state.update_data(food_name=info.name, kcal100=info.kcal_per_100g)

    await message.answer(
        f"🍽 {info.name} — {info.kcal_per_100g:.1f} ккал на 100 г.\n"
        "Сколько грамм вы съели? (например 150)"
    )

async def food_grams(message: Message, state: FSMContext):
    grams = parse_float(message.text)
    if grams is None or grams <= 0 or grams > 5000:
        await message.answer("Введите граммы числом, например 150.")
        return

    data = await state.get_data()
    kcal100 = float(data["kcal100"])
    name = data["food_name"]

    cals = kcal100 * (grams / 100.0)
    user = ensure_user(message.from_user.id)
    user["logged_calories"] += cals

    await state.clear()
    await message.answer(f"✅ Записано: {name} — {cals:.1f} ккал.")

# ---- /log_workout ----
async def cmd_log_workout(message: Message, command: CommandObject):
    user = ensure_user(message.from_user.id)
    ok, msg = require_profile(user)
    if not ok:
        await message.answer(msg)
        return

    if not command.args:
        await message.answer("Использование: /log_workout <тип> <мин>\nНапример: /log_workout бег 30")
        return

    parts = command.args.split()
    if len(parts) < 2:
        await message.answer("Нужно указать тип и минуты. Пример: /log_workout бег 30")
        return

    workout_type = " ".join(parts[:-1]).strip()
    minutes = parse_int(parts[-1])
    if minutes is None or minutes <= 0 or minutes > 1000:
        await message.answer("Минуты должны быть числом, например: /log_workout бег 30")
        return

    weight = float(user["weight"])
    burned = calc_workout_calories(weight, workout_type, minutes)
    user["burned_calories"] += burned

    extra_water = extra_water_for_workout_ml(minutes)
    user["extra_water_from_workouts"] += extra_water

    await message.answer(
        f"🏋️ Записано: {workout_type} {minutes} мин.\n"
        f"🔥 Сожжено: {burned:.0f} ккал.\n"
        f"💧 Рекомендация: +{extra_water} мл воды."
    )

# ---- /check_progress ----
async def cmd_check_progress(message: Message):
    user = ensure_user(message.from_user.id)
    ok, msg = require_profile(user)
    if not ok:
        await message.answer(msg)
        return

    water_goal = int(user["water_goal"])
    cal_goal = int(user["calorie_goal"])
    drank = int(user["logged_water"])
    eaten = float(user["logged_calories"])
    burned = float(user["burned_calories"])

    # вода: цель + (опционально) рекомендация от тренировок
    extra_w = int(user.get("extra_water_from_workouts", 0))
    water_target_today = water_goal + extra_w

    water_left = max(0, water_target_today - drank)

    net = eaten - burned  # "баланс" калорий: сколько осталось в теле условно
    remaining = cal_goal - net  # сколько можно "ещё" до цели (если отрицательное — перебор)

    rem_str = f"{remaining:.0f} ккал" if remaining >= 0 else f"перебор {-remaining:.0f} ккал"

    await message.answer(
        "📊 Прогресс:\n\n"
        "Вода:\n"
        f"- Выпито: {drank} мл из {water_target_today} мл.\n"
        f"- Осталось: {water_left} мл.\n"
        f"- Включая тренировочную рекомендацию: {extra_w} мл.\n\n"
        "Калории:\n"
        f"- Потреблено: {eaten:.0f} ккал.\n"
        f"- Сожжено: {burned:.0f} ккал.\n"
        f"- Баланс (потреблено - сожжено): {net:.0f} ккал.\n"
        f"- До цели: {rem_str}."
    )

# ----------------------------
# main
# ----------------------------
async def main():
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.message.middleware(LoggingMiddleware())

    dp.message.register(cmd_start, Command("start"))
    dp.message.register(cmd_help, Command("help"))
    dp.message.register(cmd_set_profile, Command("set_profile"))

    dp.message.register(profile_sex, ProfileStates.sex)
    dp.message.register(profile_weight, ProfileStates.weight)
    dp.message.register(profile_height, ProfileStates.height)
    dp.message.register(profile_age, ProfileStates.age)
    dp.message.register(profile_activity, ProfileStates.activity)
    dp.message.register(profile_city, ProfileStates.city)
    dp.message.register(profile_calorie_goal_manual, ProfileStates.calorie_goal_manual)

    dp.message.register(cmd_log_water, Command("log_water"))
    dp.message.register(cmd_log_food, Command("log_food"))
    dp.message.register(food_grams, FoodStates.waiting_grams)

    dp.message.register(cmd_log_workout, Command("log_workout"))
    dp.message.register(cmd_check_progress, Command("check_progress"))

    logger.info("Bot started")
    await dp.start_polling(bot)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped")
