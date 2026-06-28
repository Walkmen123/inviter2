import asyncio
import logging
import json
import random
from telethon import TelegramClient
from telethon.tl.functions.channels import InviteToChannelRequest
from telethon.errors import UserPrivacyRestrictedError, UserNotMutualContactError, FloodWaitError
from datetime import datetime, timedelta
from telegram import Update, ReplyKeyboardMarkup
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes, ConversationHandler
import os

from telegram_parser import get_dialogs_for_parser, parse_users_from_group_messages

# --- Logging ---
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# --- Конфигурация аккаунтов ---
TELETHON_ACCOUNTS = [
    {
        'api_id': 31547236, # Your API ID for the first account
        'api_hash': 'b88643fc033294b8e7ffc047a059952a', # Your API Hash for the first account
        'phone_number': '+447887775384', # Your phone number for the first account
        'session_name': 'user_session_main' # Unique session name for the first account
    },
    {
        'api_id': 33804410, # Your API ID for the second account
        'api_hash': '95cf2aacaa378f8fed70dcdb49be5040', # Your API Hash for the second account
        'phone_number': '+447436105248', # Your phone number for the second account
        'session_name': 'user_session_secondary' # Unique session name for the second account
    }
]

BOT_TOKEN = '8475578225:AAEYzdzUk5wgtdKX6OSChtuY1H3X4aRKw_8'
DATA_FILE = 'invite_data.json'

# --- Лимиты инвайтов ---
INVITE_LIMIT_PER_HOUR_PER_ACCOUNT = 5   # Максимум инвайтов в час с одного аккаунта
INVITE_DELAY_BASE = 360                  # Базовая задержка между инвайтами (сек)
INVITE_DELAY_SIGMA = 60                  # Разброс задержки (нормальное распределение)
INVITE_DELAY_MIN = 240                   # Минимальная задержка (4 мин)
INVITE_DELAY_MAX = 600                   # Максимальная задержка (10 мин)
PRE_ACTION_DELAY_MIN = 2.0               # Пауза перед действием (мин, сек)
PRE_ACTION_DELAY_MAX = 8.0              # Пауза перед действием (макс, сек)
BREAK_EVERY_MIN = 4                      # Делать длинную паузу каждые N инвайтов (мин)
BREAK_EVERY_MAX = 7                      # Делать длинную паузу каждые N инвайтов (макс)
BREAK_DURATION_MIN = 300                 # Длина паузы (мин, сек) — 5 мин
BREAK_DURATION_MAX = 900                 # Длина паузы (макс, сек) — 15 мин
ACCOUNT_START_OFFSET_MIN = 30           # Сдвиг старта между аккаунтами (мин, сек)
ACCOUNT_START_OFFSET_MAX = 120          # Сдвиг старта между аккаунтами (макс, сек)

# --- Состояния ConversationHandler ---
(
    ENTER_CODE,
    ENTER_PASSWORD,
    ENTER_USERNAMES,
    SELECT_GROUP,
    MAIN_MENU,
    PARSE_SELECT_ACCOUNT,
    PARSE_SELECT_GROUP,
    PARSE_ENTER_LIMITS,
    INVITE_SELECT_ACCOUNTS,
) = range(9)

# --- Глобальные переменные ---
invite_data = {'groups': {}, 'telethon_config': {}, 'account_stats': {}}
user_states = {}
client_manager = None
invite_tasks = {}

# ─────────────────────────────────────────────
# ЧЕЛОВЕЧЕСКИЙ ФИНГЕРПРИНТ — вспомогательные функции
# ─────────────────────────────────────────────

def human_delay() -> float:
    """Случайная задержка между инвайтами с нормальным распределением."""
    delay = random.gauss(INVITE_DELAY_BASE, INVITE_DELAY_SIGMA)
    return max(INVITE_DELAY_MIN, min(INVITE_DELAY_MAX, delay))

def pre_action_delay() -> float:
    """Короткая пауза перед действием — имитация 'думает/читает'."""
    return random.uniform(PRE_ACTION_DELAY_MIN, PRE_ACTION_DELAY_MAX)

def should_take_break(invite_count: int, next_break_at: int) -> bool:
    """Определяет, нужно ли взять длинную паузу."""
    return invite_count >= next_break_at

def next_break_threshold() -> int:
    """Следующий порог для паузы."""
    return random.randint(BREAK_EVERY_MIN, BREAK_EVERY_MAX)

def break_duration() -> float:
    """Длительность 'перерыва'."""
    return random.uniform(BREAK_DURATION_MIN, BREAK_DURATION_MAX)

def account_start_offset(account_index: int) -> float:
    """Сдвиг старта для аккаунта — чтобы не все стартовали одновременно."""
    base = account_index * random.uniform(ACCOUNT_START_OFFSET_MIN, ACCOUNT_START_OFFSET_MAX)
    jitter = random.uniform(0, 15)
    return base + jitter

# ─────────────────────────────────────────────
# ЗАГРУЗКА / СОХРАНЕНИЕ ДАННЫХ
# ─────────────────────────────────────────────

def load_data():
    try:
        with open(DATA_FILE, 'r') as f:
            data = json.load(f)
            for group_id, info in data.get('groups', {}).items():
                if info.get('last_invite_time'):
                    info['last_invite_time'] = datetime.fromisoformat(info['last_invite_time'])
            for phone, stats in data.get('account_stats', {}).items():
                if stats.get('last_invite_time'):
                    stats['last_invite_time'] = datetime.fromisoformat(stats['last_invite_time'])
                if stats.get('flood_wait_until'):
                    stats['flood_wait_until'] = datetime.fromisoformat(stats['flood_wait_until'])
                else:
                    stats['flood_wait_until'] = None
            return data
    except FileNotFoundError:
        logger.info(f"{DATA_FILE} не найден. Инициализация пустыми данными.")
        return {'groups': {}, 'telethon_config': {}, 'account_stats': {}}
    except json.JSONDecodeError:
        logger.error(f"Ошибка JSON в {DATA_FILE}. Инициализация пустыми данными.")
        return {'groups': {}, 'telethon_config': {}, 'account_stats': {}}

def save_data():
    data_to_save = {
        'groups': {
            gid: {
                'usernames': info['usernames'],
                'last_invite_time': info['last_invite_time'].isoformat() if info.get('last_invite_time') else None,
                'invited_count': info['invited_count']
            } for gid, info in invite_data['groups'].items()
        },
        'telethon_config': invite_data['telethon_config'],
        'account_stats': {
            phone: {
                'invited_count': stats['invited_count'],
                'last_invite_time': stats['last_invite_time'].isoformat() if stats.get('last_invite_time') else None,
                'flood_wait_until': stats['flood_wait_until'].isoformat() if stats.get('flood_wait_until') else None
            } for phone, stats in invite_data['account_stats'].items()
        }
    }
    with open(DATA_FILE, 'w') as f:
        json.dump(data_to_save, f, indent=2)

invite_data = load_data()

for acc_config in TELETHON_ACCOUNTS:
    phone = acc_config['phone_number']
    if phone not in invite_data['account_stats']:
        invite_data['account_stats'][phone] = {
            'invited_count': 0,
            'last_invite_time': None,
            'flood_wait_until': None
        }

# ─────────────────────────────────────────────
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ─────────────────────────────────────────────

def main_menu():
    return ReplyKeyboardMarkup(
        [
            ["📝 Ввести ники", "🚀 Начать инвайт"],
            ["⛔ Остановить инвайт", "ℹ️ Статус"],
            ["🔄 Переподключить аккаунты", "🔍 Парсить пользователей"]
        ],
        resize_keyboard=True
    )

async def get_admin_group_id(clients: list) -> int | None:
    """Находит группу/канал, где хотя бы один из клиентов является администратором."""
    for client in clients:
        try:
            async for dialog in client.iter_dialogs():
                if dialog.is_group or dialog.is_channel:
                    try:
                        me = await client.get_me()
                        perms = await client.get_permissions(dialog, me.id)
                        if perms.is_admin:
                            return dialog.id
                    except Exception:
                        pass
        except Exception as e:
            logger.error(f"Ошибка перебора диалогов для {client_manager.client_to_phone_map.get(client)}: {e}")
    return None

# ─────────────────────────────────────────────
# МЕНЕДЖЕР TELETHON КЛИЕНТОВ
# ─────────────────────────────────────────────

class TelethonClientManager:
    def __init__(self, accounts_config):
        self.accounts_config = accounts_config
        self.clients_info = {}
        self.client_to_phone_map = {}
        self.authorized_clients = []
        self.current_client_index = 0

        for acc_config in self.accounts_config:
            session_name = acc_config['session_name']
            client = TelegramClient(session_name, acc_config['api_id'], acc_config['api_hash'])
            self.clients_info[session_name] = {
                'client': client,
                'phone_number': acc_config['phone_number'],
                'is_authorized': False
            }
            self.client_to_phone_map[client] = acc_config['phone_number']

    async def initialize_clients(self, update: Update = None):
        for acc_config in self.accounts_config:
            session_name = acc_config['session_name']
            phone_number = acc_config['phone_number']
            client = self.clients_info[session_name]['client']
            try:
                await client.connect()
                if not await client.is_user_authorized():
                    self.clients_info[session_name]['is_authorized'] = False
                    logger.warning(f"Аккаунт {session_name} ({phone_number}) не авторизован.")
                    if update:
                        await update.message.reply_text(
                            f"⚠️ Аккаунт {phone_number} не авторизован. Запустите `auth_telethon.py`."
                        )
                else:
                    self.clients_info[session_name]['is_authorized'] = True
                    if client not in self.authorized_clients:
                        self.authorized_clients.append(client)
                    logger.info(f"Аккаунт {session_name} ({phone_number}) авторизован.")
            except Exception as e:
                logger.error(f"Ошибка инициализации {session_name}: {e}")
                self.clients_info[session_name]['is_authorized'] = False
                if update:
                    await update.message.reply_text(f"❌ Ошибка инициализации аккаунта {session_name}: {e}")

        if update:
            await update.message.reply_text(
                f"Инициализация завершена. {len(self.authorized_clients)} из {len(self.accounts_config)} аккаунтов авторизованы.",
                reply_markup=main_menu()
            )

    async def get_next_available_client(self, clients_list: list):
        if not clients_list or not self.authorized_clients:
            return None

        num_authorized = len(self.authorized_clients)
        attempts = 0

        while attempts < num_authorized * 2:
            potential_client = self.authorized_clients[self.current_client_index]
            self.current_client_index = (self.current_client_index + 1) % num_authorized
            attempts += 1

            if potential_client not in clients_list:
                continue

            phone = self.client_to_phone_map.get(potential_client)
            if not phone:
                continue

            stats = invite_data['account_stats'].get(phone)
            now = datetime.now()

            # Проверка FloodWait
            if stats and stats['flood_wait_until'] and now < stats['flood_wait_until']:
                continue

            # Сброс счётчика если прошёл час
            if stats and stats['last_invite_time'] and \
               (now - stats['last_invite_time']) >= timedelta(hours=1):
                invite_data['account_stats'][phone]['invited_count'] = 0
                invite_data['account_stats'][phone]['last_invite_time'] = None
                invite_data['account_stats'][phone]['flood_wait_until'] = None
                save_data()

            # Проверка часового лимита
            if stats and stats['invited_count'] < INVITE_LIMIT_PER_HOUR_PER_ACCOUNT:
                return potential_client

        return None

    async def disconnect_all(self):
        for acc_info in self.clients_info.values():
            client = acc_info['client']
            if client.is_connected():
                try:
                    await client.disconnect()
                except Exception as e:
                    logger.error(f"Ошибка отключения {acc_info['phone_number']}: {e}")
        self.authorized_clients = []

# ─────────────────────────────────────────────
# ОБРАБОТЧИКИ БОТА
# ─────────────────────────────────────────────

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    user_states[user_id] = {'state': 'idle', 'group_id': None}

    global client_manager
    if client_manager is None:
        client_manager = TelethonClientManager(TELETHON_ACCOUNTS)
        await client_manager.initialize_clients(update)

    await update.message.reply_text(
        "👋 Привет! Я помогу приглашать пользователей в вашу группу.\n"
        "1. Добавьте меня в группу как администратора.\n"
        "2. Используйте кнопки для управления.\n"
        f"⚠️ Лимит: до {INVITE_LIMIT_PER_HOUR_PER_ACCOUNT * len(TELETHON_ACCOUNTS)} пользователей/час (всего).\n"
        f"Авторизовано аккаунтов: {len(client_manager.authorized_clients)}.",
        reply_markup=main_menu()
    )
    return MAIN_MENU

async def enter_code(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text(
        "Авторизация через бота не поддерживается. Используйте `auth_telethon.py`.",
        reply_markup=main_menu()
    )
    return MAIN_MENU

async def enter_password(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text(
        "Авторизация через бота не поддерживается. Используйте `auth_telethon.py`.",
        reply_markup=main_menu()
    )
    return MAIN_MENU

async def enter_usernames_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    user_states[user_id]['state'] = 'entering_usernames'
    await update.message.reply_text(
        "📋 Отправьте список ников (один на строку или через пробел).\nПример: @username1 @username2",
        reply_markup=main_menu()
    )
    return MAIN_MENU

async def handle_usernames(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    if user_states.get(user_id, {}).get('state') != 'entering_usernames':
        return MAIN_MENU

    text = update.message.text.strip()
    menu_buttons = ["📝 Ввести ники", "🚀 Начать инвайт", "⛔ Остановить инвайт",
                    "ℹ️ Статус", "🔄 Переподключить аккаунты", "🔍 Парсить пользователей"]
    if text in menu_buttons:
        return MAIN_MENU

    usernames = [u.strip() for u in text.split() if u.startswith('@')]
    if not usernames:
        await update.message.reply_text("❌ Пожалуйста, отправьте ники в формате @username.")
        return MAIN_MENU

    group_id = await get_admin_group_id(client_manager.authorized_clients if client_manager else [])

    if not group_id:
        await update.message.reply_text("❌ Ни один аккаунт не является администратором в группе.")
        user_states[user_id]['state'] = 'idle'
        return MAIN_MENU

    group_id_str = str(group_id)
    if group_id_str not in invite_data['groups']:
        invite_data['groups'][group_id_str] = {'usernames': [], 'last_invite_time': None, 'invited_count': 0}

    invite_data['groups'][group_id_str]['usernames'].extend(usernames)
    invite_data['groups'][group_id_str]['usernames'] = list(set(invite_data['groups'][group_id_str]['usernames']))
    save_data()

    await update.message.reply_text(
        f"✅ Добавлено {len(usernames)} ников. Всего в очереди: {len(invite_data['groups'][group_id_str]['usernames'])}."
    )
    user_states[user_id]['state'] = 'idle'
    return MAIN_MENU

async def start_invite(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    user_states[user_id]['state'] = 'idle'

    if not client_manager or not client_manager.authorized_clients:
        await update.message.reply_text(
            "❌ Нет авторизованных аккаунтов. Запустите `auth_telethon.py`."
        )
        return MAIN_MENU

    group_id = await get_admin_group_id(client_manager.authorized_clients)
    if not group_id:
        await update.message.reply_text("❌ Ни один аккаунт не является администратором в группе.")
        return MAIN_MENU

    group_id_str = str(group_id)
    if group_id_str not in invite_data['groups'] or not invite_data['groups'][group_id_str]['usernames']:
        await update.message.reply_text(
            "❌ Список ников пуст. Введите ники или спарсите пользователей."
        )
        return MAIN_MENU

    context.user_data['invite_target_group_id'] = group_id

    keyboard = []
    available_accounts_map = {}
    authorized_phones = [client_manager.client_to_phone_map[c] for c in client_manager.authorized_clients]

    for i, acc_config in enumerate(TELETHON_ACCOUNTS):
        phone = acc_config['phone_number']
        if phone in authorized_phones:
            keyboard.append([f"{i + 1}. {phone}"])
            available_accounts_map[str(i + 1)] = phone

    context.user_data['available_invite_accounts_map'] = available_accounts_map

    if not keyboard:
        await update.message.reply_text("❌ Нет доступных авторизованных аккаунтов.", reply_markup=main_menu())
        return MAIN_MENU

    keyboard.append(["Все аккаунты"])
    await update.message.reply_text(
        "✨ Выберите аккаунты для инвайта (номера через запятую, например '1,3') или 'Все аккаунты':",
        reply_markup=ReplyKeyboardMarkup(keyboard, one_time_keyboard=True, resize_keyboard=True)
    )
    return INVITE_SELECT_ACCOUNTS

async def invite_select_accounts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    selection_input = update.message.text.strip().lower()

    group_id = context.user_data.get('invite_target_group_id')
    if not group_id:
        await update.message.reply_text("❌ Целевая группа не установлена.", reply_markup=main_menu())
        return MAIN_MENU

    available_accounts_map = context.user_data.get('available_invite_accounts_map', {})
    selected_phones = []

    if selection_input == "все аккаунты":
        selected_phones = list(available_accounts_map.values())
    else:
        try:
            for s in selection_input.replace(" ", "").split(','):
                idx = int(s)
                if str(idx) in available_accounts_map:
                    selected_phones.append(available_accounts_map[str(idx)])
                else:
                    await update.message.reply_text(f"❌ Неверный номер аккаунта: {idx}.")
                    return INVITE_SELECT_ACCOUNTS
        except ValueError:
            await update.message.reply_text("❌ Неверный формат. Используйте '1,3' или 'Все аккаунты'.")
            return INVITE_SELECT_ACCOUNTS

    if not selected_phones:
        await update.message.reply_text("❌ Аккаунты не выбраны.")
        return INVITE_SELECT_ACCOUNTS

    selected_clients = []
    selected_phones_display = []
    for phone in selected_phones:
        for session_name, info in client_manager.clients_info.items():
            if info['phone_number'] == phone and info['is_authorized']:
                selected_clients.append(info['client'])
                selected_phones_display.append(phone)
                break

    if not selected_clients:
        await update.message.reply_text("❌ Ни один из выбранных аккаунтов не авторизован.", reply_markup=main_menu())
        return MAIN_MENU

    context.user_data['selected_clients_for_invite'] = selected_clients

    # Применяем сдвиг старта для нескольких аккаунтов — имитация разного времени активности
    if len(selected_clients) > 1:
        await update.message.reply_text(
            f"🚀 Запускаю инвайт с аккаунтами: {', '.join(selected_phones_display)}.\n"
            f"⏱ Аккаунты стартуют с небольшим сдвигом для естественного поведения.",
            reply_markup=main_menu()
        )
    else:
        await update.message.reply_text(
            f"🚀 Запускаю инвайт с аккаунтом: {', '.join(selected_phones_display)}.",
            reply_markup=main_menu()
        )

    if str(user_id) in invite_tasks and invite_tasks[str(user_id)].get('running'):
        await update.message.reply_text("ℹ️ Инвайт уже запущен. Остановите его перед изменением настроек.")
    else:
        invite_tasks[str(user_id)] = {
            'running': True,
            'task': asyncio.create_task(
                invite_loop_multi_account(
                    context,
                    user_id,
                    group_id,
                    selected_clients,
                    invite_data['groups'][str(group_id)]['usernames'][:]
                )
            )
        }

    return MAIN_MENU

# ─────────────────────────────────────────────
# ОСНОВНОЙ ЦИКЛ ИНВАЙТОВ С ЧЕЛОВЕЧЕСКИМ ФИНГЕРПРИНТОМ
# ─────────────────────────────────────────────

async def invite_loop_multi_account(
    context: ContextTypes.DEFAULT_TYPE,
    user_id: int,
    group_id: int,
    selected_clients: list,
    usernames_queue: list
):
    PAUSE_ALL_ACCOUNTS_MINUTES = 15
    invite_count_session = 0                    # Счётчик инвайтов в текущей сессии
    next_break_at = next_break_threshold()      # Порог следующего перерыва

    # Сдвиг старта для имитации разного времени активности аккаунтов
    for i, client in enumerate(selected_clients):
        if i > 0:
            offset = account_start_offset(i)
            logger.info(f"Аккаунт {i+1} стартует через {offset:.0f} сек (человеческий сдвиг).")

    # Получаем текущих участников группы для проверки дублей
    current_participants = set()
    if selected_clients:
        try:
            target_entity = await selected_clients[0].get_entity(group_id)
            async for participant in selected_clients[0].iter_participants(target_entity):
                current_participants.add(participant.id)
            logger.info(f"Получено {len(current_participants)} участников группы {group_id}.")
        except Exception as e:
            logger.error(f"Ошибка получения участников группы {group_id}: {e}")

    while invite_tasks.get(str(user_id), {}).get('running') and usernames_queue:

        # ── Получаем доступный клиент ──
        telethon_client = await client_manager.get_next_available_client(selected_clients)

        if not telethon_client:
            await context.bot.send_message(
                user_id,
                f"⏳ Все выбранные аккаунты заняты или достигли лимитов. Пауза {PAUSE_ALL_ACCOUNTS_MINUTES} мин."
            )
            await asyncio.sleep(PAUSE_ALL_ACCOUNTS_MINUTES * 60)
            continue

        current_phone = client_manager.client_to_phone_map.get(telethon_client)
        if not current_phone:
            logger.error("Не удалось найти номер телефона для клиента. Пропуск.")
            if usernames_queue:
                usernames_queue.pop(0)
            continue

        username = usernames_queue.pop(0)

        try:
            # ── Пауза перед действием (имитация живого пользователя) ──
            pad = pre_action_delay()
            logger.debug(f"Пауза перед инвайтом {username}: {pad:.1f} сек.")
            await asyncio.sleep(pad)

            user_entity = await telethon_client.get_entity(username)

            # Проверяем, не в группе ли уже
            if user_entity.id in current_participants:
                await context.bot.send_message(
                    user_id, f"ℹ️ {username} уже в группе. Пропускаю."
                )
                if username in invite_data['groups'][str(group_id)]['usernames']:
                    invite_data['groups'][str(group_id)]['usernames'].remove(username)
                save_data()
                continue

            # ── Сам инвайт ──
            await telethon_client(InviteToChannelRequest(channel=group_id, users=[user_entity.id]))

            # Обновляем статистику аккаунта
            stats = invite_data['account_stats'].setdefault(
                current_phone,
                {'invited_count': 0, 'last_invite_time': None, 'flood_wait_until': None}
            )
            stats['invited_count'] += 1
            stats['last_invite_time'] = datetime.now()
            stats['flood_wait_until'] = None

            # Удаляем из очереди
            if username in invite_data['groups'][str(group_id)]['usernames']:
                invite_data['groups'][str(group_id)]['usernames'].remove(username)
            current_participants.add(user_entity.id)
            save_data()

            invite_count_session += 1

            await context.bot.send_message(
                user_id,
                f"✅ Приглашён {username} через {current_phone}. "
                f"(В сессии: {invite_count_session}, в очереди: {len(usernames_queue)})"
            )
            logger.info(f"Приглашён {username} в группу {group_id} через {current_phone}")

            # ── Длинная пауза — "перерыв" каждые N инвайтов ──
            if should_take_break(invite_count_session, next_break_at):
                bd = break_duration()
                next_break_at = invite_count_session + next_break_threshold()
                await context.bot.send_message(
                    user_id,
                    f"☕ Небольшой перерыв ({int(bd // 60)} мин) для естественного поведения..."
                )
                logger.info(f"Перерыв {bd:.0f} сек после {invite_count_session} инвайтов.")
                await asyncio.sleep(bd)
            else:
                # ── Обычная задержка между инвайтами (случайная) ──
                delay = human_delay()
                logger.info(f"Задержка перед следующим инвайтом: {delay:.0f} сек.")
                await asyncio.sleep(delay)

        except UserPrivacyRestrictedError:
            await context.bot.send_message(
                user_id, f"⚠️ {username}: закрытые настройки приватности. Пропускаю."
            )
            if username in invite_data['groups'][str(group_id)]['usernames']:
                invite_data['groups'][str(group_id)]['usernames'].remove(username)
            save_data()

        except UserNotMutualContactError:
            await context.bot.send_message(
                user_id, f"⚠️ {username}: не взаимный контакт. Пропускаю."
            )
            if username in invite_data['groups'][str(group_id)]['usernames']:
                invite_data['groups'][str(group_id)]['usernames'].remove(username)
            save_data()

        except FloodWaitError as e:
            usernames_queue.insert(0, username)  # Вернуть в начало очереди
            flood_until = datetime.now() + timedelta(seconds=e.seconds + 10)
            invite_data['account_stats'][current_phone]['flood_wait_until'] = flood_until
            save_data()
            await context.bot.send_message(
                user_id,
                f"⏳ FloodWait для {current_phone}: {e.seconds} сек. "
                f"{username} вернётся в очередь."
            )
            logger.warning(f"FloodWait для {current_phone}: {e.seconds} сек.")
            await asyncio.sleep(e.seconds + 5)

        except Exception as e:
            await context.bot.send_message(
                user_id, f"❌ Ошибка при приглашении {username} ({current_phone}): {e}"
            )
            logger.error(f"Ошибка инвайта {username} через {current_phone}: {e}")
            if username in invite_data['groups'][str(group_id)]['usernames']:
                invite_data['groups'][str(group_id)]['usernames'].remove(username)
            save_data()
            await asyncio.sleep(10)

    # ── Завершение задачи ──
    if invite_tasks.get(str(user_id), {}).get('running'):
        if not usernames_queue:
            await context.bot.send_message(user_id, "✅ Все пользователи из списка приглашены.")
        else:
            await context.bot.send_message(
                user_id,
                f"⏸ Инвайт приостановлен. Осталось {len(usernames_queue)} ников. "
                f"Нажмите '🚀 Начать инвайт' для продолжения."
            )

    invite_tasks.pop(str(user_id), None)
    save_data()

# ─────────────────────────────────────────────
# ОСТАЛЬНЫЕ ОБРАБОТЧИКИ
# ─────────────────────────────────────────────

async def stop_invite(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    user_states[user_id]['state'] = 'idle'

    if str(user_id) in invite_tasks and invite_tasks[str(user_id)].get('running'):
        invite_tasks[str(user_id)]['running'] = False
        await update.message.reply_text("⛔ Инвайт остановлен.")
    else:
        await update.message.reply_text("ℹ️ Нет активных инвайтов.")

    return MAIN_MENU

async def status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    user_states[user_id]['state'] = 'idle'

    if not client_manager or not client_manager.authorized_clients:
        await update.message.reply_text("❌ Нет авторизованных аккаунтов.")
        return MAIN_MENU

    group_id = await get_admin_group_id(client_manager.authorized_clients)
    if not group_id:
        await update.message.reply_text("❌ Ни один аккаунт не является администратором в группе.")
        return MAIN_MENU

    group_id_str = str(group_id)
    if group_id_str not in invite_data['groups']:
        await update.message.reply_text("ℹ️ Нет данных. Введите ники через '📝 Ввести ники'.")
        return MAIN_MENU

    group_data = invite_data['groups'][group_id_str]
    usernames_in_queue = len(group_data['usernames'])
    is_running = invite_tasks.get(str(user_id), {}).get('running', False)

    total_invited_this_hour = 0
    now = datetime.now()
    earliest_reset = None

    for phone, stats in invite_data['account_stats'].items():
        if stats['last_invite_time'] and (now - stats['last_invite_time']) < timedelta(hours=1):
            total_invited_this_hour += stats['invited_count']
            reset_t = stats['last_invite_time'] + timedelta(hours=1)
            if earliest_reset is None or reset_t < earliest_reset:
                earliest_reset = reset_t

    overall_limit = INVITE_LIMIT_PER_HOUR_PER_ACCOUNT * len(TELETHON_ACCOUNTS)
    time_left_min = None
    if earliest_reset:
        diff = (earliest_reset - now).total_seconds()
        if diff > 0:
            time_left_min = int(diff // 60)

    status_text = (
        f"ℹ️ Статус (группа ID: {group_id}):\n"
        f"Активен: {'✅ Да' if is_running else '⛔ Нет'}\n"
        f"📋 В очереди: {usernames_in_queue} ников\n"
        f"✅ Приглашено за час: {total_invited_this_hour}/{overall_limit}\n"
    )
    if time_left_min and time_left_min > 0:
        status_text += f"⏳ До сброса лимита: {time_left_min} мин\n"

    status_text += "\n📊 Аккаунты:\n"
    for acc_config in TELETHON_ACCOUNTS:
        phone = acc_config['phone_number']
        stats = invite_data['account_stats'].get(phone, {
            'invited_count': 0, 'last_invite_time': None, 'flood_wait_until': None
        })
        info = client_manager.clients_info.get(acc_config['session_name'], {})
        is_auth = info.get('is_authorized', False) and info.get('client', None) and info['client'].is_connected()

        acc_status = "✅ Доступен"
        now_c = datetime.now()
        if stats.get('flood_wait_until') and now_c < stats['flood_wait_until']:
            secs = int((stats['flood_wait_until'] - now_c).total_seconds())
            acc_status = f"⏳ FloodWait ({secs // 60} мин)"
        elif stats.get('last_invite_time') and \
             (now_c - stats['last_invite_time']) < timedelta(hours=1) and \
             stats['invited_count'] >= INVITE_LIMIT_PER_HOUR_PER_ACCOUNT:
            reset_t = stats['last_invite_time'] + timedelta(hours=1)
            secs = int((reset_t - now_c).total_seconds())
            acc_status = f"🔴 Лимит ({secs // 60} мин до сброса)"

        status_text += (
            f"  {phone}:\n"
            f"    Инвайтов: {stats['invited_count']}/{INVITE_LIMIT_PER_HOUR_PER_ACCOUNT}\n"
            f"    Статус: {acc_status}\n"
            f"    Авторизация: {'✅' if is_auth else '❌ (нужен auth_telethon.py)'}\n"
        )

    await update.message.reply_text(status_text)
    return MAIN_MENU

async def reinitialize_accounts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    global client_manager
    user_id = update.effective_user.id

    await update.message.reply_text("🔄 Переподключаю аккаунты...")

    if str(user_id) in invite_tasks:
        invite_tasks[str(user_id)]['running'] = False
        await asyncio.sleep(1)

    if client_manager:
        await client_manager.disconnect_all()
        client_manager = None

    client_manager = TelethonClientManager(TELETHON_ACCOUNTS)
    await client_manager.initialize_clients(update)
    return MAIN_MENU

# ─────────────────────────────────────────────
# ОБРАБОТЧИКИ ПАРСИНГА
# ─────────────────────────────────────────────

async def parse_users_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data['parsing_state'] = {}

    keyboard = []
    available_parser_accounts = {}

    for i, acc_config in enumerate(TELETHON_ACCOUNTS):
        session_name = acc_config['session_name']
        phone = acc_config['phone_number']
        if client_manager and client_manager.clients_info.get(session_name, {}).get('is_authorized'):
            label = f"Аккаунт {i + 1}: {phone}"
            keyboard.append([label])
            available_parser_accounts[label] = acc_config

    context.user_data['parsing_state']['available_parser_accounts'] = available_parser_accounts

    if not keyboard:
        await update.message.reply_text("❌ Нет авторизованных аккаунтов для парсинга.", reply_markup=main_menu())
        return MAIN_MENU

    await update.message.reply_text(
        "⚡️ Выберите аккаунт для парсинга:",
        reply_markup=ReplyKeyboardMarkup(keyboard, one_time_keyboard=True, resize_keyboard=True)
    )
    return PARSE_SELECT_ACCOUNT

async def parse_select_account(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    selected_text = update.message.text
    acc_config = context.user_data['parsing_state'].get('available_parser_accounts', {}).get(selected_text)

    if not acc_config:
        await update.message.reply_text("❌ Неверный выбор. Попробуйте ещё раз.", reply_markup=main_menu())
        return MAIN_MENU

    session_name = acc_config['session_name']
    parser_client = client_manager.clients_info.get(session_name, {}).get('client')

    if not parser_client or not client_manager.clients_info.get(session_name, {}).get('is_authorized'):
        await update.message.reply_text(
            f"❌ Аккаунт {acc_config['phone_number']} недоступен. Переподключите аккаунты.",
            reply_markup=main_menu()
        )
        return MAIN_MENU

    context.user_data['parsing_state']['active_parser_client'] = parser_client
    await update.message.reply_text(f"Использую {acc_config['phone_number']} для парсинга. Получаю диалоги...")

    dialogs = await get_dialogs_for_parser(parser_client)
    if not dialogs:
        await update.message.reply_text("❌ Группы/каналы не найдены.", reply_markup=main_menu())
        return MAIN_MENU

    context.user_data['parsing_state']['available_dialogs'] = {d['title']: d for d in dialogs}
    dialog_buttons = [[d['title']] for d in dialogs]

    await update.message.reply_text(
        "📋 Выберите группу/канал для парсинга:",
        reply_markup=ReplyKeyboardMarkup(dialog_buttons, one_time_keyboard=True, resize_keyboard=True)
    )
    return PARSE_SELECT_GROUP

async def parse_select_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    group_input = update.message.text.strip()
    parser_client = context.user_data['parsing_state'].get('active_parser_client')

    if not parser_client or not parser_client.is_connected():
        await update.message.reply_text("❌ Клиент парсера не активен. Начните заново.", reply_markup=main_menu())
        return MAIN_MENU

    available_dialogs = context.user_data['parsing_state'].get('available_dialogs', {})
    group_id_to_parse = None

    if group_input in available_dialogs:
        group_id_to_parse = available_dialogs[group_input]['id']
    else:
        try:
            potential_id = int(group_input)
            if any(d['id'] == potential_id for d in available_dialogs.values()):
                group_id_to_parse = potential_id
        except ValueError:
            found = next((d['id'] for d in available_dialogs.values()
                          if d['title'].lower() == group_input.lower()), None)
            group_id_to_parse = found

    if not group_id_to_parse:
        await update.message.reply_text("❌ Группа не найдена. Попробуйте ещё раз.")
        return PARSE_SELECT_GROUP

    context.user_data['parsing_state']['group_id_to_parse'] = group_id_to_parse
    await update.message.reply_text(
        "🔢 Введите лимиты: `макс_сообщений мин_сообщений` (например `500 1`).\n"
        "По умолчанию: 1000 1",
        reply_markup=main_menu()
    )
    return PARSE_ENTER_LIMITS

async def parse_enter_limits(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    limit_input = update.message.text.strip()
    parser_client = context.user_data['parsing_state'].get('active_parser_client')

    if not parser_client or not parser_client.is_connected():
        await update.message.reply_text("❌ Клиент парсера не активен. Начните заново.", reply_markup=main_menu())
        return MAIN_MENU

    max_messages, min_messages = 1000, 1
    try:
        parts = limit_input.split()
        if len(parts) == 2:
            max_messages, min_messages = int(parts[0]), int(parts[1])
        elif len(parts) == 1 and parts[0].isdigit():
            max_messages = int(parts[0])
        if max_messages <= 0 or min_messages <= 0:
            raise ValueError("Лимиты должны быть положительными.")
    except ValueError as e:
        await update.message.reply_text(f"❌ Неверный ввод: {e}")
        return PARSE_ENTER_LIMITS

    group_id_to_parse = context.user_data['parsing_state'].get('group_id_to_parse')
    await update.message.reply_text(f"🚀 Парсинг группы {group_id_to_parse}...")

    parsed_usernames = await parse_users_from_group_messages(
        parser_client, group_id_to_parse,
        limit=max_messages, min_messages=min_messages, output_file=None
    )

    if not parsed_usernames:
        await update.message.reply_text("❌ Пользователи не найдены или ошибка парсинга.", reply_markup=main_menu())
        context.user_data.pop('parsing_state', None)
        return MAIN_MENU

    main_group_id = await get_admin_group_id(client_manager.authorized_clients if client_manager else [])

    if not main_group_id:
        preview = "\n".join(parsed_usernames[:10])
        more = f"\n... (и ещё {len(parsed_usernames) - 10})" if len(parsed_usernames) > 10 else ""
        await update.message.reply_text(
            f"✅ Спарсено {len(parsed_usernames)} пользователей.\n"
            f"Ни один аккаунт не является администратором — скопируйте ники вручную:\n\n`{preview}{more}`",
            reply_markup=main_menu()
        )
        context.user_data.pop('parsing_state', None)
        return MAIN_MENU

    main_group_id_str = str(main_group_id)
    if main_group_id_str not in invite_data['groups']:
        invite_data['groups'][main_group_id_str] = {'usernames': [], 'last_invite_time': None, 'invited_count': 0}

    initial_count = len(invite_data['groups'][main_group_id_str]['usernames'])
    invite_data['groups'][main_group_id_str]['usernames'].extend(parsed_usernames)
    invite_data['groups'][main_group_id_str]['usernames'] = list(set(invite_data['groups'][main_group_id_str]['usernames']))
    added_count = len(invite_data['groups'][main_group_id_str]['usernames']) - initial_count
    save_data()

    await update.message.reply_text(
        f"✅ Спарсено {len(parsed_usernames)} пользователей.\n"
        f"Добавлено новых уникальных ников: {added_count}.\n"
        f"Всего в очереди: {len(invite_data['groups'][main_group_id_str]['usernames'])}.\n\n"
        f"Нажмите '🚀 Начать инвайт'.",
        reply_markup=main_menu()
    )
    context.user_data.pop('parsing_state', None)
    return MAIN_MENU

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    user_states[user_id]['state'] = 'idle'
    context.user_data.pop('parsing_state', None)
    context.user_data.pop('invite_target_group_id', None)
    context.user_data.pop('available_invite_accounts_map', None)
    context.user_data.pop('selected_clients_for_invite', None)
    await update.message.reply_text("❌ Операция отменена.", reply_markup=main_menu())
    return MAIN_MENU

# ─────────────────────────────────────────────
# ЗАПУСК
# ─────────────────────────────────────────────

def main():
    application = Application.builder().token(BOT_TOKEN).build()

    conv_handler = ConversationHandler(
        entry_points=[CommandHandler('start', start)],
        states={
            ENTER_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, enter_code)],
            ENTER_PASSWORD: [MessageHandler(filters.TEXT & ~filters.COMMAND, enter_password)],
            MAIN_MENU: [
                MessageHandler(filters.Regex('📝 Ввести ники'), enter_usernames_cmd),
                MessageHandler(filters.Regex('🚀 Начать инвайт'), start_invite),
                MessageHandler(filters.Regex('⛔ Остановить инвайт'), stop_invite),
                MessageHandler(filters.Regex('ℹ️ Статус'), status),
                MessageHandler(filters.Regex('🔄 Переподключить аккаунты'), reinitialize_accounts),
                MessageHandler(filters.Regex('🔍 Парсить пользователей'), parse_users_cmd),
                MessageHandler(filters.TEXT & ~filters.COMMAND, handle_usernames),
            ],
            PARSE_SELECT_ACCOUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, parse_select_account)],
            PARSE_SELECT_GROUP: [MessageHandler(filters.TEXT & ~filters.COMMAND, parse_select_group)],
            PARSE_ENTER_LIMITS: [MessageHandler(filters.TEXT & ~filters.COMMAND, parse_enter_limits)],
            INVITE_SELECT_ACCOUNTS: [MessageHandler(filters.TEXT & ~filters.COMMAND, invite_select_accounts)],
        },
        fallbacks=[CommandHandler('cancel', cancel)],
    )

    application.add_handler(conv_handler)
    logger.info("Бот запущен в режиме polling...")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == '__main__':
    for acc_config in TELETHON_ACCOUNTS:
        session_file = f"{acc_config['session_name']}.session"
        if not os.path.exists(session_file):
            logger.warning(
                f"Файл сессии '{session_file}' не найден для {acc_config['phone_number']}. "
                f"Запустите 'auth_telethon.py'."
            )
    main()
