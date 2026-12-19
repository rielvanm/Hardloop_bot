"""
Hardloopbot: houdt je hardlooptrainingen bij in PostgreSQL.

Starten:  python bot.py   (of via docker compose, zie README)
"""

import logging
import os
from pathlib import Path

from telegram import BotCommand, Update
from telegram.ext import Application, CommandHandler, ContextTypes

import hardlopen

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("hardloopbot")

SCHEMA = Path(__file__).with_name("schema.sql")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    ingesteld = os.environ.get("HARDLOPEN_CHAT_ID")
    if not ingesteld:
        await update.message.reply_text(
            f"Je chat-id is: {chat_id}\n\n"
            f"Zet deze regel in het bestand .env op de Pi:\n"
            f"HARDLOPEN_CHAT_ID={chat_id}\n\n"
            f"en herstart de bot.")
        return
    if str(chat_id) != ingesteld:
        return  # vreemden krijgen geen antwoord
    await update.message.reply_text("👟 Hardloopbot staat klaar!\n\n" + hardlopen.HULP,
                                    parse_mode="Markdown")


async def post_init(app: Application) -> None:
    await app.bot.set_my_commands([
        BotCommand("loop", "training vastleggen"),
        BotCommand("ochtend", "pijnscore ochtend erna (0-10)"),
        BotCommand("volgende", "advies en volgende stap kiezen"),
        BotCommand("stap", "zelf kiezen: /stap interval 3"),
        BotCommand("schema", "beide opbouwschema's"),
        BotCommand("vorige", "laatste trainingen"),
        BotCommand("loophulp", "uitleg en voorbeelden"),
    ])


def main() -> None:
    token = os.environ.get("TELEGRAM_TOKEN")
    if not token:
        raise SystemExit("TELEGRAM_TOKEN ontbreekt in .env")

    hardlopen.db_schema(str(SCHEMA))
    hardlopen.db_migreer()
    log.info("Database OK")

    app = Application.builder().token(token).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    if os.environ.get("HARDLOPEN_CHAT_ID"):
        hardlopen.registreer(app)
    else:
        log.warning("HARDLOPEN_CHAT_ID niet ingesteld: stuur /start naar de bot voor je chat-id")

    log.info("Hardloopbot gestart")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
