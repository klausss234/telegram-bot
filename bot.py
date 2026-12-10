import asyncio
import logging
import os
import random
import sqlite3
import time

from telegram import Update
from telegram.ext import (
    Application, CommandHandler, ContextTypes, MessageHandler, filters
)

TOKEN = os.environ["BOT_TOKEN"]
ADMIN_IDS = {int(x.strip()) for x in os.environ["ADMIN_IDS"].split(",") if x.strip()}
CHAT_ID = int(os.environ["CHAT_ID"])
DB_PATH = os.getenv("DB_PATH", "giveaway.sqlite3")
MIN_DELAY = int(os.getenv("MIN_DELAY_SECONDS", "3600"))
MAX_DELAY = int(os.getenv("MAX_DELAY_SECONDS", "86400"))

if MIN_DELAY < 60 or MAX_DELAY < MIN_DELAY:
    raise ValueError("Проверь MIN_DELAY_SECONDS и MAX_DELAY_SECONDS (минимум 60, максимум не меньше минимума).")

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("teddy-giveaway")


def db():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            next_draw REAL NOT NULL,
            prize TEXT NOT NULL
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS participants (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT NOT NULL,
            joined_at REAL NOT NULL
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS excluded (
            user_id INTEGER PRIMARY KEY
        )""")
        if con.execute("SELECT id FROM state WHERE id=1").fetchone() is None:
            due = time.time() + random.randint(MIN_DELAY, MAX_DELAY)
            con.execute(
                "INSERT INTO state(id, next_draw, prize) VALUES(1, ?, ?)",
                (due, "мишку"),
            )


def state():
    with db() as con:
        return con.execute("SELECT * FROM state WHERE id=1").fetchone()


def seconds_left():
    return max(0, int(state()["next_draw"] - time.time()))


def format_duration(seconds):
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days} дн.")
    if hours:
        parts.append(f"{hours} ч.")
    if minutes:
        parts.append(f"{minutes} мин.")
    if not parts:
        parts.append(f"{secs} сек.")
    return " ".join(parts)


def is_admin(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id in ADMIN_IDS)


def in_target_chat(update: Update) -> bool:
    return bool(update.effective_chat and update.effective_chat.id == CHAT_ID)


def remember_user(user):
    """Add an observed group member unless they explicitly opted out."""
    if not user or user.is_bot:
        return False
    with db() as con:
        opted_out = con.execute(
            "SELECT user_id FROM excluded WHERE user_id=?", (user.id,)
        ).fetchone()
        if opted_out:
            return False
        con.execute(
            """INSERT INTO participants(user_id, username, first_name, joined_at)
               VALUES(?, ?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                 username=excluded.username,
                 first_name=excluded.first_name""",
            (user.id, user.username, user.first_name or "Участник", time.time()),
        )
    return True


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Привет! Это бот автоматического розыгрыша мишки.\n"
        "Включи участие простым сообщением в группе — бот добавит тебя автоматически.\n"
        "/leave — отказаться от участия, /join — вернуться, /status — статус."
    )


async def register_group_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not in_target_chat(update):
        return
    user = update.effective_user
    if remember_user(user):
        log.info("Participant activity recorded: user_id=%s", user.id)


async def register_new_members(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not in_target_chat(update) or not update.effective_message:
        return
    added = 0
    for user in update.effective_message.new_chat_members or []:
        if remember_user(user):
            added += 1
    if added:
        log.info("Added %s newly joined member(s)", added)


async def join(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not in_target_chat(update):
        await update.message.reply_text("Эта команда работает в чате розыгрыша.")
        return
    user = update.effective_user
    if not user or user.is_bot:
        return
    with db() as con:
        con.execute("DELETE FROM excluded WHERE user_id=?", (user.id,))
    remember_user(user)
    await update.message.reply_text(f"{user.first_name}, ты снова участвуешь! 🍀")


async def leave(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not in_target_chat(update):
        await update.message.reply_text("Эта команда работает в чате розыгрыша.")
        return
    user = update.effective_user
    if not user:
        return
    with db() as con:
        con.execute("INSERT OR IGNORE INTO excluded(user_id) VALUES(?)", (user.id,))
        con.execute("DELETE FROM participants WHERE user_id=?", (user.id,))
    await update.message.reply_text("Ты исключён(а) из розыгрыша. Чтобы вернуться, напиши /join.")


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    with db() as con:
        count = con.execute("SELECT COUNT(*) AS n FROM participants").fetchone()["n"]
    await update.message.reply_text(
        f"До следующего розыгрыша: {format_duration(seconds_left())}\n"
        f"Сейчас зарегистрировано участников: {count}\n"
        "Участие включается автоматически после сообщения в группе."
    )


async def admin_only(update: Update) -> bool:
    if not is_admin(update):
        await update.message.reply_text("Эта команда доступна только администратору бота.")
        return False
    return True


async def admin_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await admin_only(update):
        await update.message.reply_text(
            f"До запуска рандомайзера: {format_duration(seconds_left())}"
        )


async def participants(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only(update):
        return
    with db() as con:
        rows = con.execute(
            "SELECT first_name, username FROM participants ORDER BY joined_at"
        ).fetchall()
    if not rows:
        await update.message.reply_text("Пока участников нет. Люди попадут в список после сообщения в группе.")
        return
    lines = [f"Участников: {len(rows)}"]
    for i, row in enumerate(rows, 1):
        name = row["first_name"]
        if row["username"]:
            name += f" (@{row['username']})"
        lines.append(f"{i}. {name}")
    # Telegram message limit is 4096 characters.
    text = "\n".join(lines)
    for start in range(0, len(text), 3900):
        await update.message.reply_text(text[start:start + 3900])


async def set_prize(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only(update):
        return
    prize = " ".join(context.args).strip()
    if not prize:
        await update.message.reply_text("Использование: /setprize название_приза")
        return
    with db() as con:
        con.execute("UPDATE state SET prize=? WHERE id=1", (prize,))
    await update.message.reply_text(f"Приз изменён: {prize}")


async def perform_draw(app: Application, forced=False):
    # Transaction prevents duplicate draws if scheduler and admin command overlap.
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        current = con.execute("SELECT * FROM state WHERE id=1").fetchone()
        if not forced and current["next_draw"] > time.time():
            con.commit()
            return False
        rows = con.execute(
            "SELECT user_id, first_name, username FROM participants"
        ).fetchall()
        prize = current["prize"]
        winner = random.choice(rows) if rows else None
        # Clear this round and schedule the next one before sending the announcement.
        due = time.time() + random.randint(MIN_DELAY, MAX_DELAY)
        con.execute("DELETE FROM participants")
        con.execute("UPDATE state SET next_draw=? WHERE id=1", (due,))
        con.commit()

    if winner is None:
        message = (
            f"🎁 Время розыгрыша «{prize}»!\n"
            "Сегодня участников не зарегистрировалось, победителя нет."
        )
    else:
        mention = (
            f"@{winner['username']}"
            if winner["username"]
            else winner["first_name"]
        )
        message = f"🎉 Победитель розыгрыша «{prize}» — {mention}!\nПоздравляем!"
    await app.bot.send_message(chat_id=CHAT_ID, text=message)
    return True


async def scheduler(app: Application):
    while True:
        try:
            if seconds_left() <= 0:
                await perform_draw(app)
        except Exception:
            log.exception("Ошибка во время розыгрыша")
        await asyncio.sleep(5)


async def post_init(app: Application):
    init_db()
    app.create_task(scheduler(app))


async def draw_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only(update):
        return
    await perform_draw(context.application, forced=True)
    await update.message.reply_text(
        "Розыгрыш запущен вручную. Следующее случайное время уже назначено."
    )


def main():
    app = Application.builder().token(TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("join", join))
    app.add_handler(CommandHandler("leave", leave))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("time", admin_time))
    app.add_handler(CommandHandler("participants", participants))
    app.add_handler(CommandHandler("setprize", set_prize))
    app.add_handler(CommandHandler("drawnow", draw_now))

    # New member service event + ordinary group messages.
    app.add_handler(MessageHandler(
        filters.ChatType.GROUPS & filters.StatusUpdate.NEW_CHAT_MEMBERS,
        register_new_members
    ))
    app.add_handler(MessageHandler(
        filters.ChatType.GROUPS & ~filters.COMMAND,
        register_group_message
    ))

    log.info("Bot is starting")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
