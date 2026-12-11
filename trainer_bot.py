import asyncio
import logging
import sys
import time
import psycopg2
import re
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder

# --- НАСТРОЙКИ ---
TRAINER_BOT_TOKEN = "7342916865:AAGFNBzis28kp-OXgInZzKyl-29Q2uWd-N0"
ADMIN_ID = 6159736716

# --- ПОДКЛЮЧЕНИЕ К БАЗЕ (POSTGRESQL) ---
DB_HOST = "db"
DB_NAME = "fitness_bot"
DB_USER = "bot_user"
DB_PASSWORD = "bot_password"

def get_db_connection():
    for i in range(10):
        try:
            return psycopg2.connect(host=DB_HOST, database=DB_NAME, user=DB_USER, password=DB_PASSWORD)
        except psycopg2.OperationalError:
            time.sleep(3)
    raise Exception("Не удалось подключиться к базе данных.")

# --- БАЗА ДАННЫХ ---
def init_db():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('CREATE TABLE IF NOT EXISTS programs (id SERIAL PRIMARY KEY, client_id BIGINT, day_name TEXT, title TEXT, content TEXT)')
    cursor.execute('CREATE TABLE IF NOT EXISTS results (id SERIAL PRIMARY KEY, user_id BIGINT, workout_name TEXT, block_index INTEGER, result_text TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)')
    cursor.execute('CREATE TABLE IF NOT EXISTS message_log (id SERIAL PRIMARY KEY, user_id BIGINT, message_id BIGINT)')
    cursor.execute('CREATE TABLE IF NOT EXISTS clients (user_id BIGINT PRIMARY KEY, name TEXT)')
    conn.commit()
    cursor.close()
    conn.close()

def get_all_clients():
    conn = get_db_connection()
    cursor = conn.cursor()
    # Убрали фильтр, теперь показываем ВСЕХ, включая вас
    cursor.execute("SELECT user_id, name FROM clients ORDER BY name")
    rows = cursor.fetchall()
    cursor.close()
    conn.close()
    return rows

def add_program_block(client_id, day_name, title, content):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("INSERT INTO programs (client_id, day_name, title, content) VALUES (%s, %s, %s, %s)", (client_id, day_name, title, content))
    conn.commit()
    cursor.close()
    conn.close()

def clear_programs():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM programs")
    conn.commit()
    cursor.close()
    conn.close()

def get_all_programs():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT p.client_id, c.name, p.day_name, p.title 
        FROM programs p
        LEFT JOIN clients c ON p.client_id = c.user_id
        ORDER BY c.name, p.day_name
    """)
    rows = cursor.fetchall()
    cursor.close()
    conn.close()
    return rows

def get_all_results(admin_id, show_all=False):
    conn = get_db_connection()
    cursor = conn.cursor()
    if show_all:
        cursor.execute("""
            SELECT r.user_id, c.name, r.workout_name, r.block_index, r.result_text, r.created_at 
            FROM results r
            LEFT JOIN clients c ON r.user_id = c.user_id
            ORDER BY r.created_at DESC
        """)
    else:
        cursor.execute("""
            SELECT r.user_id, c.name, r.workout_name, r.block_index, r.result_text, r.created_at 
            FROM results r
            LEFT JOIN clients c ON r.user_id = c.user_id
            ORDER BY r.created_at DESC
        """, (admin_id,))
    rows = cursor.fetchall()
    cursor.close()
    conn.close()
    return rows

def clear_my_results(admin_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM results WHERE user_id = %s", (admin_id,))
    conn.commit()
    cursor.close()
    conn.close()

def get_day_full_text(client_id, day_name):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT title, content FROM programs WHERE client_id = %s AND day_name = %s ORDER BY id", (client_id, day_name))
    rows = cursor.fetchall()
    cursor.close()
    conn.close()
    
    full_text = ""
    for title, content in rows:
        full_text += f"{title}\n{content}\n\n"
    return full_text.strip()

# --- СОСТОЯНИЯ (FSM) ---
class AdminState(StatesGroup):
    waiting_for_day_name = State()
    waiting_for_content = State()
    waiting_for_edit_content = State()

dp = Dispatcher()
bot = Bot(token=TRAINER_BOT_TOKEN)

# --- НИЖНЯЯ КЛАВИАТУРА ---
def get_main_reply_keyboard():
    keyboard_buttons = [
        [KeyboardButton(text="➕ Добавить тренировку")],
        [KeyboardButton(text="📤 Посмотреть программу")],
        [KeyboardButton(text="📊 Все результаты"), KeyboardButton(text="📊 Только клиенты")],
        [KeyboardButton(text="✏️ Редактировать")],
        [KeyboardButton(text="🧹 Очистить мои тесты"), KeyboardButton(text="🗑 Очистить всё")]
    ]
    keyboard = ReplyKeyboardMarkup(
        keyboard=keyboard_buttons,
        resize_keyboard=True,
        input_field_placeholder="Выберите действие в меню..."
    )
    return keyboard

# --- ХЕНДЛЕРЫ ---
@dp.message(CommandStart())
async def cmd_start(message: Message):
    if message.from_user.id != ADMIN_ID:
        await message.answer("У вас нет доступа к этому боту.")
        return
    await message.answer("👨‍🏫 Привет, Тренер! Выберите действие на клавиатуре внизу 👇", reply_markup=get_main_reply_keyboard())

# --- ДОБАВЛЕНИЕ ---
@dp.message(F.text == "➕ Добавить тренировку")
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

@dp.callback_query(F.data.startswith("add_for_"))
async def process_add_client(callback: CallbackQuery, state: FSMContext):
    client_id = int(callback.data.replace("add_for_", ""))
    await state.update_data(client_id=client_id)
    
    await callback.message.answer("Введите название дня (например: '1 у себя'):")
    await state.set_state(AdminState.waiting_for_day_name)
    await callback.answer()

@dp.message(AdminState.waiting_for_day_name)
async def process_day_name(message: Message, state: FSMContext):
    await state.update_data(day_name=message.text)
    await message.answer("Отправьте текст тренировки (одним сообщением):")
    await state.set_state(AdminState.waiting_for_content)

@dp.message(AdminState.waiting_for_content)
async def process_content(message: Message, state: FSMContext):
    data = await state.get_data()
    client_id = data['client_id']
    day_name = data['day_name']
    content = message.text
    
    lines = [line.strip() for line in content.split('\n') if line.strip()]
    
    current_block_title = None
    current_block_content = []
    blocks_saved = 0
    
    if not any(re.match(r'^\d+\.', line) for line in lines):
        add_program_block(client_id, day_name, "Тренировка", content)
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
    await message.answer(f"✅ Тренировка добавлена! Сохранено блоков: {blocks_saved}", reply_markup=get_main_reply_keyboard())

# --- ПРОСМОТР ПРОГРАММЫ ---
@dp.message(F.text == "📤 Посмотреть программу")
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

# --- РЕЗУЛЬТАТЫ ---
@dp.message(F.text == "📊 Все результаты")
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

@dp.message(F.text == "📊 Только клиенты")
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

# --- РЕДАКТИРОВАНИЕ ---
@dp.message(F.text == "✏️ Редактировать")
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

@dp.callback_query(F.data.startswith("edit_client_"))
async def process_edit_client(callback: CallbackQuery):
    client_id = int(callback.data.replace("edit_client_", ""))
    
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT DISTINCT day_name FROM programs WHERE client_id = %s", (client_id,))
    days = [row[0] for row in cursor.fetchall()]
    cursor.close()
    conn.close()
    
    builder = InlineKeyboardBuilder()
    for day in days:
        builder.button(text=day, callback_data=f"edit_day_{client_id}_{day}")
    builder.adjust(1)
    
    await callback.message.answer(f"Выберите день:", reply_markup=builder.as_markup())
    await callback.answer()

@dp.callback_query(F.data.startswith("edit_day_"))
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

@dp.callback_query(F.data.startswith("change_"))
async def process_change_text(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split("_")
    client_id = int(parts[1])
    day_name = "_".join(parts[2:])
    
    await state.update_data(edit_client_id=client_id, edit_day=day_name)
    
    await callback.message.answer(f"Введите новый текст для дня '{day_name}':")
    await state.set_state(AdminState.waiting_for_edit_content)
    await callback.answer()

@dp.message(AdminState.waiting_for_edit_content)
async def save_edited_content(message: Message, state: FSMContext):
    data = await state.get_data()
    client_id = data['edit_client_id']
    day_name = data['edit_day']
    new_content = message.text
    
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM programs WHERE client_id = %s AND day_name = %s", (client_id, day_name))
    conn.commit()
    cursor.close()
    conn.close()
    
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

# --- ОЧИСТКА ---
@dp.message(F.text == "🧹 Очистить мои тесты")
async def btn_clear_my_tests(message: Message):
    clear_my_results(ADMIN_ID)
    await message.answer("🧹 Все ваши тестовые результаты удалены!", reply_markup=get_main_reply_keyboard())

@dp.message(F.text == "🗑 Очистить всё")
async def btn_clear_all(message: Message):
    clear_programs()
    await message.answer("🗑 Все тренировки удалены из базы.", reply_markup=get_main_reply_keyboard())

async def main():
    init_db()
    await dp.start_polling(bot)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stdout)
    asyncio.run(main())