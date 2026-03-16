import os
import sqlite3
import random
import time
import asyncio
import logging
from datetime import datetime, timedelta

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ChatPermissions,
    ChatMemberUpdated
)
from telegram.constants import ChatMemberStatus, ParseMode
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ChatMemberHandler,
    ContextTypes,
    filters
)

# Enable detailed logging
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.DEBUG
)
logger = logging.getLogger(__name__)

TOKEN = os.getenv("BOT_TOKEN")

# ---------------- DATABASE ----------------
db = sqlite3.connect("bot.db", check_same_thread=False)
cursor = db.cursor()

# Users table
cursor.execute(
    "CREATE TABLE IF NOT EXISTS users("
    "chat_id INTEGER, "
    "user_id INTEGER, "
    "username TEXT, "
    "PRIMARY KEY (chat_id, user_id))"
)

# Filters table
cursor.execute(
    "CREATE TABLE IF NOT EXISTS filters(chat_id INTEGER, word TEXT, reply TEXT)"
)

# Welcome table (text, image, video)
cursor.execute(
    "CREATE TABLE IF NOT EXISTS welcome(chat_id INTEGER PRIMARY KEY, text TEXT, image TEXT, video TEXT)"
)

# Warnings table
cursor.execute(
    "CREATE TABLE IF NOT EXISTS warns("
    "chat_id INTEGER, "
    "user_id INTEGER, "
    "reason TEXT, "
    "timestamp INTEGER, "
    "warned_by INTEGER)"
)

# Invite links created by users (anyone)
cursor.execute(
    "CREATE TABLE IF NOT EXISTS invite_links("
    "chat_id INTEGER, "
    "inviter_id INTEGER, "
    "invite_link TEXT UNIQUE, "
    "created_at INTEGER)"
)

# Pending invites (users who joined but haven't verified yet)
cursor.execute(
    "CREATE TABLE IF NOT EXISTS pending_invites("
    "chat_id INTEGER, "
    "user_id INTEGER, "
    "invite_link TEXT, "
    "joined_at INTEGER, "
    "PRIMARY KEY (chat_id, user_id))"
)

# Verified users (all who passed CAPTCHA, with inviter_id = 0 for direct joins)
cursor.execute(
    "CREATE TABLE IF NOT EXISTS verified_users("
    "chat_id INTEGER, "
    "user_id INTEGER, "
    "inviter_id INTEGER, "
    "verified_at INTEGER, "
    "PRIMARY KEY (chat_id, user_id))"
)

db.commit()

# In‑memory CAPTCHA storage
captcha = {}

# ---------------- HELP TEXT ----------------

HELP_TEXT = """
🛡 Moderation *(Admins only)*  
/ban [reply/@username/ID] – Ban user  
/unban [reply/@username/ID] – Unban user  
/mute [reply/@username/ID] [minutes] – Mute user (default 10 min) – *Supergroup only*  
/unmute [reply/@username/ID] – Unmute user – *Supergroup only*  

⚠️ Warnings *(Admins only)*  
/warn [reply/@username/ID] <reason> – Warn a user (auto‑mute after 3 warns)  
/warns [reply/@username/ID] – Show warning history  

📢 Report *(Anyone)*  
/report – Reply to a message to report it. Admins get Ban/Mute buttons.  

🎉 Welcome *(Admins only)*  
/setwelcome <text> – Set welcome message (preserves existing image/video)  
/setwelcomeimage – Reply to an image to set as welcome image (preserves text/video)  
/setwelcomevideo – Reply to a video to set as welcome video (preserves text/image)  
/removewelcometext – Remove the welcome text only  
/removewelcomeimage – Remove the welcome image only  
/removewelcomevideo – Remove the welcome video only  

🚫 Filters *(Admins only)*  
/filter <word> <reply> – Add filter (case‑insensitive)  
/removefilter <word> – Remove filter  
/delfilters – Delete all filters  

👥 Tagging *(Admins only)*  
/tagall – Tag all members  

🔗 Invites *(Anyone can create)*  
/invite – Generate a new invite link (tracked for leaderboard)  
/leaderboard – Show verified members grouped by inviter *(Admins only)*  
/resetleaderboard – Clear the leaderboard *(Admins only)*  
/debuginvite – Show stored invite links and pending joins *(Admins only)*  
/testjoin – Simulate a join for testing *(Admins only)*  

⚙ Configure *(Admins only)*  
Use Configure button  

🛡 CAPTCHA  
New members must solve a simple math problem within 60 seconds, or they are kicked.  
*(Only the new member can solve it – others cannot.)*

🛠️ Test  
/testcaptcha – Trigger a test CAPTCHA for yourself (admin only)
"""

# ---------------- ADMIN CHECK ----------------

async def is_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    chat = update.effective_chat

    if chat.type == "private":
        return True

    try:
        admins = await context.bot.get_chat_administrators(chat.id)
        if user.id in [admin.user.id for admin in admins]:
            return True
    except Exception as e:
        logger.error(f"Error getting admins: {e}")

    await update.message.reply_text("❌ This command is only available to admins.")
    return False

# ---------------- START ----------------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type == "private":
        keyboard = [
            [InlineKeyboardButton(
                "Add Bot To Group",
                url=f"https://t.me/{context.bot.username}?startgroup=true"
            )],
            [InlineKeyboardButton("Help", callback_data="help")]
        ]
    else:
        keyboard = [
            [InlineKeyboardButton("Configure", callback_data="config")],
            [InlineKeyboardButton("Help", callback_data="help")]
        ]

    await update.message.reply_text(
        "Bot is running.",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

# ---------------- HELP BUTTON ----------------

async def help_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await query.message.reply_text(HELP_TEXT)

# ---------------- STORE USERS ----------------

async def store_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return
    user = update.effective_user
    chat = update.effective_chat
    try:
        cursor.execute(
            "INSERT OR REPLACE INTO users(chat_id, user_id, username) VALUES (?,?,?)",
            (chat.id, user.id, user.username)
        )
        db.commit()
        logger.debug(f"Stored user {user.id} ({user.username}) in chat {chat.id}")
    except Exception as e:
        logger.error(f"Error storing user: {e}")

# ---------------- TAGALL ----------------

async def tagall(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat = update.effective_chat.id
    cursor.execute(
        "SELECT DISTINCT user_id FROM users WHERE chat_id=?",
        (chat,)
    )
    members = cursor.fetchall()
    text = ""
    for m in members:
        text += f"[user](tg://user?id={m[0]}) "
    await update.message.reply_text(
        text,
        parse_mode="Markdown"
    )

# ---------------- HELPER: RESOLVE USERNAME ----------------

async def resolve_username(update: Update, context: ContextTypes.DEFAULT_TYPE, username: str):
    username = username.lstrip('@')
    chat_id = update.effective_chat.id

    cursor.execute(
        "SELECT user_id FROM users WHERE chat_id=? AND username=? COLLATE NOCASE",
        (chat_id, username)
    )
    row = cursor.fetchone()
    if row:
        logger.debug(f"Found user {row[0]} in database for @{username}")
        return row[0], None

    try:
        member = await context.bot.get_chat_member(chat_id, username)
        user_id = member.user.id
        cursor.execute(
            "INSERT OR REPLACE INTO users(chat_id, user_id, username) VALUES (?,?,?)",
            (chat_id, user_id, username)
        )
        db.commit()
        logger.debug(f"Found user {user_id} via get_chat_member for @{username}")
        return user_id, None
    except Exception as e:
        logger.warning(f"get_chat_member failed for @{username}: {e}")

    try:
        chat = await context.bot.get_chat(f"@{username}")
        user_id = chat.id
        cursor.execute(
            "INSERT OR REPLACE INTO users(chat_id, user_id, username) VALUES (?,?,?)",
            (chat_id, user_id, username)
        )
        db.commit()
        logger.debug(f"Found user {user_id} via get_chat for @{username}")
        return user_id, None
    except Exception as e:
        logger.warning(f"get_chat failed for @{username}: {e}")

    return None, f"User @{username} not found. They must be in the group."

# ---------------- HELPER: GET TARGET USER ----------------

async def get_target_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.reply_to_message:
        return update.message.reply_to_message.from_user.id, None

    if not context.args:
        return None, "No user specified. Reply to a message, provide a numeric ID, or use @username."

    arg = context.args[0]

    try:
        return int(arg), None
    except ValueError:
        if arg.startswith('@'):
            return await resolve_username(update, context, arg)
        else:
            return None, "Invalid user identifier. Use a numeric ID, @username, or reply to a message."

# ---------------- CHECK SUPERGROUP ----------------

async def require_supergroup(update: Update) -> bool:
    chat = update.effective_chat
    if chat.type != "supergroup":
        await update.message.reply_text(
            "This command only works in **supergroups**. Please convert this group to a supergroup (by adding more members or promoting it) and try again.",
            parse_mode="Markdown"
        )
        return False
    return True

# ---------------- BAN ----------------

async def ban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    user_id, error = await get_target_user(update, context)
    if error:
        await update.message.reply_text(error)
        return
    try:
        await context.bot.ban_chat_member(update.effective_chat.id, user_id)
        await update.message.reply_text("✅ User banned.")
    except Exception as e:
        await update.message.reply_text(f"❌ Failed to ban: {e}")
        logger.error(f"Ban error: {e}")

# ---------------- UNBAN ----------------

async def unban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    user_id, error = await get_target_user(update, context)
    if error:
        await update.message.reply_text(error)
        return
    try:
        await context.bot.unban_chat_member(update.effective_chat.id, user_id)
        await update.message.reply_text("✅ User unbanned.")
    except Exception as e:
        await update.message.reply_text(f"❌ Failed to unban: {e}")
        logger.error(f"Unban error: {e}")

# ---------------- MUTE ----------------

async def mute(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    if not await require_supergroup(update):
        return

    user_id, error = await get_target_user(update, context)
    if error:
        await update.message.reply_text(error)
        return

    minutes = 10
    if len(context.args) > 1:
        try:
            minutes = int(context.args[1])
        except ValueError:
            pass

    until = datetime.utcnow() + timedelta(minutes=minutes)
    try:
        await context.bot.restrict_chat_member(
            update.effective_chat.id,
            user_id,
            ChatPermissions(can_send_messages=False),
            until_date=until
        )
        await update.message.reply_text(f"✅ User muted for {minutes} minutes.")
    except Exception as e:
        await update.message.reply_text(f"❌ Failed to mute: {e}")
        logger.error(f"Mute error: {e}")

# ---------------- UNMUTE ----------------

async def unmute(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    if not await require_supergroup(update):
        return

    user_id, error = await get_target_user(update, context)
    if error:
        await update.message.reply_text(error)
        return

    try:
        await context.bot.restrict_chat_member(
            update.effective_chat.id,
            user_id,
            ChatPermissions(can_send_messages=True)
        )
        await update.message.reply_text("✅ User unmuted.")
    except Exception as e:
        await update.message.reply_text(f"❌ Failed to unmute: {e}")
        logger.error(f"Unmute error: {e}")

# ---------------- WARN ----------------

WARN_LIMIT = 3
MUTE_DURATION = 60

async def warn(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return

    user_id, error = await get_target_user(update, context)
    if error:
        await update.message.reply_text(error)
        return

    if len(context.args) < 2:
        reason = "No reason provided"
    else:
        reason = " ".join(context.args[1:])

    chat = update.effective_chat

    cursor.execute(
        "INSERT INTO warns (chat_id, user_id, reason, timestamp, warned_by) VALUES (?,?,?,?,?)",
        (chat.id, user_id, reason, int(time.time()), update.effective_user.id)
    )
    db.commit()

    cursor.execute(
        "SELECT COUNT(*) FROM warns WHERE chat_id=? AND user_id=?",
        (chat.id, user_id)
    )
    count = cursor.fetchone()[0]

    await update.message.reply_text(
        f"⚠️ User warned (warning #{count}/{WARN_LIMIT}).\nReason: {reason}"
    )

    if count >= WARN_LIMIT:
        if chat.type == "supergroup":
            until = datetime.utcnow() + timedelta(minutes=MUTE_DURATION)
            try:
                await context.bot.restrict_chat_member(
                    chat.id,
                    user_id,
                    ChatPermissions(can_send_messages=False),
                    until_date=until
                )
                await context.bot.send_message(
                    chat.id,
                    f"User has reached {WARN_LIMIT} warnings. Automatically muted for {MUTE_DURATION} minutes."
                )
            except Exception as e:
                await context.bot.send_message(chat.id, f"Failed to auto-mute: {e}")
                logger.error(f"Auto-mute error: {e}")
        else:
            await context.bot.send_message(
                chat.id,
                f"User has reached {WARN_LIMIT} warnings, but auto‑mute is only available in supergroups."
            )

# ---------------- WARNS (show warnings) ----------------

async def warns(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return

    user_id, error = await get_target_user(update, context)
    if error:
        await update.message.reply_text(error)
        return

    chat = update.effective_chat

    cursor.execute(
        "SELECT reason, timestamp, warned_by FROM warns WHERE chat_id=? AND user_id=? ORDER BY timestamp DESC",
        (chat.id, user_id)
    )
    rows = cursor.fetchall()

    if not rows:
        await update.message.reply_text("No warnings for this user.")
        return

    cursor.execute(
        "SELECT username FROM users WHERE chat_id=? AND user_id=?",
        (chat.id, user_id)
    )
    user_row = cursor.fetchone()
    username = user_row[0] if user_row else "Unknown"

    text = f"⚠️ **Warnings for {username}** (total {len(rows)}):\n\n"
    for i, (reason, ts, warned_by) in enumerate(rows, 1):
        date = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
        text += f"{i}. {reason} – {date} (by {warned_by})\n"

    await update.message.reply_text(text, parse_mode="Markdown")

# ---------------- NEW REPORT COMMAND (inline buttons) ----------------

async def report(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Report a message. Admins get Ban/Mute buttons."""
    if not update.message.reply_to_message:
        await update.message.reply_text("Please reply to the message you want to report.")
        return

    reported_msg = update.message.reply_to_message
    reporter = update.effective_user
    chat = update.effective_chat
    reported_user = reported_msg.from_user

    # Build buttons for admins
    keyboard = [
        [
            InlineKeyboardButton("🚫 Ban", callback_data=f"report_ban_{reported_user.id}"),
            InlineKeyboardButton("🔇 Mute", callback_data=f"report_mute_{reported_user.id}")
        ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    # Send report message
    await update.message.reply_text(
        f"📢 Report from {reporter.mention_html()}:\n\n"
        f"Reported message by {reported_user.mention_html()}:\n"
        f"{reported_msg.text or '[non‑text message]'}",
        reply_markup=reply_markup,
        parse_mode=ParseMode.HTML
    )

# ---------------- REPORT CALLBACK HANDLER (Ban/Mute buttons) ----------------

async def report_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    # Check if user is admin
    user = query.from_user
    chat = query.message.chat
    try:
        admins = await context.bot.get_chat_administrators(chat.id)
        if user.id not in [admin.user.id for admin in admins]:
            await query.answer("❌ Only admins can use these buttons.", show_alert=True)
            return
    except Exception as e:
        logger.error(f"Error checking admin: {e}")
        await query.answer("❌ Failed to verify admin status.", show_alert=True)
        return

    data = query.data.split("_")
    action = data[1]  # ban or mute
    target_user_id = int(data[2])

    try:
        if action == "ban":
            await context.bot.ban_chat_member(chat.id, target_user_id)
            await query.edit_message_text(
                f"✅ User banned by {user.mention_html()}.",
                parse_mode=ParseMode.HTML
            )
        elif action == "mute":
            # Default mute duration 10 minutes
            until = datetime.utcnow() + timedelta(minutes=10)
            await context.bot.restrict_chat_member(
                chat.id,
                target_user_id,
                ChatPermissions(can_send_messages=False),
                until_date=until
            )
            await query.edit_message_text(
                f"🔇 User muted for 10 minutes by {user.mention_html()}.",
                parse_mode=ParseMode.HTML
            )
    except Exception as e:
        logger.error(f"Failed to {action} user {target_user_id}: {e}")
        await query.edit_message_text(f"❌ Failed to {action} user.")

# ---------------- FILTER ADD (case‑insensitive) ----------------

async def filter_add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /filter <word> <reply>")
        return
    chat = update.effective_chat.id
    word = context.args[0].lower()
    reply = " ".join(context.args[1:])
    cursor.execute(
        "INSERT INTO filters VALUES(?,?,?)",
        (chat, word, reply)
    )
    db.commit()
    await update.message.reply_text(f"✅ Filter added for word: {word}")

# ---------------- FILTER CHECK ----------------

async def filter_check(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return
    chat = update.effective_chat.id
    text = update.message.text.lower()
    cursor.execute(
        "SELECT word,reply FROM filters WHERE chat_id=?",
        (chat,)
    )
    rows = cursor.fetchall()
    for word, reply in rows:
        if word in text:
            await update.message.reply_text(reply)

# ---------------- SET WELCOME (text only, preserves others) ----------------

async def set_welcome(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    if not context.args:
        await update.message.reply_text("Usage: /setwelcome <welcome text>")
        return
    text = " ".join(context.args)
    chat_id = update.effective_chat.id

    cursor.execute("SELECT 1 FROM welcome WHERE chat_id=?", (chat_id,))
    if cursor.fetchone():
        cursor.execute("UPDATE welcome SET text=? WHERE chat_id=?", (text, chat_id))
    else:
        cursor.execute("INSERT INTO welcome (chat_id, text) VALUES (?,?)", (chat_id, text))
    db.commit()
    await update.message.reply_text("✅ Welcome message saved. (Image/video unchanged)")

# ---------------- SET WELCOME IMAGE (preserves text/video) ----------------

async def set_welcome_image(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    if not update.message.reply_to_message:
        await update.message.reply_text("Please reply to an image.")
        return
    photo = update.message.reply_to_message.photo
    if not photo:
        await update.message.reply_text("That's not an image. Reply to a photo.")
        return
    file_id = photo[-1].file_id
    chat_id = update.effective_chat.id

    cursor.execute("SELECT 1 FROM welcome WHERE chat_id=?", (chat_id,))
    if cursor.fetchone():
        cursor.execute("UPDATE welcome SET image=? WHERE chat_id=?", (file_id, chat_id))
    else:
        cursor.execute("INSERT INTO welcome (chat_id, image) VALUES (?,?)", (chat_id, file_id))
    db.commit()
    await update.message.reply_text("✅ Welcome image saved. (Text/video unchanged)")

# ---------------- SET WELCOME VIDEO (preserves text/image) ----------------

async def set_welcome_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    if not update.message.reply_to_message:
        await update.message.reply_text("Please reply to a video.")
        return
    video = update.message.reply_to_message.video
    if not video:
        await update.message.reply_text("That's not a video. Reply to a video.")
        return
    file_id = video.file_id
    chat_id = update.effective_chat.id

    cursor.execute("SELECT 1 FROM welcome WHERE chat_id=?", (chat_id,))
    if cursor.fetchone():
        cursor.execute("UPDATE welcome SET video=? WHERE chat_id=?", (file_id, chat_id))
    else:
        cursor.execute("INSERT INTO welcome (chat_id, video) VALUES (?,?)", (chat_id, file_id))
    db.commit()
    await update.message.reply_text("✅ Welcome video saved. (Text/image unchanged)")

# ---------------- REMOVE WELCOME TEXT ----------------

async def remove_welcome_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat_id = update.effective_chat.id
    cursor.execute("UPDATE welcome SET text = NULL WHERE chat_id=?", (chat_id,))
    db.commit()
    await update.message.reply_text("✅ Welcome text removed. (Image/video unchanged)")

# ---------------- REMOVE WELCOME IMAGE ----------------

async def remove_welcome_image(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat_id = update.effective_chat.id
    cursor.execute("UPDATE welcome SET image = NULL WHERE chat_id=?", (chat_id,))
    db.commit()
    await update.message.reply_text("✅ Welcome image removed. (Text/video unchanged)")

# ---------------- REMOVE WELCOME VIDEO ----------------

async def remove_welcome_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat_id = update.effective_chat.id
    cursor.execute("UPDATE welcome SET video = NULL WHERE chat_id=?", (chat_id,))
    db.commit()
    await update.message.reply_text("✅ Welcome video removed. (Text/image unchanged)")

# ---------------- SEND WELCOME (after CAPTCHA) ----------------

async def send_welcome(chat_id: int, user_id: int, context: ContextTypes.DEFAULT_TYPE):
    """Send welcome message to the group for the verified user."""
    cursor.execute(
        "SELECT text, image, video FROM welcome WHERE chat_id=?",
        (chat_id,)
    )
    row = cursor.fetchone()
    if not row or (not row[0] and not row[1] and not row[2]):
        return  # no welcome set

    text, image, video = row
    # Get user mention
    try:
        user = await context.bot.get_chat_member(chat_id, user_id)
        mention = user.user.mention_html()
    except:
        mention = f"<a href='tg://user?id={user_id}'>User</a>"

    if video:
        # Send video with optional caption
        caption = text.format(user=mention) if text else mention
        await context.bot.send_video(
            chat_id=chat_id,
            video=video,
            caption=caption,
            parse_mode=ParseMode.HTML
        )
    elif image:
        # Send photo with optional caption
        caption = text.format(user=mention) if text else mention
        await context.bot.send_photo(
            chat_id=chat_id,
            photo=image,
            caption=caption,
            parse_mode=ParseMode.HTML
        )
    elif text:
        # Send text only
        await context.bot.send_message(
            chat_id=chat_id,
            text=text.format(user=mention),
            parse_mode=ParseMode.HTML
        )

# ---------------- INVITE COMMAND ----------------

async def invite(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Generate a unique invite link and store it for leaderboard tracking."""
    chat = update.effective_chat
    user = update.effective_user

    try:
        link = await context.bot.create_chat_invite_link(
            chat_id=chat.id,
            name=f"user_{user.id}_{int(time.time())}"
        )
        invite_url = link.invite_link
    except Exception as e:
        logger.error(f"Invite creation failed: {e}")
        await update.message.reply_text("❌ Failed to create invite link.")
        return

    cursor.execute(
        "INSERT INTO invite_links (chat_id, inviter_id, invite_link, created_at) VALUES (?,?,?,?)",
        (chat.id, user.id, invite_url, int(time.time()))
    )
    db.commit()

    await update.message.reply_text(
        f"✅ Invite link created:\n{invite_url}\n\nAnyone joining with this link will count toward your invites."
    )

# ---------------- LEADERBOARD (Admin only) ----------------

async def leaderboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show all verified members grouped by inviter (including direct joins)."""
    if not await is_admin(update, context):
        return
    chat = update.effective_chat

    cursor.execute(
        "SELECT inviter_id, COUNT(*) FROM verified_users WHERE chat_id=? GROUP BY inviter_id ORDER BY COUNT(*) DESC",
        (chat.id,)
    )
    rows = cursor.fetchall()

    if not rows:
        await update.message.reply_text("📊 No verified members yet.")
        return

    text = "📊 **Leaderboard (verified members)**\n\n"
    for inviter_id, count in rows:
        if inviter_id == 0:
            name = "Direct Joins"
        else:
            cursor.execute(
                "SELECT username FROM users WHERE chat_id=? AND user_id=?",
                (chat.id, inviter_id)
            )
            user_row = cursor.fetchone()
            if user_row and user_row[0]:
                name = f"@{user_row[0]}"
            else:
                name = f"`{inviter_id}`"
        text += f"{name}: **{count}**\n"

    await update.message.reply_text(text, parse_mode="Markdown")

# ---------------- RESET LEADERBOARD (Admin only) ----------------

async def reset_leaderboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Clear all verified users (admin only)."""
    if not await is_admin(update, context):
        return
    chat = update.effective_chat

    cursor.execute("DELETE FROM verified_users WHERE chat_id=?", (chat.id,))
    cursor.execute("DELETE FROM pending_invites WHERE chat_id=?", (chat.id,))
    db.commit()

    await update.message.reply_text("✅ Leaderboard reset. All verified records have been cleared.")

# ---------------- DEBUG INVITE (Admin only) ----------------

async def debug_invite(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show all stored invite links and pending invites for this chat."""
    if not await is_admin(update, context):
        return
    chat = update.effective_chat

    text = "🔍 **Debug Invite Info**\n\n"
    
    cursor.execute(
        "SELECT inviter_id, invite_link, created_at FROM invite_links WHERE chat_id=? ORDER BY created_at DESC",
        (chat.id,)
    )
    links = cursor.fetchall()
    if links:
        text += "**Stored Invite Links:**\n"
        for inviter_id, link, ts in links:
            date = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
            cursor.execute(
                "SELECT username FROM users WHERE chat_id=? AND user_id=?",
                (chat.id, inviter_id)
            )
            user_row = cursor.fetchone()
            if user_row and user_row[0]:
                inviter = f"@{user_row[0]}"
            else:
                inviter = f"`{inviter_id}`"
            text += f"• {link}\n  (by {inviter} at {date})\n"
    else:
        text += "No invite links created in this chat.\n"

    cursor.execute(
        "SELECT user_id, invite_link, joined_at FROM pending_invites WHERE chat_id=? ORDER BY joined_at DESC",
        (chat.id,)
    )
    pending = cursor.fetchall()
    if pending:
        text += "\n**Pending Invites (joined but not verified):**\n"
        for user_id, link, ts in pending:
            date = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
            text += f"• User `{user_id}` joined via {link} at {date}\n"
    else:
        text += "\nNo pending invites.\n"

    await update.message.reply_text(text, parse_mode="Markdown")

# ---------------- TEST JOIN (Admin only) ----------------

async def test_join(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Simulate a join for testing (admin only)."""
    if not await is_admin(update, context):
        return
    if not context.args:
        await update.message.reply_text("Usage: /testjoin <invite_link>")
        return
    invite_link = context.args[0]
    chat = update.effective_chat
    user = update.effective_user
    joined_at = int(time.time())

    logger.info(f"🧪 TEST JOIN: Simulating join for user {user.id} via {invite_link}")
    cursor.execute(
        "INSERT OR REPLACE INTO pending_invites (chat_id, user_id, invite_link, joined_at) VALUES (?,?,?,?)",
        (chat.id, user.id, invite_link, joined_at)
    )
    db.commit()
    await update.message.reply_text("✅ Test join recorded. Now solve a CAPTCHA to see if attribution works.")

# ---------------- TRACK JOIN ----------------

async def track_join(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.chat_member:
        return
    cmu = update.chat_member
    old_status = cmu.old_chat_member.status
    new_status = cmu.new_chat_member.status

    if old_status in [ChatMemberStatus.LEFT, ChatMemberStatus.KICKED] and new_status == ChatMemberStatus.MEMBER:
        user = cmu.new_chat_member.user
        chat = cmu.chat
        invite_link = cmu.invite_link.invite_link if cmu.invite_link else None
        joined_at = int(time.time())

        logger.info(f"JOIN DETECTED user={user.id} invite={invite_link}")

        cursor.execute(
            "INSERT OR REPLACE INTO pending_invites (chat_id, user_id, invite_link, joined_at) VALUES (?,?,?,?)",
            (chat.id, user.id, invite_link, joined_at)
        )
        db.commit()

# ---------------- ADD VERIFIED USER ----------------

def add_verified_user(chat_id: int, user_id: int):
    cursor.execute(
        "SELECT invite_link FROM pending_invites WHERE chat_id=? AND user_id=?",
        (chat_id, user_id)
    )
    row = cursor.fetchone()
    inviter_id = 0
    if row and row[0]:
        invite_link = row[0]
        cursor.execute(
            "SELECT inviter_id FROM invite_links WHERE invite_link=?",
            (invite_link,)
        )
        inviter = cursor.fetchone()
        if inviter:
            inviter_id = inviter[0]

    cursor.execute(
        "DELETE FROM pending_invites WHERE chat_id=? AND user_id=?",
        (chat_id, user_id)
    )
    cursor.execute(
        "INSERT OR REPLACE INTO verified_users (chat_id, user_id, inviter_id, verified_at) VALUES (?,?,?,?)",
        (chat_id, user_id, inviter_id, int(time.time()))
    )
    db.commit()

# ---------------- TEST CAPTCHA ----------------

async def test_captcha(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    user = update.effective_user
    chat = update.effective_chat

    a = random.randint(1, 9)
    b = random.randint(1, 9)
    answer = a + b
    options = [answer, answer+1, answer-1]
    random.shuffle(options)
    buttons = [
        [
            InlineKeyboardButton(str(options[0]), callback_data=f"cap_{user.id}_{options[0]}"),
            InlineKeyboardButton(str(options[1]), callback_data=f"cap_{user.id}_{options[1]}"),
            InlineKeyboardButton(str(options[2]), callback_data=f"cap_{user.id}_{options[2]}")
        ]
    ]

    try:
        await context.bot.restrict_chat_member(
            chat.id,
            user.id,
            ChatPermissions(can_send_messages=False)
        )
    except Exception as e:
        await update.message.reply_text(f"❌ Failed to restrict: {e}")
        return

    try:
        msg = await context.bot.send_message(
            chat.id,
            f"{user.first_name} (test CAPTCHA), solve {a}+{b} (60 seconds):",
            reply_markup=InlineKeyboardMarkup(buttons)
        )
    except Exception as e:
        await update.message.reply_text(f"❌ Failed to send CAPTCHA: {e}")
        return

    task = asyncio.create_task(captcha_timeout(chat.id, user.id, context))
    captcha[user.id] = {
        'answer': answer,
        'chat_id': chat.id,
        'task': task,
        'message_id': msg.message_id
    }
    await update.message.reply_text("✅ Test CAPTCHA sent. Please solve it within 60 seconds.")

# ---------------- CAPTCHA TIMEOUT ----------------

async def captcha_timeout(chat_id: int, user_id: int, context: ContextTypes.DEFAULT_TYPE):
    await asyncio.sleep(60)
    if user_id in captcha:
        try:
            await context.bot.ban_chat_member(chat_id, user_id)
            await context.bot.unban_chat_member(chat_id, user_id)
            await context.bot.send_message(chat_id, f"User {user_id} was kicked for CAPTCHA timeout.")
            logger.info(f"Kicked user {user_id} for CAPTCHA timeout")
        except Exception as e:
            logger.error(f"Failed to kick user {user_id} for CAPTCHA timeout: {e}")
        finally:
            captcha.pop(user_id, None)
            cursor.execute("DELETE FROM pending_invites WHERE chat_id=? AND user_id=?", (chat_id, user_id))
            db.commit()

# ---------------- NEW MEMBER CAPTCHA ----------------

async def new_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    logger.debug("new_member handler triggered")
    chat = update.effective_chat
    if not update.message.new_chat_members:
        logger.debug("No new_chat_members in message")
        return

    try:
        bot_member = await context.bot.get_chat_member(chat.id, context.bot.id)
        if not bot_member.can_restrict_members:
            logger.warning(f"Bot lacks permission to restrict members in {chat.id}")
            await context.bot.send_message(chat.id, "⚠️ Please grant me **Restrict Members** permission to enable CAPTCHA.")
            return
    except Exception as e:
        logger.error(f"Failed to get bot member info: {e}")
        return

    for user in update.message.new_chat_members:
        if user.id == context.bot.id:
            logger.debug("Bot joined, ignoring")
            continue

        logger.info(f"New member detected: {user.id} ({user.username})")

        try:
            cursor.execute(
                "INSERT OR REPLACE INTO users(chat_id, user_id, username) VALUES (?,?,?)",
                (chat.id, user.id, user.username)
            )
            db.commit()
            logger.debug(f"Stored new member {user.id} in database")
        except Exception as e:
            logger.error(f"Failed to store user {user.id}: {e}")

        a = random.randint(1, 9)
        b = random.randint(1, 9)
        answer = a + b
        options = [answer, answer+1, answer-1]
        random.shuffle(options)
        buttons = [
            [
                InlineKeyboardButton(str(options[0]), callback_data=f"cap_{user.id}_{options[0]}"),
                InlineKeyboardButton(str(options[1]), callback_data=f"cap_{user.id}_{options[1]}"),
                InlineKeyboardButton(str(options[2]), callback_data=f"cap_{user.id}_{options[2]}")
            ]
        ]

        try:
            await context.bot.restrict_chat_member(
                chat.id,
                user.id,
                ChatPermissions(can_send_messages=False)
            )
            logger.debug(f"Muted user {user.id}")
        except Exception as e:
            logger.error(f"Failed to restrict new member {user.id}: {e}")
            await context.bot.send_message(chat.id, f"❌ Could not restrict {user.first_name}. Make sure I'm admin.")
            continue

        try:
            msg = await context.bot.send_message(
                chat.id,
                f"{user.first_name}, solve {a}+{b} to prove you're human (60 seconds):",
                reply_markup=InlineKeyboardMarkup(buttons)
            )
            logger.info(f"CAPTCHA sent to {user.id} in chat {chat.id}")
        except Exception as e:
            logger.error(f"Failed to send CAPTCHA to {chat.id}: {e}")
            continue

        task = asyncio.create_task(captcha_timeout(chat.id, user.id, context))
        captcha[user.id] = {
            'answer': answer,
            'chat_id': chat.id,
            'task': task,
            'message_id': msg.message_id
        }
        logger.debug(f"CAPTCHA stored for {user.id}, timeout task started")

# ---------------- CAPTCHA BUTTON HANDLER ----------------

async def captcha_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data.split("_")
    uid = int(data[1])
    ans = int(data[2])

    if query.from_user.id != uid:
        await query.answer("❌ This CAPTCHA is not for you!", show_alert=True)
        logger.warning(f"User {query.from_user.id} tried to solve CAPTCHA for user {uid}")
        return

    user_data = captcha.get(uid)
    if not user_data:
        await query.edit_message_text("⏰ This CAPTCHA has expired or already been solved.")
        return

    if user_data['answer'] == ans:
        try:
            await context.bot.restrict_chat_member(
                user_data['chat_id'],
                uid,
                ChatPermissions(can_send_messages=True)
            )
            await query.edit_message_text("✅ Verification successful! You can now speak.")
            user_data['task'].cancel()
            captcha.pop(uid, None)

            # Record verified user
            add_verified_user(user_data['chat_id'], uid)

            # Send welcome message
            await send_welcome(user_data['chat_id'], uid, context)

            logger.info(f"User {uid} solved CAPTCHA correctly and added to verified_users")
        except Exception as e:
            logger.error(f"Failed to unrestrict user {uid}: {e}")
            await query.edit_message_text("❌ Verification failed due to bot permissions.")
    else:
        await query.answer("❌ Wrong answer, try again!", show_alert=True)

# ---------------- CONFIG PANEL ----------------

async def configure(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        await update.callback_query.answer("Only admins can configure the bot.", show_alert=True)
        return

    query = update.callback_query
    await query.answer()
    keyboard = [
        [InlineKeyboardButton("Welcome", callback_data="w")],
        [InlineKeyboardButton("Filters", callback_data="f")],
        [InlineKeyboardButton("Protection", callback_data="p")],
        [InlineKeyboardButton("Back", callback_data="back")]
    ]
    await query.edit_message_text(
        "Configure settings",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

# ---------------- MAIN ----------------

def main():
    app = ApplicationBuilder().token(TOKEN).build()

    # Command handlers
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("ban", ban))
    app.add_handler(CommandHandler("unban", unban))
    app.add_handler(CommandHandler("mute", mute))
    app.add_handler(CommandHandler("unmute", unmute))
    app.add_handler(CommandHandler("warn", warn))
    app.add_handler(CommandHandler("warns", warns))
    app.add_handler(CommandHandler("report", report))  # Updated report command
    app.add_handler(CommandHandler("tagall", tagall))
    app.add_handler(CommandHandler("filter", filter_add))
    app.add_handler(CommandHandler("setwelcome", set_welcome))
    app.add_handler(CommandHandler("setwelcomeimage", set_welcome_image))
    app.add_handler(CommandHandler("setwelcomevideo", set_welcome_video))
    app.add_handler(CommandHandler("removewelcometext", remove_welcome_text))
    app.add_handler(CommandHandler("removewelcomeimage", remove_welcome_image))
    app.add_handler(CommandHandler("removewelcomevideo", remove_welcome_video))
    app.add_handler(CommandHandler("testcaptcha", test_captcha))
    app.add_handler(CommandHandler("invite", invite))
    app.add_handler(CommandHandler("leaderboard", leaderboard))
    app.add_handler(CommandHandler("resetleaderboard", reset_leaderboard))
    app.add_handler(CommandHandler("debuginvite", debug_invite))
    app.add_handler(CommandHandler("testjoin", test_join))

    # Message handlers
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, new_member))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, filter_check))
    app.add_handler(MessageHandler(filters.ALL, store_user))

    # Callback query handlers
    app.add_handler(CallbackQueryHandler(help_button, pattern="help"))
    app.add_handler(CallbackQueryHandler(configure, pattern="config"))
    app.add_handler(CallbackQueryHandler(captcha_button, pattern="cap_"))
    app.add_handler(CallbackQueryHandler(report_callback, pattern="^report_"))  # New report callback

    # Chat member handler for tracking invites
    app.add_handler(ChatMemberHandler(track_join, ChatMemberHandler.CHAT_MEMBER))

    logger.info("Bot started. Press Ctrl+C to stop.")
    app.run_polling()

if __name__ == "__main__":
    main()