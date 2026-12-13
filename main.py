import asyncio
import logging
import sys
import os
import time
import re
from threading import Thread
from flask import Flask
from supabase import create_client, Client
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, StateFilter
from aiogram.types import Message, CallbackQuery, FSInputFile, ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from PIL import Image, ImageDraw, ImageFont
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# Попытка загрузить .env (если библиотека установлена)
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# --- НАСТРОЙКИ (на Render задаются через Environment Variables) ---
TRAINER_BOT_TOKEN = os.environ.get("TRAINER_BOT_TOKEN")
CLIENT_BOT_TOKEN = os.environ.get("CLIENT_BOT_TOKEN")
ADMIN_ID = int(os.environ.get("ADMIN_ID"))

# --- SUPABASE ---
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")

if not SUPABASE_URL or not SUPABASE_KEY:
    logging.error("КРИТИЧЕСКАЯ ОШИБКА: Переменные SUPABASE_URL или SUPABASE_KEY не заданы!")
    sys.exit(1)

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

# --- FLASK HEALTH CHECK ---
app = Flask(__name__)

@app.route('/')
def health():
    return "Bot is running", 200

def run_flask():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)

# ============================================================
# ТРЕНЕРСКИЙ БОТ
# ============================================================
class AdminState(StatesGroup):
    waiting_for_day_name = State()
    waiting_for_content = State()
    waiting_for_edit_content = State()

trainer_dp = Dispatcher()
trainer_bot = Bot(token=TRAINER_BOT_TOKEN)

def get_main_reply_keyboard():
    keyboard_buttons = [
        [KeyboardButton(text="➕ Добавить тренировку")],
        [KeyboardButton(text="📤 Посмотреть программу")],
        [KeyboardButton(text="📊 Все результаты"), KeyboardButton(text="📊 Только клиенты")],
        [KeyboardButton(text="✏️ Редактировать")],
        [KeyboardButton(text="🧹 Очистить мои тесты"), KeyboardButton(text="🗑 Очистить всё")]
    ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard_buttons,
        resize_keyboard=True,
        input_field_placeholder="Выберите действие в меню..."
    )

# --- Supabase-функции для тренерского бота ---
def get_all_clients():
    res = supabase.table("clients").select("user_id, name").order("name").execute()
    return [(r["user_id"], r["name"]) for r in res.data]

def add_program_block(client_id, day_name, title, content):
    supabase.table("programs").insert({"client_id": client_id, "day_name": day_name, "title": title, "content": content}).execute()

def clear_programs():
    supabase.table("programs").delete().neq("id", 0).execute()

# ИСПРАВЛЕННЫЕ ФУНКЦИИ (без ошибки PGRST200)
def get_all_programs():
    res_prog = supabase.table("programs").select("client_id, day_name, title").execute()
    res_clients = supabase.table("clients").select("user_id, name").execute()
    clients_dict = {c["user_id"]: c["name"] for c in res_clients.data}
    return [(r["client_id"], clients_dict.get(r["client_id"]), r["day_name"], r["title"]) for r in res_prog.data]

def get_all_results(admin_id, show_all=False):
    res_results = supabase.table("results").select("user_id, workout_name, block_index, result_text, created_at").order("created_at", desc=True).execute()
    res_clients = supabase.table("clients").select("user_id, name").execute()
    clients_dict = {c["user_id"]: c["name"] for c in res_clients.data}
    return [(r["user_id"], clients_dict.get(r["user_id"]), r["workout_name"], r["block_index"], r["result_text"], r["created_at"]) for r in res_results.data]

def clear_my_results(admin_id):
    supabase.table("results").delete().eq("user_id", admin_id).execute()

def get_day_full_text(client_id, day_name):
    res = supabase.table("programs").select("title, content").eq("client_id", client_id).eq("day_name", day_name).order("id").execute()
    return "\n\n".join([f"{r['title']}\n{r['content']}" for r in res.data]).strip()

# --- Тренерские хендлеры ---
@trainer_dp.message(CommandStart())
async def trainer_cmd_start(message: Message):
    if message.from_user.id != ADMIN_ID:
        await message.answer("У вас нет доступа к этому боту.")
        return
    await message.answer("👨‍🏫 Привет, Тренер! Выберите действие на клавиатуре внизу 👇", reply_markup=get_main_reply_keyboard())

@trainer_dp.message(F.text == "➕ Добавить тренировку")
async def btn_add_manual(message: Message, state: FSMContext):
    clients = get_all_clients()
    if not clients:
        await message.answer("❌ Нет зарегистрированных клиентов. Попросите их зайти в клиентский бот и нажать /start.")
        return
    builder = InlineKeyboardBuilder()
    for user_id, name in clients:
        builder.button(text=name, callback_data=f"add_for_{user_id}")
    builder.adjust(1)
    await message.answer("Выберите клиента, для которого добавляем тренировку:", reply_markup=builder.as_markup())

@trainer_dp.callback_query(F.data.startswith("add_for_"))
async def process_add_client(callback: CallbackQuery, state: FSMContext):
    client_id = int(callback.data.replace("add_for_", ""))
    await state.update_data(client_id=client_id)
    await callback.message.answer("Введите название дня (например: '1 у себя'):")
    await state.set_state(AdminState.waiting_for_day_name)
    await callback.answer()

@trainer_dp.message(AdminState.waiting_for_day_name)
async def process_day_name(message: Message, state: FSMContext):
    await state.update_data(day_name=message.text)
    await message.answer("Отправьте текст тренировки (одним сообщением):")
    await state.set_state(AdminState.waiting_for_content)

# ИЗМЕНЕННАЯ ФУНКЦИЯ (добавлена отправка превью-картинок)
@trainer_dp.message(AdminState.waiting_for_content)
async def process_content(message: Message, state: FSMContext):
    data = await state.get_data()
    client_id = data['client_id']
    day_name = data['day_name']
    content = message.text
    lines = [line.strip() for line in content.split('\n') if line.strip()]
    current_block_title = None
    current_block_content = []
    blocks_saved = 0
    saved_blocks = []

    if not any(re.match(r'^\d+\.', line) for line in lines):
        add_program_block(client_id, day_name, "Тренировка", content)
        blocks_saved = 1
        saved_blocks.append(f"Тренировка\n{content}")
    else:
        for line in lines:
            if re.match(r'^\d+\.', line):
                if current_block_title and current_block_content:
                    content_str = "\n".join(current_block_content).strip()
                    add_program_block(client_id, day_name, current_block_title, content_str)
                    saved_blocks.append(f"{current_block_title}\n{content_str}")
                    blocks_saved += 1
                current_block_title = line
                current_block_content = []
            else:
                if current_block_title:
                    current_block_content.append(line)
        if current_block_title and current_block_content:
            content_str = "\n".join(current_block_content).strip()
            add_program_block(client_id, day_name, current_block_title, content_str)
            saved_blocks.append(f"{current_block_title}\n{content_str}")
            blocks_saved += 1
            
    await state.clear()
    await message.answer(f"✅ Тренировка добавлена! Сохранено блоков: {blocks_saved}", reply_markup=get_main_reply_keyboard())
    
    if saved_blocks:
        await message.answer("👀 <i>Вот так это увидят ваши клиенты:</i>", parse_mode="HTML")
        for idx, block in enumerate(saved_blocks):
            img_path = create_workout_image(block, f"preview_{idx}.png")
            photo = FSInputFile(img_path)
            await message.answer_photo(photo=photo)
            if os.path.exists(img_path):
                os.remove(img_path)

@trainer_dp.message(F.text == "📤 Посмотреть программу")
async def btn_send_week(message: Message):
    programs = get_all_programs()
    if not programs:
        await message.answer("Программа пуста.")
        return
    text = "📋 <b>Текущие программы:</b>\n\n"
    current_client = None
    for client_id, name, day, title in programs:
        client_display = name if name else f"ID: {client_id}"
        if client_display != current_client:
            text += f"👤 <b>Клиент: {client_display}</b>\n"
            current_client = client_display
        text += f"📅 {day} (Блоков: {title})\n"
    await message.answer(text, parse_mode="HTML", reply_markup=get_main_reply_keyboard())

@trainer_dp.message(F.text == "📊 Все результаты")
async def btn_results_all(message: Message):
    results = get_all_results(ADMIN_ID, show_all=True)
    if not results:
        await message.answer("В базе вообще нет результатов.")
        return
    text = "📊 <b>ВСЕ результаты:</b>\n\n"
    for r in results[:20]:
        user_id, name, workout, block, res_text, date = r
        date_str = str(date)[:16]
        client_display = name if name else f"ID: {user_id}"
        text += f"👤 {client_display} | {date_str}\n"
        text += f"🏋️ {workout} (Блок {block}): {res_text}\n"
        text += "━━━━━━━━━━━━━━━━━━\n"
    await message.answer(text, parse_mode="HTML")

@trainer_dp.message(F.text == "📊 Только клиенты")
async def btn_results_clients(message: Message):
    results = get_all_results(ADMIN_ID, show_all=False)
    if not results:
        await message.answer("Пока нет результатов от реальных клиентов.")
        return
    text = "📊 <b>Результаты клиентов:</b>\n\n"
    for r in results[:20]:
        user_id, name, workout, block, res_text, date = r
        date_str = str(date)[:16]
        client_display = name if name else f"ID: {user_id}"
        text += f"👤 {client_display} | {date_str}\n"
        text += f"🏋️ {workout} (Блок {block}): {res_text}\n"
        text += "━━━━━━━━━━━━━━━━━━\n"
    await message.answer(text, parse_mode="HTML")

@trainer_dp.message(F.text == "✏️ Редактировать")
async def btn_edit(message: Message):
    programs = get_all_programs()
    if not programs:
        await message.answer("Программа пуста. Нечего редактировать.")
        return
    clients = {}
    for client_id, name, day, title in programs:
        display = name if name else f"ID: {client_id}"
        clients[client_id] = display
    builder = InlineKeyboardBuilder()
    for cid, display in clients.items():
        builder.button(text=display, callback_data=f"edit_client_{cid}")
    builder.adjust(1)
    await message.answer("Выберите клиента для редактирования:", reply_markup=builder.as_markup())

@trainer_dp.callback_query(F.data.startswith("edit_client_"))
async def process_edit_client(callback: CallbackQuery):
    client_id = int(callback.data.replace("edit_client_", ""))
    res = supabase.table("programs").select("day_name").eq("client_id", client_id).execute()
    days = list(set([r["day_name"] for r in res.data]))
    builder = InlineKeyboardBuilder()
    for day in days:
        builder.button(text=day, callback_data=f"edit_day_{client_id}_{day}")
    builder.adjust(1)
    await callback.message.answer(f"Выберите день:", reply_markup=builder.as_markup())
    await callback.answer()

@trainer_dp.callback_query(F.data.startswith("edit_day_"))
async def process_edit_day(callback: CallbackQuery):
    parts = callback.data.split("_")
    client_id = int(parts[2])
    day_name = "_".join(parts[3:])
    current_text = get_day_full_text(client_id, day_name)
    builder = InlineKeyboardBuilder()
    builder.button(text="✏️ Изменить текст", callback_data=f"change_{client_id}_{day_name}")
    builder.adjust(1)
    await callback.message.answer(
        f"<b>День '{day_name}':</b>\n\n{current_text}",
        parse_mode="HTML",
        reply_markup=builder.as_markup()
    )
    await callback.answer()

@trainer_dp.callback_query(F.data.startswith("change_"))
async def process_change_text(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split("_")
    client_id = int(parts[1])
    day_name = "_".join(parts[2:])
    await state.update_data(edit_client_id=client_id, edit_day=day_name)
    await callback.message.answer(f"Введите новый текст для дня '{day_name}':")
    await state.set_state(AdminState.waiting_for_edit_content)
    await callback.answer()

@trainer_dp.message(AdminState.waiting_for_edit_content)
async def save_edited_content(message: Message, state: FSMContext):
    data = await state.get_data()
    client_id = data['edit_client_id']
    day_name = data['edit_day']
    new_content = message.text
    supabase.table("programs").delete().eq("client_id", client_id).eq("day_name", day_name).execute()
    lines = [line.strip() for line in new_content.split('\n') if line.strip()]
    current_block_title = None
    current_block_content = []
    blocks_saved = 0
    if not any(re.match(r'^\d+\.', line) for line in lines):
        add_program_block(client_id, day_name, "Тренировка", new_content)
        blocks_saved = 1
    else:
        for line in lines:
            if re.match(r'^\d+\.', line):
                if current_block_title and current_block_content:
                    content_str = "\n".join(current_block_content).strip()
                    add_program_block(client_id, day_name, current_block_title, content_str)
                    blocks_saved += 1
                current_block_title = line
                current_block_content = []
            else:
                if current_block_title:
                    current_block_content.append(line)
        if current_block_title and current_block_content:
            content_str = "\n".join(current_block_content).strip()
            add_program_block(client_id, day_name, current_block_title, content_str)
            blocks_saved += 1
    await state.clear()
    await message.answer(f"✅ День '{day_name}' обновлен! Сохранено блоков: {blocks_saved}", reply_markup=get_main_reply_keyboard())

@trainer_dp.message(F.text == "🧹 Очистить мои тесты")
async def btn_clear_my_tests(message: Message):
    clear_my_results(ADMIN_ID)
    await message.answer("🧹 Все ваши тестовые результаты удалены!", reply_markup=get_main_reply_keyboard())

@trainer_dp.message(F.text == "🗑 Очистить всё")
async def btn_clear_all(message: Message):
    clear_programs()
    await message.answer("🗑 Все тренировки удалены из базы.", reply_markup=get_main_reply_keyboard())

# ============================================================
# КЛИЕНТСКИЙ БОТ
# ============================================================
class ResultState(StatesGroup):
    waiting_for_result = State()

class RegistrationState(StatesGroup):
    waiting_for_name = State()

client_dp = Dispatcher()
client_bot = Bot(token=CLIENT_BOT_TOKEN)

def register_client(user_id, name):
    supabase.table("clients").upsert({"user_id": user_id, "name": name}).execute()

def get_client_name(user_id):
    res = supabase.table("clients").select("name").eq("user_id", user_id).execute()
    return res.data[0]["name"] if res.data else None

def get_all_programs_client(user_id):
    res = supabase.table("programs").select("id, day_name, title").eq("client_id", user_id).execute()
    return [(r["id"], r["day_name"], r["title"]) for r in res.data]

def get_program_blocks(user_id, day_name):
    res = supabase.table("programs").select("title, content").eq("client_id", user_id).eq("day_name", day_name).execute()
    return [f"{r['title']}\n{r['content']}" for r in res.data]

def save_result(user_id, workout_name, block_index, result_text):
    supabase.table("results").insert({"user_id": user_id, "workout_name": workout_name, "block_index": block_index, "result_text": result_text}).execute()

def get_today_results(user_id, workout_name):
    from datetime import date
    today = date.today().isoformat()
    res = supabase.table("results").select("block_index, result_text").eq("user_id", user_id).eq("workout_name", workout_name).gte("created_at", today).order("block_index").execute()
    return [(r["block_index"], r["result_text"]) for r in res.data]

def log_message(user_id, message_id):
    supabase.table("message_log").insert({"user_id": user_id, "message_id": message_id}).execute()

# ИСПРАВЛЕННАЯ ФУНКЦИЯ ГЕНЕРАЦИИ КАРТИНКИ (динамическая высота)
def create_workout_image(block_text, filename="workout.png"):
    W = 1080
    # Временная высота, чтобы отрисовать текст и понять его реальный размер
    dummy_img = Image.new('RGB', (W, 1000), color='#111111')
    dummy_draw = ImageDraw.Draw(dummy_img)
    
    try:
        font_title = ImageFont.truetype("font.ttf", 60)
        font_text = ImageFont.truetype("font.ttf", 45)
    except IOError:
        font_title = ImageFont.load_default()
        font_text = ImageFont.load_default()
        
    lines = block_text.split('\n')
    if not lines:
        return filename
        
    title = lines[0].upper()
    
    # Рассчитываем высоту динамически
    y_offset = 350
    wrapped_lines = []
    
    # Сначала разбиваем текст на строки нужной ширины
    for line in lines[1:]:
        if not line.strip():
            wrapped_lines.append("")
            continue
        words = line.split(' ')
        current_line = ""
        for word in words:
            test_line = current_line + word + " "
            bbox = dummy_draw.textbbox((0, 0), test_line, font=font_text)
            if bbox[2] - bbox[0] > W - 100:
                wrapped_lines.append(current_line.strip())
                current_line = word + " "
            else:
                current_line = test_line
        if current_line:
            wrapped_lines.append(current_line.strip())
            
    # Вычисляем нужную высоту: начальный отступ + количество строк * высоту строки + запас
    # Каждая пустая строка тоже занимает место
    H = y_offset + (len(wrapped_lines) * 70) + 200 
    
    # Создаем картинку уже с правильной высотой
    img = Image.new('RGB', (W, H), color='#111111')
    draw = ImageDraw.Draw(img)
    
    # Рисуем заголовок
    title_bbox = draw.textbbox((0, 0), title, font=font_title)
    title_w = title_bbox[2] - title_bbox[0]
    
    # Если заголовок слишком длинный, обрезаем или переносим (упрощенно - просто центрируем)
    if title_w > W - 100:
        title = title[:30] + "..."
        title_bbox = draw.textbbox((0, 0), title, font=font_title)
        title_w = title_bbox[2] - title_bbox[0]
        
    draw.text(((W - title_w) / 2, 150), title, font=font_title, fill='#7CFC00')
    draw.rectangle([(W/2 - 150, 250), (W/2 + 150, 260)], fill='#7CFC00')
    
    # Рисуем основной текст
    current_y = 350
    for line in wrapped_lines:
        if line:
            line_bbox = draw.textbbox((0, 0), line, font=font_text)
            line_w = line_bbox[2] - line_bbox[0]
            draw.text(((W - line_w) / 2, current_y), line, font=font_text, fill='white')
        current_y += 70 # Шаг между строками
        
    img.save(filename)
    return filename

def get_workout_reply_keyboard(user_id, active_workout=None):
    programs = get_all_programs_client(user_id)
    if not programs:
        return None
    unique_days = list(set([p[1] for p in programs]))
    keyboard_buttons = []
    for day in unique_days:
        btn_text = day[:30]
        keyboard_buttons.append([KeyboardButton(text=btn_text)])
    if active_workout:
        keyboard_buttons.append([KeyboardButton(text="🏁 Завершить тренировку")])
    keyboard_buttons.append([KeyboardButton(text="🔄 Обновить меню")])
    return ReplyKeyboardMarkup(
        keyboard=keyboard_buttons,
        resize_keyboard=True,
        input_field_placeholder="Выберите день тренировки..."
    )

async def daily_cleanup():
    logging.info("Запуск ежедневной очистки чатов...")
    res = supabase.table("message_log").select("user_id, message_id").execute()
    logs = [(r["user_id"], r["message_id"]) for r in res.data]
    user_messages = {}
    for user_id, msg_id in logs:
        if user_id not in user_messages:
            user_messages[user_id] = []
        user_messages[user_id].append(msg_id)
    for user_id, msg_ids in user_messages.items():
        deleted_count = 0
        failed_count = 0
        try:
            for i in range(0, len(msg_ids), 100):
                chunk = msg_ids[i:i+100]
                try:
                    await client_bot.delete_messages(chat_id=user_id, message_ids=chunk)
                    deleted_count += len(chunk)
                except Exception as e:
                    logging.error(f"Ошибка при удалении пачки для {user_id}: {e}")
                    failed_count += len(chunk)
            if failed_count == 0:
                await client_bot.send_message(chat_id=user_id, text="🧹 Чат полностью очищен. Нажми /start, чтобы обновить меню.")
            else:
                await client_bot.send_message(chat_id=user_id, text=f"🧹 Удалено: {deleted_count}.\n⚠️ Не удалось удалить {failed_count} (старше 48 часов).")
        except Exception as e:
            logging.error(f"Критическая ошибка при очистке чата {user_id}: {e}")
    supabase.table("message_log").delete().neq("id", 0).execute()

@client_dp.message(CommandStart())
async def client_cmd_start(message: Message, state: FSMContext):
    log_message(message.from_user.id, message.message_id)
    name = get_client_name(message.from_user.id)
    if not name:
        await message.answer("Привет! Давай познакомимся. Напиши свое имя (например: Иван):")
        await state.set_state(RegistrationState.waiting_for_name)
        return
    keyboard = get_workout_reply_keyboard(message.from_user.id)
    if keyboard:
        await message.answer(f"Привет, {name}! Твоя программа готова. Выбери день на клавиатуре внизу 👇", reply_markup=keyboard)
    else:
        await message.answer(f"Привет, {name}! Пока нет доступных тренировок. Тренер скоро их добавит!", reply_markup=ReplyKeyboardRemove())

@client_dp.message(RegistrationState.waiting_for_name)
async def process_name(message: Message, state: FSMContext):
    name = message.text.strip()
    register_client(message.from_user.id, name)
    await state.clear()
    await client_cmd_start(message, state)

@client_dp.message(F.text == "🔄 Обновить меню")
async def btn_refresh_menu(message: Message, state: FSMContext):
    user_data = await state.get_data()
    active = user_data.get('day_name')
    keyboard = get_workout_reply_keyboard(message.from_user.id, active_workout=active)
    if keyboard:
        await message.answer("Меню обновлено! Выбери день:", reply_markup=keyboard)
    else:
        await message.answer("Пока нет доступных тренировок.", reply_markup=ReplyKeyboardRemove())

@client_dp.message(F.text == "🏁 Завершить тренировку")
async def process_finish_workout(message: Message, state: FSMContext):
    user_data = await state.get_data()
    day_name = user_data.get('day_name')
    if not day_name:
        await message.answer("Тренировка не найдена. Пожалуйста, выберите день заново.")
        return
    results = get_today_results(message.from_user.id, day_name)
    summary = "<b>🏆 ТРЕНИРОВКА ЗАВЕРШЕНА!</b>\n━━━━━━━━━━━━━━━━━━\n\n"
    if results:
        summary += f"<b>Твои результаты ({day_name}):</b>\n"
        for b_num, b_text in results:
            summary += f"🔹 <b>Блок {b_num}:</b> {b_text}\n"
    else:
        summary += "Ты не внес результаты, но главное — ты сделал тренировку!\n"
    summary += "\n━━━━━━━━━━━━━━━━━━\n"
    summary += "💪 <b>Спасибо за тренировку!✋ Возвращайтесь за новой.</b> 🤸‍♂️"
    msg_final = await message.answer(summary, parse_mode="HTML")
    log_message(message.from_user.id, msg_final.message_id)
    await state.clear()
    keyboard = get_workout_reply_keyboard(message.from_user.id)
    await message.answer("Выберите день для следующей тренировки:", reply_markup=keyboard)

@client_dp.message(F.text, ~StateFilter(ResultState.waiting_for_result))
async def process_workout_from_reply(message: Message, state: FSMContext):
    day_name = message.text
    programs = get_all_programs_client(message.from_user.id)
    valid_days = [p[1] for p in programs]
    if day_name not in valid_days:
        return
    blocks_content = get_program_blocks(message.from_user.id, day_name)
    msg_loading = await message.answer(f"Загружаю <b>{day_name}</b>...", parse_mode="HTML")
    log_message(message.from_user.id, msg_loading.message_id)
    await state.update_data(day_name=day_name)
    keyboard = get_workout_reply_keyboard(message.from_user.id, active_workout=day_name)
    await message.answer("Тренировка началась! Когда закончишь, нажми '🏁 Завершить тренировку' внизу.", reply_markup=keyboard)
    for idx, block in enumerate(blocks_content):
        img_path = create_workout_image(block, f"block_{idx}.png")
        builder = InlineKeyboardBuilder()
        builder.button(text=f"📝 Внести результат Блок {idx+1}", callback_data=f"res_{idx}")
        builder.adjust(1)
        photo = FSInputFile(img_path)
        msg_photo = await message.answer_photo(photo=photo, reply_markup=builder.as_markup())
        log_message(message.from_user.id, msg_photo.message_id)
        os.remove(img_path)

@client_dp.callback_query(F.data.startswith("res_"))
async def ask_for_result(callback: CallbackQuery, state: FSMContext):
    block_idx = int(callback.data.split("_")[1])
    await state.update_data(block_idx=block_idx)
    await state.set_state(ResultState.waiting_for_result)
    msg = await callback.message.answer(f"Напиши свой результат для <b>Блока {block_idx+1}</b>:", parse_mode="HTML")
    log_message(callback.from_user.id, msg.message_id)
    await callback.answer()

@client_dp.message(ResultState.waiting_for_result)
async def save_client_result(message: Message, state: FSMContext):
    user_data = await state.get_data()
    day_name = user_data.get('day_name')
    block_idx = user_data.get('block_idx', 0)
    save_result(message.from_user.id, day_name, block_idx + 1, message.text)
    log_message(message.from_user.id, message.message_id)
    if message.from_user.id != ADMIN_ID:
        try:
            client_name = get_client_name(message.from_user.id) or "Неизвестный"
            trainer_msg = f"🔔 <b>Новый результат от клиента!</b>\n\n"
            trainer_msg += f"👤 Клиент: <b>{client_name}</b> (ID: {message.from_user.id})\n"
            trainer_msg += f"🏋️ Тренировка: <b>{day_name}</b>\n"
            trainer_msg += f"📝 Блок {block_idx + 1}: {message.text}\n"
            await trainer_bot.send_message(chat_id=ADMIN_ID, text=trainer_msg, parse_mode="HTML")
        except Exception as e:
            logging.error(f"Не удалось отправить уведомление тренеру: {e}")
    await state.set_state(None)
    await message.answer(f"✅ Результат {block_idx+1} сохранен! Внеси результат для другого блока или 🏁 заверши тренировку.")

# ============================================================
# ЗАПУСК
# ============================================================
async def main():
    Thread(target=run_flask, daemon=True).start()
    logging.info("Flask health check запущен.")
    scheduler = AsyncIOScheduler()
    scheduler.add_job(daily_cleanup, 'cron', hour=23, minute=59)
    scheduler.start()
    await asyncio.gather(
        trainer_dp.start_polling(trainer_bot),
        client_dp.start_polling(client_bot)
    )

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stdout)
    asyncio.run(main())