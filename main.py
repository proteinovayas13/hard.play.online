import asyncio
import logging
import sys
import os
import time
import psycopg2
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, StateFilter
from aiogram.types import Message, CallbackQuery, FSInputFile, ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from PIL import Image, ImageDraw, ImageFont
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# --- НАСТРОЙКИ ---
BOT_TOKEN = "9285014061:AAExOlRqFn9ZyvPHoYoHTv4J6zonAaztfds"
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
            logging.warning(f"База данных еще не готова (попытка {i+1}/10). Ждем 3 секунды...")
            time.sleep(3)
    raise Exception("Не удалось подключиться к базе данных после 10 попыток.")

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

def register_client(user_id, name):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("INSERT INTO clients (user_id, name) VALUES (%s, %s) ON CONFLICT (user_id) DO UPDATE SET name = EXCLUDED.name", (user_id, name))
    conn.commit()
    cursor.close()
    conn.close()

def get_client_name(user_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT name FROM clients WHERE user_id = %s", (user_id,))
    row = cursor.fetchone()
    cursor.close()
    conn.close()
    return row[0] if row else None

def get_all_programs(user_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT id, day_name, title FROM programs WHERE client_id = %s", (user_id,))
    rows = cursor.fetchall()
    cursor.close()
    conn.close()
    return rows

def get_program_blocks(user_id, day_name):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT title, content FROM programs WHERE client_id = %s AND day_name = %s", (user_id, day_name))
    rows = cursor.fetchall()
    cursor.close()
    conn.close()
    return [f"{row[0]}\n{row[1]}" for row in rows]

def save_result(user_id, workout_name, block_index, result_text):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("INSERT INTO results (user_id, workout_name, block_index, result_text) VALUES (%s, %s, %s, %s)", (user_id, workout_name, block_index, result_text))
    conn.commit()
    cursor.close()
    conn.close()

def get_today_results(user_id, workout_name):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT block_index, result_text 
        FROM results 
        WHERE user_id = %s AND workout_name = %s AND DATE(created_at) = CURRENT_DATE
        ORDER BY block_index
    """, (user_id, workout_name))
    rows = cursor.fetchall()
    cursor.close()
    conn.close()
    return rows

def log_message(user_id, message_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("INSERT INTO message_log (user_id, message_id) VALUES (%s, %s)", (user_id, message_id))
    conn.commit()
    cursor.close()
    conn.close()

# --- ГЕНЕРАЦИЯ КАРТИНКИ ---
def create_workout_image(block_text, filename="workout.png"):
    W, H = 1080, 1080
    img = Image.new('RGB', (W, H), color='#111111')
    draw = ImageDraw.Draw(img)
    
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
    
    title_bbox = draw.textbbox((0, 0), title, font=font_title)
    title_w = title_bbox[2] - title_bbox[0]
    
    if title_w > W - 100:
        words = title.split(' ')
        title = ""
        for word in words:
            if draw.textbbox((0, 0), title + word, font=font_title)[2] > W - 100:
                break
            title += word + " "
            
    title_bbox = draw.textbbox((0, 0), title, font=font_title)
    title_w = title_bbox[2] - title_bbox[0]
    draw.text(((W - title_w) / 2, 150), title, font=font_title, fill='#7CFC00')
    
    draw.rectangle([(W/2 - 150, 250), (W/2 + 150, 260)], fill='#7CFC00')
    
    y_offset = 350
    for line in lines[1:]:
        if not line.strip():
            continue
        words = line.split(' ')
        current_line = ""
        for word in words:
            test_line = current_line + word + " "
            bbox = draw.textbbox((0, 0), test_line, font=font_text)
            if bbox[2] - bbox[0] > W - 100:
                line_bbox = draw.textbbox((0, 0), current_line, font=font_text)
                line_w = line_bbox[2] - line_bbox[0]
                draw.text(((W - line_w) / 2, y_offset), current_line, font=font_text, fill='white')
                y_offset += 60
                current_line = word + " "
            else:
                current_line = test_line
        if current_line:
            line_bbox = draw.textbbox((0, 0), current_line, font=font_text)
            line_w = line_bbox[2] - line_bbox[0]
            draw.text(((W - line_w) / 2, y_offset), current_line, font=font_text, fill='white')
            y_offset += 60
        y_offset += 10
    
    img.save(filename)
    return filename

# --- КЛАВИАТУРЫ ---
def get_workout_reply_keyboard(user_id, active_workout=None):
    programs = get_all_programs(user_id)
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
    
    keyboard = ReplyKeyboardMarkup(
        keyboard=keyboard_buttons,
        resize_keyboard=True,
        input_field_placeholder="Выберите день тренировки..."
    )
    return keyboard

# --- СОСТОЯНИЯ (FSM) ---
class ResultState(StatesGroup):
    waiting_for_result = State()

class RegistrationState(StatesGroup):
    waiting_for_name = State()

dp = Dispatcher()
bot = Bot(token=BOT_TOKEN)

# --- ЗАДАЧА ОЧИСТКИ ---
async def daily_cleanup():
    logging.info("Запуск ежедневной очистки чатов...")
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT user_id, message_id FROM message_log")
    logs = cursor.fetchall()
    cursor.close()
    conn.close()
    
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
                    await bot.delete_messages(chat_id=user_id, message_ids=chunk)
                    deleted_count += len(chunk)
                except Exception as e:
                    logging.error(f"Ошибка при удалении пачки для {user_id}: {e}")
                    failed_count += len(chunk)
            
            if failed_count == 0:
                await bot.send_message(chat_id=user_id, text="🧹 Чат полностью очищен. Нажми /start, чтобы обновить меню.")
            else:
                await bot.send_message(chat_id=user_id, text=f"🧹 Удалено: {deleted_count}.\n⚠️ Не удалось удалить {failed_count} (старше 48 часов).")
        except Exception as e:
            logging.error(f"Критическая ошибка при очистке чата {user_id}: {e}")
            
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM message_log")
    conn.commit()
    cursor.close()
    conn.close()

# --- ХЕНДЛЕРЫ ---
@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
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
        # Если тренировок нет — УДАЛЯЕМ старые кнопки
        await message.answer(f"Привет, {name}! Пока нет доступных тренировок. Тренер скоро их добавит!", reply_markup=ReplyKeyboardRemove())

@dp.message(RegistrationState.waiting_for_name)
async def process_name(message: Message, state: FSMContext):
    name = message.text.strip()
    register_client(message.from_user.id, name)
    await state.clear()
    await cmd_start(message, state)

@dp.message(F.text == "🔄 Обновить меню")
async def btn_refresh_menu(message: Message, state: FSMContext):
    user_data = await state.get_data()
    active = user_data.get('day_name') 
    keyboard = get_workout_reply_keyboard(message.from_user.id, active_workout=active)
    if keyboard:
        await message.answer("Меню обновлено! Выбери день:", reply_markup=keyboard)
    else:
        # Если тренировок нет — УДАЛЯЕМ старые кнопки
        await message.answer("Пока нет доступных тренировок.", reply_markup=ReplyKeyboardRemove())

@dp.message(F.text == "🏁 Завершить тренировку")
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

@dp.message(F.text, ~StateFilter(ResultState.waiting_for_result))
async def process_workout_from_reply(message: Message, state: FSMContext):
    day_name = message.text
    
    programs = get_all_programs(message.from_user.id)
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

@dp.callback_query(F.data.startswith("res_"))
async def ask_for_result(callback: CallbackQuery, state: FSMContext):
    block_idx = int(callback.data.split("_")[1])
    
    await state.update_data(block_idx=block_idx)
    await state.set_state(ResultState.waiting_for_result)
    
    msg = await callback.message.answer(f"Напиши свой результат для <b>Блока {block_idx+1}</b>:", parse_mode="HTML")
    log_message(callback.from_user.id, msg.message_id)
    await callback.answer()

@dp.message(ResultState.waiting_for_result)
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
            await bot.send_message(chat_id=ADMIN_ID, text=trainer_msg, parse_mode="HTML")
        except Exception as e:
            logging.error(f"Не удалось отправить уведомление тренеру: {e}")
    
    await state.set_state(None)
    await message.answer(f"✅ Результат {block_idx+1} сохранен! Внеси результат для другого блока или 🏁 заверши тренировку.")

async def main():
    init_db()
    scheduler = AsyncIOScheduler()
    scheduler.add_job(daily_cleanup, 'cron', hour=23, minute=59)
    scheduler.start()
    await dp.start_polling(bot)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stdout)
    asyncio.run(main())