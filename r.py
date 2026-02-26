import os
import sys
import subprocess
import shutil
import requests
import zipfile
import io
from pathlib import Path
from dotenv import load_dotenv
import telebot
from telebot import types
import threading
import time
import re

# Загружаем переменные окружения для менеджер-бота
load_dotenv()

# Конфигурация
MANAGER_BOT_TOKEN = os.getenv('MANAGER_BOT_TOKEN')
BOTS_DIRECTORY = os.getenv('BOTS_DIRECTORY', './running_bots')
ALLOWED_USERS = list(map(int, os.getenv('ALLOWED_USERS', '').split(','))) if os.getenv('ALLOWED_USERS') else []

bot = telebot.TeleBot(MANAGER_BOT_TOKEN)

# Хранилище запущенных процессов
running_processes = {}
user_sessions = {}


class BotProcess:
    def __init__(self, repo_url, city_name, process, directory):
        self.repo_url = repo_url
        self.city_name = city_name
        self.process = process
        self.directory = directory
        self.start_time = time.time()


def is_user_allowed(user_id):
    """Проверка, разрешен ли пользователь"""
    return not ALLOWED_USERS or user_id in ALLOWED_USERS


def extract_github_info(repo_url):
    """Извлекает username и repo name из URL GitHub"""
    # Поддерживаемые форматы:
    # https://github.com/username/repo
    # https://github.com/username/repo.git
    # github.com/username/repo

    pattern = r'(?:https?://)?(?:www\.)?github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$'
    match = re.match(pattern, repo_url.strip())

    if match:
        return match.group(1), match.group(2).replace('.git', '')
    return None, None


def download_from_github(repo_url, target_dir):
    """Скачивает репозиторий с GitHub как ZIP"""
    username, repo_name = extract_github_info(repo_url)

    if not username or not repo_name:
        raise Exception("Неверный формат ссылки на GitHub")

    # Формируем URL для скачивания ZIP архива
    zip_url = f"https://github.com/{username}/{repo_name}/archive/refs/heads/main.zip"

    # Пробуем также ветку master если main не существует
    response = requests.get(zip_url)
    if response.status_code != 200:
        zip_url = f"https://github.com/{username}/{repo_name}/archive/refs/heads/master.zip"
        response = requests.get(zip_url)

        if response.status_code != 200:
            raise Exception("Не удалось скачать репозиторий. Убедитесь, что репозиторий существует и доступен.")

    # Распаковываем ZIP
    with zipfile.ZipFile(io.BytesIO(response.content)) as zip_file:
        # Получаем имя корневой папки в архиве
        root_folder = zip_file.namelist()[0].split('/')[0]

        # Распаковываем все файлы
        zip_file.extractall(target_dir)

        # Перемещаем файлы из вложенной папки в целевую директорию
        extracted_path = Path(target_dir) / root_folder
        for item in extracted_path.iterdir():
            shutil.move(str(item), target_dir)

        # Удаляем пустую папку
        shutil.rmtree(extracted_path)

    return True


@bot.message_handler(commands=['start'])
def send_welcome(message):
    if not is_user_allowed(message.from_user.id):
        bot.reply_to(message, "У вас нет доступа к этому боту.")
        return

    # Очищаем сессию пользователя при старте
    if message.chat.id in user_sessions:
        del user_sessions[message.chat.id]

    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    markup.add(types.KeyboardButton('/start'), types.KeyboardButton('/list'))
    markup.add(types.KeyboardButton('/stop'), types.KeyboardButton('/status'))
    markup.add(types.KeyboardButton('/cancel'))

    bot.reply_to(
        message,
        "👋 Привет! Я бот-менеджер для запуска других ботов.\n\n"
        "📝 Просто отправь мне ссылку на GitHub репозиторий с ботом, "
        "и я его запущу.\n\n"
        "Команды:\n"
        "/start - показать это меню\n"
        "/list - список запущенных ботов\n"
        "/stop - остановить бота\n"
        "/status - статус всех ботов\n"
        "/cancel - отменить текущую операцию",
        reply_markup=markup
    )


@bot.message_handler(commands=['cancel'])
def cancel_operation(message):
    if not is_user_allowed(message.from_user.id):
        return

    if message.chat.id in user_sessions:
        del user_sessions[message.chat.id]
        bot.reply_to(message, "✅ Текущая операция отменена. Можете начать заново.")
    else:
        bot.reply_to(message, "Нет активной операции для отмены.")


@bot.message_handler(commands=['list'])
def list_bots(message):
    if not is_user_allowed(message.from_user.id):
        return

    if not running_processes:
        bot.reply_to(message, "Нет запущенных ботов.")
        return

    response = "📋 Запущенные боты:\n\n"
    active_bots = False

    for pid, bot_proc in list(running_processes.items()):
        if bot_proc.process.poll() is None:  # Только работающие процессы
            active_bots = True
            uptime = time.time() - bot_proc.start_time
            hours = int(uptime // 3600)
            minutes = int((uptime % 3600) // 60)
            response += f"🔹 {bot_proc.city_name} (PID: {pid})\n"
            response += f"   Репозиторий: {bot_proc.repo_url}\n"
            response += f"   Время работы: {hours}ч {minutes}м\n\n"

    if not active_bots:
        response = "Нет активных ботов."

    bot.reply_to(message, response)


@bot.message_handler(commands=['status'])
def check_status(message):
    if not is_user_allowed(message.from_user.id):
        return

    if not running_processes:
        bot.reply_to(message, "Нет запущенных ботов.")
        return

    response = "📊 Статус ботов:\n\n"
    to_remove = []

    for pid, bot_proc in list(running_processes.items()):
        if bot_proc.process.poll() is None:
            status = "🟢 Работает"
        else:
            status = "🔴 Остановлен"
            to_remove.append(pid)

        response += f"{bot_proc.city_name}: {status}\n"

    # Удаляем завершенные процессы
    for pid in to_remove:
        if pid in running_processes:
            del running_processes[pid]

    bot.reply_to(message, response)


@bot.message_handler(commands=['stop'])
def stop_bot_command(message):
    if not is_user_allowed(message.from_user.id):
        return

    if not running_processes:
        bot.reply_to(message, "Нет запущенных ботов для остановки.")
        return

    markup = types.InlineKeyboardMarkup(row_width=1)
    active_bots = False

    for pid, bot_proc in list(running_processes.items()):
        if bot_proc.process.poll() is None:  # Только работающие боты
            active_bots = True
            button = types.InlineKeyboardButton(
                f"❌ {bot_proc.city_name}",
                callback_data=f"stop_{pid}"
            )
            markup.add(button)

    if active_bots:
        bot.send_message(
            message.chat.id,
            "Выберите бота для остановки:",
            reply_markup=markup
        )
    else:
        bot.reply_to(message, "Нет работающих ботов для остановки.")


@bot.callback_query_handler(func=lambda call: call.data.startswith('stop_'))
def stop_bot_callback(call):
    if not is_user_allowed(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Нет доступа")
        return

    pid = int(call.data.split('_')[1])

    if pid in running_processes:
        bot_proc = running_processes[pid]

        # Останавливаем процесс
        if bot_proc.process.poll() is None:
            bot_proc.process.terminate()
            try:
                bot_proc.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                bot_proc.process.kill()

        # Удаляем директорию
        try:
            shutil.rmtree(bot_proc.directory)
        except Exception as e:
            print(f"Ошибка при удалении директории: {e}")

        # Удаляем из списка
        del running_processes[pid]

        bot.answer_callback_query(call.id, "✅ Бот остановлен")
        bot.edit_message_text(
            f"✅ Бот для города {bot_proc.city_name} успешно остановлен.",
            call.message.chat.id,
            call.message.message_id
        )
    else:
        bot.answer_callback_query(call.id, "❌ Бот не найден")


@bot.message_handler(func=lambda message: True)
def handle_messages(message):
    if not is_user_allowed(message.from_user.id):
        bot.reply_to(message, "У вас нет доступа к этому боту.")
        return

    chat_id = message.chat.id
    text = message.text.strip()

    # Проверяем, находится ли пользователь в процессе добавления бота
    if chat_id in user_sessions:
        session = user_sessions[chat_id]

        # Если ожидаем название города
        if session.get('awaiting') == 'city_name':
            city_name = text
            if not city_name:
                bot.reply_to(message, "Название города не может быть пустым. Попробуйте снова:")
                return

            # Сохраняем название города и переходим к запросу .env
            session['city_name'] = city_name
            session['awaiting'] = 'env_file'

            bot.send_message(
                chat_id,
                "Теперь отправьте содержимое .env файла для бота (или отправьте /skip, чтобы пропустить):"
            )
            return

        # Если ожидаем .env файл
        elif session.get('awaiting') == 'env_file':
            if text == '/skip':
                session['env_content'] = None
            else:
                session['env_content'] = text

            # Запускаем процесс загрузки и запуска бота
            process_repository(chat_id, message)
            return

    # Если пользователь не в процессе, проверяем ссылку на GitHub
    if 'github.com' in text:
        # Проверяем формат ссылки
        username, repo = extract_github_info(text)
        if not username or not repo:
            bot.reply_to(message, "Неверный формат ссылки. Используйте: https://github.com/username/repo")
            return

        # Начинаем новую сессию
        user_sessions[chat_id] = {
            'repo_url': text,
            'awaiting': 'city_name'
        }

        markup = types.ForceReply(selective=False)
        bot.send_message(
            chat_id,
            "Введите название города для этого бота:",
            reply_markup=markup
        )
    else:
        # Если это не ссылка и пользователь не в процессе
        bot.reply_to(
            chat_id,
            "Пожалуйста, отправьте ссылку на GitHub репозиторий или используйте /cancel для отмены."
        )


def process_repository(chat_id, message):
    """Обработка и запуск репозитория"""
    session = user_sessions.get(chat_id)
    if not session:
        return

    repo_url = session['repo_url']
    city_name = session['city_name']
    env_content = session.get('env_content')

    # Очищаем сессию пользователя
    del user_sessions[chat_id]

    # Отправляем сообщение о начале
    status_msg = bot.send_message(chat_id, f"⏳ Скачиваю репозиторий {repo_url}...")

    try:
        # Создаем уникальную директорию для бота
        safe_city_name = "".join(c for c in city_name if c.isalnum() or c in (' ', '-', '_')).rstrip()
        safe_city_name = safe_city_name.replace(' ', '_')
        timestamp = int(time.time())
        bot_dir = Path(BOTS_DIRECTORY) / f"{safe_city_name}_{timestamp}"
        bot_dir.mkdir(parents=True, exist_ok=True)

        # Скачиваем репозиторий
        download_from_github(repo_url, bot_dir)

        # Проверяем наличие main.py
        if not (bot_dir / 'main.py').exists():
            raise Exception("В репозитории не найден файл main.py")

        # Создаем .env файл если нужно
        if env_content:
            env_path = bot_dir / '.env'
            with open(env_path, 'w', encoding='utf-8') as f:
                f.write(env_content)
            bot.send_message(chat_id, f"✅ .env файл создан")

        # Запускаем бота
        bot.edit_message_text(
            f"✅ Репозиторий скачан. Запускаю бота для города {city_name}...",
            chat_id,
            status_msg.message_id
        )

        # Запускаем main.py в отдельном процессе
        process = subprocess.Popen(
            [sys.executable, 'main.py'],
            cwd=str(bot_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True
        )

        # Сохраняем информацию о процессе
        running_processes[process.pid] = BotProcess(
            repo_url=repo_url,
            city_name=city_name,
            process=process,
            directory=str(bot_dir)
        )

        # Запускаем поток для мониторинга вывода
        def monitor_output():
            stdout, stderr = process.communicate()
            if process.returncode != 0 and process.returncode is not None:
                try:
                    error_msg = stderr[:1000] if stderr else "Неизвестная ошибка"
                    bot.send_message(
                        chat_id,
                        f"⚠️ Бот для города {city_name} завершился с ошибкой:\n```\n{error_msg}\n```",
                        parse_mode='Markdown'
                    )
                except:
                    pass

        threading.Thread(target=monitor_output, daemon=True).start()

        # Даем боту время на запуск
        time.sleep(2)

        if process.poll() is None:
            bot.send_message(
                chat_id,
                f"🎉 Бот для города {city_name} успешно запущен!\n"
                f"PID: {process.pid}\n"
                f"Директория: {bot_dir}"
            )
        else:
            # Если процесс сразу завершился с ошибкой
            _, stderr = process.communicate()
            raise Exception(f"Бот завершился сразу после запуска: {stderr[:200]}")

    except Exception as e:
        bot.send_message(
            chat_id,
            f"❌ Ошибка при запуске бота:\n{str(e)}"
        )

        # Очищаем директорию в случае ошибки
        if 'bot_dir' in locals():
            try:
                shutil.rmtree(bot_dir)
                bot.send_message(chat_id, f"🧹 Директория {bot_dir} удалена")
            except:
                pass


def cleanup_stopped_processes():
    """Очистка завершенных процессов"""
    while True:
        time.sleep(60)  # Проверяем каждую минуту
        to_remove = []
        for pid, bot_proc in list(running_processes.items()):
            if bot_proc.process.poll() is not None:
                to_remove.append(pid)

        for pid in to_remove:
            try:
                if pid in running_processes:
                    bot_proc = running_processes[pid]
                    # Пытаемся удалить директорию
                    shutil.rmtree(bot_proc.directory, ignore_errors=True)
                    del running_processes[pid]
                    print(f"Очищен процесс {pid} для города {bot_proc.city_name}")
            except Exception as e:
                print(f"Ошибка при очистке процесса {pid}: {e}")


if __name__ == '__main__':
    # Создаем директорию для ботов
    Path(BOTS_DIRECTORY).mkdir(parents=True, exist_ok=True)

    # Запускаем поток очистки
    threading.Thread(target=cleanup_stopped_processes, daemon=True).start()

    print("Бот-менеджер запущен...")
    print(f"Директория для ботов: {BOTS_DIRECTORY}")
    print("Ожидание команд...")

    # Запускаем бота
    try:
        bot.infinity_polling(timeout=60, long_polling_timeout=60)
    except Exception as e:
        print(f"Ошибка при запуске бота: {e}")
        time.sleep(5)
        # Пробуем перезапустить
        bot.infinity_polling(timeout=60, long_polling_timeout=60)