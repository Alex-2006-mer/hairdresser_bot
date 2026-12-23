from telebot import types

from bot_in import bot
from config.config import ADMINS
from database.database__init__ import ensure_client


@bot.message_handler(commands=["start"])
def cmd_start(m: types.Message):
    first_name = m.from_user.first_name
    if m.from_user.id in ADMINS:
        bot.send_message(
            m.chat.id,
            f"Здравствуйте {first_name},\nВы являетесь администратором!\n"
            "\n"
            "Откройте приложение через кнопку меню Telegram",
            reply_markup=types.ReplyKeyboardRemove(),
        )
    else:
        ensure_client(m.from_user)
        bot.send_message(
            m.chat.id,
            f"👋 Привет {first_name}! Добро пожаловать.\n"
            "\n"
            "Используй кнопку Меню для того чтобы\n"
            "1 записаться к парикмахеру\n"
            "2 посмотреть свои записи",
        )
