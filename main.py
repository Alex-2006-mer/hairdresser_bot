from __future__ import annotations

import logging
import threading

import handlers.default_handlers.start  # noqa: F401 (register handlers)
from background import reminder_and_cleanup_loop
from bot_in import bot
from database.database__init__ import initialize_database

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    initialize_database()
    threading.Thread(target=reminder_and_cleanup_loop, name="reminders", daemon=True).start()
    logging.info("Hair salon bot is running")
    bot.infinity_polling(timeout=60, long_polling_timeout=60)
