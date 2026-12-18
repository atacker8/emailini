import os
import asyncio
import sqlite3
import smtplib
import re
import random
import shutil
import time as _time
import warnings
from datetime import datetime, timedelta, date
from email.message import EmailMessage
from pathlib import Path

from dotenv import load_dotenv

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.warnings import PTBUserWarning
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)
from telegram.error import BadRequest

from telethon import TelegramClient, errors, functions, types, utils
from telethon.sessions import StringSession

warnings.filterwarnings(
    action="ignore",
    message=r".*If 'per_message=False'.*",
    category=PTBUserWarning,
)


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

BOT_TOKEN = "8639074471:AAGoWvY__i3ZGCB4j_Iijne_iPAYMils0I4"

OWNER_ID_RAW = "8801803105"

DB_PATH = BASE_DIR / "email_bot.db"
DATA_DIR = BASE_DIR / "mr_data"

MAX_EMAILS = 280

if not BOT_TOKEN:
    raise RuntimeError(
        "BOT_TOKEN در فایل .env تنظیم نشده است."
    )

if not OWNER_ID_RAW or not str(OWNER_ID_RAW).isdigit():
    raise RuntimeError(
        "OWNER_ID در فایل .env باید یک Telegram ID عددی باشد. "
        f"مقدار فعلی: {OWNER_ID_RAW!r}"
    )

OWNER_ID = int(OWNER_ID_RAW)


(
    ADD_EMAIL_ADDRESS,
    ADD_EMAIL_PASSWORD,
    ADD_ADMIN_ID,
    DELETE_EMAIL_STATE,
    DELETE_ADMIN_STATE,

    SEND_MENU,
    SEND_COUNT,
    SEND_RECIPIENT,
    SEND_SUBJECT,
    SEND_BODY,
    SEND_CONFIRM,

    BROADCAST_RECIPIENT,
    BROADCAST_SUBJECT,
    BROADCAST_BODY,
    BROADCAST_CONFIRM,

    # Users management
    USER_ADD_ID,
    USER_ADD_DURATION_CUSTOM,
    USER_EDIT_MENU,
    USER_EDIT_LIMIT_CUSTOM,
    USER_EDIT_DURATION_CUSTOM,
) = range(20)


PERMISSIONS = [
    ("can_add_email",     "➕ افزودن ایمیل"),
    ("can_del_email",     "🗑 حذف ایمیل"),
    ("can_list",          "📋 مشاهده لیست"),
    ("can_send",          "📤 ارسال پیام"),
    ("can_broadcast",     "📢 ارسال گروهی"),
    ("can_status",        "📊 وضعیت"),
    ("can_manage_admins", "👑 مدیریت ادمین‌ها"),
    ("can_manage_users",  "👥 مدیریت کاربران"),
]

PERMISSION_KEYS = [p[0] for p in PERMISSIONS]


def db_connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


EMAILS_SCHEMA = """
    CREATE TABLE emails (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT NOT NULL UNIQUE,
        password TEXT NOT NULL DEFAULT '',
        smtp_host TEXT NOT NULL DEFAULT 'smtp.gmail.com',
        smtp_port INTEGER NOT NULL DEFAULT 587
    )
"""

PERMISSIONS_SCHEMA = """
    CREATE TABLE permissions (
        user_id INTEGER PRIMARY KEY,
        username TEXT DEFAULT '',
        can_add_email INTEGER DEFAULT 0,
        can_del_email INTEGER DEFAULT 0,
        can_list INTEGER DEFAULT 0,
        can_send INTEGER DEFAULT 0,
        can_broadcast INTEGER DEFAULT 0,
        can_status INTEGER DEFAULT 0,
        can_manage_admins INTEGER DEFAULT 0,
        can_manage_users INTEGER DEFAULT 0,
        send_limit INTEGER DEFAULT 0,
        sent_today INTEGER DEFAULT 0,
        total_sent INTEGER DEFAULT 0,
        failed_count INTEGER DEFAULT 0,
        last_reset_date TEXT DEFAULT '',
        last_send_at TEXT DEFAULT '',
        expires_at TEXT DEFAULT NULL,
        created_at TEXT DEFAULT ''
    )
"""

REQUIRED_COLS = {
    "id",
    "email",
    "password",
    "smtp_host",
    "smtp_port",
}


def _table_exists(conn, name: str) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name=?",
        (name,),
    ).fetchone()

    return row is not None


def _get_columns(conn, table: str):
    rows = conn.execute(
        f"PRAGMA table_info({table})"
    ).fetchall()

    return {
        r["name"]: dict(r)
        for r in rows
    }


def init_db():
    conn = db_connect()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS admins (
            user_id INTEGER PRIMARY KEY
        )
    """)

    if not _table_exists(conn, "emails"):
        conn.execute(EMAILS_SCHEMA)
        print("جدول emails از صفر ساخته شد.")
    else:
        cols = _get_columns(conn, "emails")
        col_names = set(cols.keys())
        missing = REQUIRED_COLS - col_names

        if "id" not in col_names or "email" not in col_names:
            print(
                "ساختار جدول emails ناسازگار است، "
                "بازسازی می‌شود..."
            )
            conn.execute("DROP TABLE emails")
            conn.execute(EMAILS_SCHEMA)
            print("جدول emails بازسازی شد.")
        else:
            if "password" in missing:
                try:
                    conn.execute(
                        "ALTER TABLE emails ADD COLUMN "
                        "password TEXT NOT NULL DEFAULT ''"
                    )
                except Exception as e:
                    print("Migration password error:", e)

            if "smtp_host" in missing:
                try:
                    conn.execute(
                        "ALTER TABLE emails ADD COLUMN "
                        "smtp_host TEXT NOT NULL "
                        "DEFAULT 'smtp.gmail.com'"
                    )
                except Exception as e:
                    print("Migration smtp_host error:", e)

            if "smtp_port" in missing:
                try:
                    conn.execute(
                        "ALTER TABLE emails ADD COLUMN "
                        "smtp_port INTEGER NOT NULL "
                        "DEFAULT 587"
                    )
                except Exception as e:
                    print("Migration smtp_port error:", e)

    # جدول permissions
    if not _table_exists(conn, "permissions"):
        conn.execute(PERMISSIONS_SCHEMA)
        print("جدول permissions از صفر ساخته شد.")

    conn.commit()

    conn.execute(
        "INSERT OR IGNORE INTO admins (user_id) "
        "VALUES (?)",
        (OWNER_ID,),
    )
    conn.commit()
    conn.close()

    print("=" * 55)
    print("DB PATH  :", DB_PATH)
    print("DB EXISTS:", DB_PATH.exists())

    dbg = db_connect()
    cols = dbg.execute(
        "PRAGMA table_info(emails)"
    ).fetchall()
    print("EMAILS COLUMNS:")
    for c in cols:
        print(
            f"  - {c['name']:15s}  "
            f"type={c['type']:8s}  "
            f"notnull={c['notnull']}  "
            f"default={c['dflt_value']}"
        )
    dbg.close()
    print("=" * 55)


def is_admin(user_id: int) -> bool:
    conn = db_connect()
    row = conn.execute(
        "SELECT 1 FROM admins WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    conn.close()
    return row is not None


def get_admins():
    conn = db_connect()
    rows = conn.execute(
        "SELECT user_id FROM admins ORDER BY user_id"
    ).fetchall()
    conn.close()
    return rows


def add_admin(user_id: int) -> bool:
    conn = db_connect()
    try:
        conn.execute(
            "INSERT INTO admins (user_id) VALUES (?)",
            (user_id,),
        )
        conn.commit()
        result = True
    except sqlite3.IntegrityError:
        result = False
    conn.close()
    return result


def remove_admin(user_id: int) -> bool:
    if user_id == OWNER_ID:
        return False

    conn = db_connect()
    cursor = conn.execute(
        "DELETE FROM admins WHERE user_id = ?",
        (user_id,),
    )
    conn.commit()
    deleted = cursor.rowcount > 0
    conn.close()
    return deleted


def get_emails():
    conn = db_connect()
    rows = conn.execute("""
        SELECT id, email, password, smtp_host, smtp_port
        FROM emails
        ORDER BY id
    """).fetchall()
    conn.close()
    return rows


def get_email(email_id: int):
    conn = db_connect()
    row = conn.execute("""
        SELECT id, email, password, smtp_host, smtp_port
        FROM emails
        WHERE id = ?
    """, (email_id,)).fetchone()
    conn.close()
    return row


def email_exists(email: str) -> bool:
    conn = db_connect()
    row = conn.execute(
        "SELECT 1 FROM emails WHERE email = ?",
        (email,),
    ).fetchone()
    conn.close()
    return row is not None


def add_email(
    email: str,
    password: str,
    smtp_host: str = "smtp.gmail.com",
    smtp_port: int = 587,
):
    conn = db_connect()

    try:
        cols = _get_columns(conn, "emails")
        col_names = set(cols.keys())

        insert_data = {
            "email": email,
            "password": password,
            "smtp_host": smtp_host,
            "smtp_port": smtp_port,
        }

        if "smtp_password" in col_names:
            insert_data["smtp_password"] = password

        for name, info in cols.items():
            if name == "id":
                continue
            if name in insert_data:
                continue
            if (
                info["notnull"] == 1
                and info["dflt_value"] is None
            ):
                t = (info["type"] or "").upper()
                if "INT" in t:
                    insert_data[name] = 0
                elif "DATE" in t or "TIME" in t:
                    insert_data[name] = _time.strftime(
                        "%Y-%m-%d %H:%M:%S"
                    )
                else:
                    insert_data[name] = ""

        keys = list(insert_data.keys())
        placeholders = ", ".join("?" for _ in keys)
        columns_sql = ", ".join(keys)

        sql = (
            f"INSERT INTO emails ({columns_sql}) "
            f"VALUES ({placeholders})"
        )
        values = tuple(insert_data[k] for k in keys)

        conn.execute(sql, values)
        conn.commit()
        conn.close()
        return True, "ok"

    except sqlite3.IntegrityError as e:
        conn.close()
        err = str(e).lower()
        if "unique" in err:
            return (
                False,
                "این ایمیل قبلاً در دیتابیس ثبت شده است.",
            )
        print("INTEGRITY ERROR:", repr(e))
        return False, f"خطای یکپارچگی دیتابیس: {e}"

    except Exception as e:
        try:
            conn.close()
        except Exception:
            pass
        print("UNKNOWN ERROR:", repr(e))
        return False, f"خطای نامشخص: {e}"


def delete_email(email_id: int) -> bool:
    conn = db_connect()
    cursor = conn.execute(
        "DELETE FROM emails WHERE id = ?",
        (email_id,),
    )
    conn.commit()
    deleted = cursor.rowcount > 0
    conn.close()
    return deleted


def add_permission_user(user_id: int, days: int, username: str = ""):
    conn = db_connect()

    if days and days > 0:
        expires_at = (
            datetime.now() + timedelta(days=days)
        ).isoformat(timespec="seconds")
    else:
        expires_at = None

    created_at = datetime.now().isoformat(timespec="seconds")

    try:
        conn.execute("""
            INSERT INTO permissions (
                user_id, username, expires_at, created_at
            )
            VALUES (?, ?, ?, ?)
        """, (user_id, username, expires_at, created_at))
        conn.commit()
        result = True
    except sqlite3.IntegrityError:
        result = False

    conn.close()
    return result


def get_permission(user_id: int):
    conn = db_connect()
    row = conn.execute(
        "SELECT * FROM permissions WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    conn.close()
    return row


def get_all_permission_users():
    conn = db_connect()
    rows = conn.execute(
        "SELECT * FROM permissions ORDER BY created_at"
    ).fetchall()
    conn.close()
    return rows


def update_permission_field(
    user_id: int,
    field: str,
    value,
):
    allowed_fields = set(PERMISSION_KEYS) | {
        "send_limit",
        "sent_today",
        "total_sent",
        "failed_count",
        "last_reset_date",
        "last_send_at",
        "expires_at",
        "username",
    }

    if field not in allowed_fields:
        return False

    conn = db_connect()
    conn.execute(
        f"UPDATE permissions SET {field} = ? WHERE user_id = ?",
        (value, user_id),
    )
    conn.commit()
    conn.close()
    return True


def remove_permission_user(user_id: int) -> bool:
    conn = db_connect()
    cursor = conn.execute(
        "DELETE FROM permissions WHERE user_id = ?",
        (user_id,),
    )
    conn.commit()
    deleted = cursor.rowcount > 0
    conn.close()
    return deleted


def is_subscription_active(user_id: int) -> bool:
    row = get_permission(user_id)
    if not row:
        return False

    exp = row["expires_at"]
    if not exp:
        return True

    try:
        exp_dt = datetime.fromisoformat(exp)
    except Exception:
        return True

    return datetime.now() < exp_dt


def days_remaining(user_id: int):
    row = get_permission(user_id)
    if not row:
        return None

    exp = row["expires_at"]
    if not exp:
        return None

    try:
        exp_dt = datetime.fromisoformat(exp)
    except Exception:
        return None

    delta = exp_dt - datetime.now()
    return delta.days


def has_permission(user_id: int, perm_key: str) -> bool:
    if user_id == OWNER_ID:
        return True

    if is_admin(user_id):
        if perm_key == "can_manage_users":
            return False
        return True

    row = get_permission(user_id)
    if not row:
        return False

    if not is_subscription_active(user_id):
        return False

    if perm_key not in PERMISSION_KEYS:
        return False

    return bool(row[perm_key])


def can_send_more(user_id: int) -> bool:
    if user_id == OWNER_ID or is_admin(user_id):
        return True

    row = get_permission(user_id)
    if not row:
        return False

    if not is_subscription_active(user_id):
        return False

    limit = row["send_limit"] or 0
    if limit <= 0:
        return True

    _maybe_reset_daily(user_id)
    row = get_permission(user_id)
    return row["sent_today"] < limit


def _maybe_reset_daily(user_id: int):
    row = get_permission(user_id)
    if not row:
        return

    today = date.today().isoformat()
    if row["last_reset_date"] != today:
        conn = db_connect()
        conn.execute(
            "UPDATE permissions SET sent_today = 0, "
            "last_reset_date = ? WHERE user_id = ?",
            (today, user_id),
        )
        conn.commit()
        conn.close()


def increment_sent(user_id: int, success: bool):
    if user_id == OWNER_ID or is_admin(user_id):
        return

    row = get_permission(user_id)
    if not row:
        return

    _maybe_reset_daily(user_id)

    conn = db_connect()
    if success:
        conn.execute(
            "UPDATE permissions SET "
            "sent_today = sent_today + 1, "
            "total_sent = total_sent + 1, "
            "last_send_at = ? "
            "WHERE user_id = ?",
            (
                datetime.now().isoformat(timespec="seconds"),
                user_id,
            ),
        )
    else:
        conn.execute(
            "UPDATE permissions SET "
            "failed_count = failed_count + 1, "
            "last_send_at = ? "
            "WHERE user_id = ?",
            (
                datetime.now().isoformat(timespec="seconds"),
                user_id,
            ),
        )
    conn.commit()
    conn.close()


def is_known_user(user_id: int) -> bool:
    if user_id == OWNER_ID:
        return True
    if is_admin(user_id):
        return True
    return get_permission(user_id) is not None


# =========================================================
# UI
# =========================================================

def progress_bar(
    percent: int,
    width: int = 24,
) -> str:
    percent = max(0, min(100, percent))
    filled = int(width * percent / 100)
    empty = width - filled
    return "█" * filled + "░" * empty


def progress_text(
    percent: int,
    current: int = 0,
    total: int = 0,
) -> str:
    percent = max(0, min(100, percent))

    if percent < 20:
        stage = "در حال آماده‌سازی"
    elif percent < 40:
        stage = "در حال اتصال"
    elif percent < 60:
        stage = "در حال احراز هویت"
    elif percent < 80:
        stage = "در حال ارسال"
    elif percent < 100:
        stage = "در حال تکمیل"
    else:
        stage = "ارسال تکمیل شد"

    bar = progress_bar(percent)

    account_line = ""
    if total > 0:
        account_line = f"\n\nحساب: {current} / {total}"

    return (
        "┌────────────────────────┐\n"
        "│      ارسال ایمیل       │\n"
        "└────────────────────────┘\n\n"
        f"      {bar}\n"
        f"          {percent}%\n\n"
        f"      {stage}"
        f"{account_line}\n\n"
        "      لطفاً صبر کنید..."
    )


def broadcast_progress_text(
    current: int,
    total: int,
    success: int,
    failed: int,
) -> str:
    if total <= 0:
        percent = 0
    else:
        percent = int((current / total) * 100)

    percent = max(0, min(100, percent))
    bar = progress_bar(percent)

    if percent < 20:
        stage = "در حال آماده‌سازی"
    elif percent < 40:
        stage = "در حال اتصال"
    elif percent < 60:
        stage = "در حال احراز هویت"
    elif percent < 80:
        stage = "در حال ارسال"
    elif percent < 100:
        stage = "در حال تکمیل"
    else:
        stage = "ارسال تکمیل شد"

    return (
        "┌────────────────────────┐\n"
        "│       ارسال گروهی      │\n"
        "└────────────────────────┘\n\n"
        f"      {bar}\n"
        f"          {percent}%\n\n"
        f"      {stage}\n\n"
        f"      حساب: {current} / {total}\n"
        f"      موفق: {success}\n"
        f"      ناموفق: {failed}\n\n"
        "      لطفاً صبر کنید..."
    )


def back_button():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "🔙 بازگشت",
                callback_data="back_menu",
            )
        ]
    ])


def _user_menu_keyboard(user_id: int):
    """منوی اصلی بر اساس دسترسی کاربر ساخته می‌شود"""

    rows = []

    # ارسال پیام
    if has_permission(user_id, "can_send"):
        rows.append([
            InlineKeyboardButton(
                "📤 ارسال پیام",
                callback_data="send",
            )
        ])

    # افزودن ایمیل
    if has_permission(user_id, "can_add_email"):
        rows.append([
            InlineKeyboardButton(
                "➕ افزودن ایمیل",
                callback_data="add_email",
            )
        ])

    # لیست ایمیل‌ها
    if has_permission(user_id, "can_list"):
        rows.append([
            InlineKeyboardButton(
                "📋 لیست ایمیل‌ها",
                callback_data="list",
            )
        ])

    # حذف ایمیل
    if has_permission(user_id, "can_del_email"):
        rows.append([
            InlineKeyboardButton(
                "🗑 حذف ایمیل",
                callback_data="delete",
            )
        ])

    # وضعیت
    if has_permission(user_id, "can_status"):
        rows.append([
            InlineKeyboardButton(
                "📊 وضعیت",
                callback_data="status",
            )
        ])

    # مدیریت ادمین‌ها
    if has_permission(user_id, "can_manage_admins"):
        rows.append([
            InlineKeyboardButton(
                "👑 ادمین‌ها",
                callback_data="admins",
            )
        ])

    # مدیریت کاربران
    if has_permission(user_id, "can_manage_users"):
        rows.append([
            InlineKeyboardButton(
                "👥 کاربران ویژه",
                callback_data="users_menu",
            )
        ])

    # متود رانر (فقط مالک/ادمین)
    if user_id == OWNER_ID or is_admin(user_id):
        rows.append([
            InlineKeyboardButton(
                "🚀 متود رانر",
                callback_data="method_runner",
            )
        ])

    # دکمه دسترسی‌های من برای کاربران ویژه (نه مالک، نه ادمین)
    if user_id != OWNER_ID and not is_admin(user_id):
        rows.append([
            InlineKeyboardButton(
                "📋 دسترسی‌های من",
                callback_data="my_perms",
            )
        ])

    if not rows:
        rows.append([
            InlineKeyboardButton(
                "🔙 بازگشت",
                callback_data="back_menu",
            )
        ])

    return InlineKeyboardMarkup(rows)


def menu_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "📤 ارسال پیام",
                callback_data="send",
            )
        ],
        [
            InlineKeyboardButton(
                "➕ افزودن ایمیل",
                callback_data="add_email",
            ),
            InlineKeyboardButton(
                "📋 لیست ایمیل‌ها",
                callback_data="list",
            ),
        ],
        [
            InlineKeyboardButton(
                "🗑 حذف ایمیل",
                callback_data="delete",
            ),
            InlineKeyboardButton(
                "📊 وضعیت",
                callback_data="status",
            ),
        ],
        [
            InlineKeyboardButton(
                "👑 ادمین‌ها",
                callback_data="admins",
            ),
            InlineKeyboardButton(
                "👥 کاربران ویژه",
                callback_data="users_menu",
            ),
        ],
    ])


def send_menu_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "ارسال گروهی",
                callback_data="broadcast",
            )
        ],
        [
            InlineKeyboardButton(
                "تعداد متغیر",
                callback_data="variable_send",
            )
        ],
        [
            InlineKeyboardButton(
                "🔙 بازگشت",
                callback_data="back_menu",
            )
        ],
    ])


def panel_text(user_id: int):
    count = len(get_emails())

    lines = [
        "🤖 پنل مدیریت ایمیل",
        "",
        f"📧 ظرفیت: {count} / {MAX_EMAILS}",
    ]

    # اگر کاربر ویژه است، اطلاعات اشتراک
    if user_id != OWNER_ID and not is_admin(user_id):
        row = get_permission(user_id)
        if row:
            _maybe_reset_daily(user_id)
            row = get_permission(user_id)

            days = days_remaining(user_id)
            if days is None:
                exp_line = "📅 اشتراک: دائمی"
            elif days >= 0:
                exp_line = f"📅 اشتراک: {days} روز مانده"
            else:
                exp_line = "📅 اشتراک: منقضی شده"

            limit = row["send_limit"] or 0
            if limit > 0:
                usage = f"📤 امروز: {row['sent_today']} / {limit}"
            else:
                usage = "📤 ارسال: نامحدود"

            lines.append("")
            lines.append(exp_line)
            lines.append(usage)

    lines.append("")
    lines.append("از منوی زیر انتخاب کنید:")

    return "\n".join(lines)


async def safe_edit(
    query,
    text,
    reply_markup=None,
    parse_mode=None,
):
    try:
        await query.edit_message_text(
            text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
        )
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            raise


async def show_panel(update: Update):
    user_id = update.effective_user.id

    if update.callback_query:
        await safe_edit(
            update.callback_query,
            panel_text(user_id),
            reply_markup=_user_menu_keyboard(user_id),
        )
    else:
        await update.message.reply_text(
            panel_text(user_id),
            reply_markup=_user_menu_keyboard(user_id),
        )


def _subscription_expired_text(user_id: int) -> str:
    row = get_permission(user_id)
    if not row:
        return "⛔ شما به پنل دسترسی ندارید"

    exp = row["expires_at"] or ""
    try:
        exp_dt = datetime.fromisoformat(exp)
        exp_str = exp_dt.strftime("%Y/%m/%d %H:%M")
    except Exception:
        exp_str = exp

    return (
        "⛔ اشتراک شما به پایان رسیده است.\n\n"
        f"📅 تاریخ انقضا: {exp_str}\n\n"
      
    )


async def start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    user_id = update.effective_user.id

    # مالک
    if user_id == OWNER_ID:
        await show_panel(update)
        return

    # ادمین
    if is_admin(user_id):
        await show_panel(update)
        return

    # کاربر ویژه
    row = get_permission(user_id)

    if not row:
        await update.message.reply_text(
            "⛔ شما دسترسی به پنل  ندارید.\n\n"
            
        )
        return

    if not is_subscription_active(user_id):
        await update.message.reply_text(
            _subscription_expired_text(user_id)
        )
        return

    await show_panel(update)


async def panel_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    await start(update, context)


async def back_menu(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id

    if not is_known_user(user_id):
        return ConversationHandler.END

    context.user_data.clear()

    await safe_edit(
        query,
        panel_text(user_id),
        reply_markup=_user_menu_keyboard(user_id),
    )

    return ConversationHandler.END

async def list_emails(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_list"):
        return

    emails = get_emails()

    if not emails:
        text = "📋 هنوز هیچ ایمیلی اضافه نشده است."
    else:
        lines = ["📋 لیست ایمیل‌ها:\n"]
        for index, row in enumerate(emails, start=1):
            lines.append(f"{index}. 📧 {row['email']}")
        text = "\n".join(lines)

    await safe_edit(
        query,
        text,
        reply_markup=back_button(),
    )

async def status(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_status"):
        return

    emails = get_emails()
    admins = get_admins()

    text = (
        "📊 وضعیت سیستم\n\n"
        f"📧 ایمیل‌ها: {len(emails)} / {MAX_EMAILS}\n"
        f"👑 تعداد ادمین‌ها: {len(admins)}\n"
        f"💾 دیتابیس: فعال\n"
        f"📁 مسیر: {DB_PATH.name}"
    )

    await safe_edit(
        query,
        text,
        reply_markup=back_button(),
    )

async def my_perms(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id
    row = get_permission(user_id)

    if not row:
        await safe_edit(
            query,
            "⛔ دسترسی شما پیدا نشد.",
            reply_markup=back_button(),
        )
        return

    _maybe_reset_daily(user_id)
    row = get_permission(user_id)

    days = days_remaining(user_id)
    if days is None:
        exp_line = "📅 اشتراک: دائمی"
    elif days >= 0:
        exp_line = f"📅 اشتراک: {days} روز مانده"
    else:
        exp_line = "📅 اشتراک: منقضی شده"

    limit = row["send_limit"] or 0
    if limit > 0:
        usage = f"📤 امروز: {row['sent_today']} / {limit}"
    else:
        usage = "📤 ارسال: نامحدود"

    lines = [
        "📋 دسترسی‌های من",
        "",
        exp_line,
        usage,
        f"📊 کل ارسال: {row['total_sent']}",
        f"❌ خطاها: {row['failed_count']}",
        "",
        "━━━━━━━━━━━━━━━━",
        "",
        "دسترسی‌های فعال:",
    ]

    any_perm = False
    for key, label in PERMISSIONS:
        if row[key]:
            lines.append(f"✅ {label}")
            any_perm = True

    if not any_perm:
        lines.append("❌ هیچ دسترسی فعالی ندارید.")

    await safe_edit(
        query,
        "\n".join(lines),
        reply_markup=back_button(),
    )

async def add_email_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_add_email"):
        return ConversationHandler.END

    if len(get_emails()) >= MAX_EMAILS:
        await safe_edit(
            query,
            "❌ ظرفیت ایمیل‌ها تکمیل شده است.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    context.user_data.clear()

    await safe_edit(
        query,
        "➕ افزودن ایمیل\n\n"
        "📧 آدرس ایمیل را ارسال کنید:",
        reply_markup=back_button(),
    )

    return ADD_EMAIL_ADDRESS


async def add_email_address(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    email = update.message.text.strip()

    if "@" not in email or "." not in email:
        await update.message.reply_text(
            "❌ آدرس ایمیل معتبر نیست.\n\n"
            "دوباره ایمیل را ارسال کنید:",
            reply_markup=back_button(),
        )
        return ADD_EMAIL_ADDRESS

    if email_exists(email):
        await update.message.reply_text(
            "❌ این ایمیل قبلاً اضافه شده است.\n\n"
            "یک ایمیل دیگر ارسال کنید:",
            reply_markup=back_button(),
        )
        return ADD_EMAIL_ADDRESS

    context.user_data["new_email"] = email

    await update.message.reply_text(
        "🔐 رمز عبور ایمیل را ارسال کنید:",
        reply_markup=back_button(),
    )

    return ADD_EMAIL_PASSWORD


async def add_email_password(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    password = update.message.text.strip()
    email = context.user_data.get("new_email")

    if not email:
        await update.message.reply_text(
            "❌ اطلاعات ایمیل پیدا نشد. "
            "دوباره از منو شروع کنید."
        )
        return ConversationHandler.END

    if not password:
        await update.message.reply_text(
            "❌ رمز عبور نمی‌تواند خالی باشد.",
            reply_markup=back_button(),
        )
        return ADD_EMAIL_PASSWORD

    success, message = add_email(
        email=email,
        password=password,
        smtp_host="smtp.gmail.com",
        smtp_port=587,
    )

    if success:
        total = len(get_emails())
        await update.message.reply_text(
            "✅ ایمیل با موفقیت اضافه شد.\n\n"
            f"📧 {email}\n"
            f"📊 تعداد کل: {total} / {MAX_EMAILS}\n\n"
            "برای بازگشت به پنل /start را بزنید."
        )
    else:
        await update.message.reply_text(
            "❌ افزودن ایمیل انجام نشد.\n\n"
            f"دلیل: {message}"
        )

    context.user_data.clear()
    return ConversationHandler.END
    

async def delete_email_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_del_email"):
        return ConversationHandler.END

    emails = get_emails()

    if not emails:
        await safe_edit(
            query,
            "🗑 ایمیلی برای حذف وجود ندارد.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    buttons = []
    for row in emails:
        buttons.append([
            InlineKeyboardButton(
                f"🗑 {row['email']}",
                callback_data=f"delete_email:{row['id']}",
            )
        ])

    buttons.append([
        InlineKeyboardButton(
            "🔙 بازگشت",
            callback_data="back_menu",
        )
    ])

    await safe_edit(
        query,
        "🗑 ایمیلی که می‌خواهید حذف شود را انتخاب کنید:",
        reply_markup=InlineKeyboardMarkup(buttons),
    )

    return DELETE_EMAIL_STATE


async def delete_email_selected(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_del_email"):
        return ConversationHandler.END

    try:
        email_id = int(query.data.split(":")[1])
    except (ValueError, IndexError):
        await safe_edit(
            query,
            "❌ شناسه ایمیل نامعتبر است.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    row = get_email(email_id)

    if not row:
        await safe_edit(
            query,
            "❌ این ایمیل پیدا نشد.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    deleted = delete_email(email_id)

    if deleted:
        text = f"✅ ایمیل {row['email']} حذف شد."
    else:
        text = "❌ حذف ایمیل انجام نشد."

    await safe_edit(query, text, reply_markup=back_button())
    return ConversationHandler.END

async def admins_menu(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_admins"):
        return

    admins = get_admins()
    lines = ["👑 ادمین‌ها:\n"]

    for index, row in enumerate(admins, start=1):
        lines.append(f"{index}. `{row['user_id']}`")

    buttons = [
        [
            InlineKeyboardButton(
                "➕ افزودن ادمین",
                callback_data="add_admin",
            )
        ],
        [
            InlineKeyboardButton(
                "🗑 حذف ادمین",
                callback_data="delete_admin",
            )
        ],
        [
            InlineKeyboardButton(
                "🔙 بازگشت",
                callback_data="back_menu",
            )
        ],
    ]

    await safe_edit(
        query,
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="Markdown",
    )


async def add_admin_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_admins"):
        return ConversationHandler.END

    await safe_edit(
        query,
        "➕ افزودن ادمین\n\n"
        "🆔 آیدی عددی کاربر را ارسال کنید:",
        reply_markup=back_button(),
    )

    return ADD_ADMIN_ID


async def add_admin_id(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    text = update.message.text.strip()

    if not text.isdigit():
        await update.message.reply_text(
            "❌ آیدی باید فقط عدد باشد.\n\n"
            "دوباره ارسال کنید:",
            reply_markup=back_button(),
        )
        return ADD_ADMIN_ID

    user_id = int(text)

    if user_id <= 0:
        await update.message.reply_text(
            "❌ آیدی معتبر نیست.",
            reply_markup=back_button(),
        )
        return ADD_ADMIN_ID

    if add_admin(user_id):
        await update.message.reply_text(
            f"✅ کاربر `{user_id}` به ادمین‌ها اضافه شد.",
            parse_mode="Markdown",
        )
    else:
        await update.message.reply_text(
            "ℹ️ این کاربر قبلاً ادمین است."
        )

    return ConversationHandler.END


async def delete_admin_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_admins"):
        return ConversationHandler.END

    admins = get_admins()
    filtered = [
        row for row in admins
        if row["user_id"] != OWNER_ID
    ]

    if not filtered:
        await safe_edit(
            query,
            "🗑 ادمینی برای حذف وجود ندارد.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    buttons = []
    for row in filtered:
        buttons.append([
            InlineKeyboardButton(
                f"🗑 {row['user_id']}",
                callback_data=(
                    f"delete_admin:{row['user_id']}"
                ),
            )
        ])

    buttons.append([
        InlineKeyboardButton(
            "🔙 بازگشت",
            callback_data="back_menu",
        )
    ])

    await safe_edit(
        query,
        "🗑 ادمینی که می‌خواهید حذف شود را انتخاب کنید:",
        reply_markup=InlineKeyboardMarkup(buttons),
    )

    return DELETE_ADMIN_STATE


async def delete_admin_selected(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_admins"):
        return ConversationHandler.END

    try:
        user_id = int(query.data.split(":")[1])
    except (ValueError, IndexError):
        await safe_edit(
            query,
            "❌ شناسه ادمین نامعتبر است.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    if user_id == OWNER_ID:
        await safe_edit(
            query,
            "❌ مالک اصلی ربات را نمی‌توان حذف کرد.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    deleted = remove_admin(user_id)

    if deleted:
        text = f"✅ کاربر `{user_id}` از ادمین‌ها حذف شد."
    else:
        text = f"❌ کاربر `{user_id}` در لیست ادمین‌ها نبود."

    await safe_edit(
        query,
        text,
        reply_markup=back_button(),
        parse_mode="Markdown",
    )

    return ConversationHandler.END

async def users_menu(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_users"):
        return

    users = get_all_permission_users()

    buttons = [
        [
            InlineKeyboardButton(
                "➕ افزودن کاربر",
                callback_data="user_add",
            )
        ],
        [
            InlineKeyboardButton(
                "📋 لیست کاربران",
                callback_data="user_list",
            )
        ],
        [
            InlineKeyboardButton(
                "🔙 بازگشت",
                callback_data="back_menu",
            )
        ],
    ]

    text = (
        "👥 کاربران ویژه\n\n"
        f"تعداد کاربران فعلی: {len(users)}\n\n"
        "از منوی زیر انتخاب کنید:"
    )

    await safe_edit(
        query,
        text,
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def user_list(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_users"):
        return

    users = get_all_permission_users()

    if not users:
        await safe_edit(
            query,
            "📋 هنوز هیچ کاربر ویژه‌ای اضافه نشده است.",
            reply_markup=back_button(),
        )
        return

    buttons = []

    for row in users:
        uid = row["user_id"]
        _maybe_reset_daily(uid)
        row2 = get_permission(uid)
        if not row2:
            continue

        days = days_remaining(uid)
        if days is None:
            status_icon = "♾"
        elif days >= 0:
            status_icon = f"📅{days}روز"
        else:
            status_icon = "⛔"

        limit = row2["send_limit"] or 0
        if limit > 0:
            usage = f"{row2['sent_today']}/{limit}"
        else:
            usage = "♾"

        label = (
            f"👤 {uid} | {status_icon} | 📤 {usage}"
        )

        buttons.append([
            InlineKeyboardButton(
                label,
                callback_data=f"user_edit:{uid}",
            )
        ])

    buttons.append([
        InlineKeyboardButton(
            "🔙 بازگشت",
            callback_data="users_menu",
        )
    ])

    await safe_edit(
        query,
        f"📋 کاربران ویژه ({len(users)}):",
        reply_markup=InlineKeyboardMarkup(buttons),
  )

async def user_add_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_users"):
        return ConversationHandler.END

    context.user_data.clear()

    await safe_edit(
        query,
        "➕ افزودن کاربر ویژه\n\n"
        "🆔 آیدی عددی کاربر را ارسال کنید:",
        reply_markup=back_button(),
    )

    return USER_ADD_ID


async def user_add_id(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    text = update.message.text.strip()

    if not text.isdigit():
        await update.message.reply_text(
            "❌ آیدی باید فقط عدد باشد.\n\n"
            "دوباره ارسال کنید:",
            reply_markup=back_button(),
        )
        return USER_ADD_ID

    user_id = int(text)

    if user_id <= 0:
        await update.message.reply_text(
            "❌ آیدی معتبر نیست.",
            reply_markup=back_button(),
        )
        return USER_ADD_ID

    if user_id == OWNER_ID or is_admin(user_id):
        await update.message.reply_text(
            "ℹ️ این کاربر از قبل دسترسی کامل دارد.",
            reply_markup=back_button(),
        )
        return USER_ADD_ID

    if get_permission(user_id):
        await update.message.reply_text(
            "ℹ️ این کاربر از قبل کاربر ویژه است.",
            reply_markup=back_button(),
        )
        return USER_ADD_ID

    context.user_data["new_user_id"] = user_id

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "7 روز",
                callback_data="user_dur:7",
            ),
            InlineKeyboardButton(
                "30 روز",
                callback_data="user_dur:30",
            ),
        ],
        [
            InlineKeyboardButton(
                "90 روز",
                callback_data="user_dur:90",
            ),
            InlineKeyboardButton(
                "1 سال",
                callback_data="user_dur:365",
            ),
        ],
        [
            InlineKeyboardButton(
                "♾ دائمی",
                callback_data="user_dur:0",
            ),
        ],
        [
            InlineKeyboardButton(
                "✏️ دستی",
                callback_data="user_dur_custom",
            ),
        ],
        [
            InlineKeyboardButton(
                "🔙 بازگشت",
                callback_data="back_menu",
            ),
        ],
    ])

    await update.message.reply_text(
        f"👤 کاربر: {user_id}\n\n"
        "📅 مدت اشتراک را انتخاب کنید:",
        reply_markup=keyboard,
    )

    return USER_ADD_DURATION_CUSTOM


async def user_add_duration_custom_prompt(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_users"):
        return ConversationHandler.END

    await safe_edit(
        query,
        "✏️ تعداد روز اشتراک را وارد کنید:\n"
        "(عدد صحیح، مثلاً 45)",
        reply_markup=back_button(),
    )

    return USER_ADD_DURATION_CUSTOM


async def user_add_duration_custom_value(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    text = update.message.text.strip()

    if not text.isdigit():
        await update.message.reply_text(
            "❌ تعداد روز باید عدد باشد.",
            reply_markup=back_button(),
        )
        return USER_ADD_DURATION_CUSTOM

    days = int(text)

    if days <= 0:
        await update.message.reply_text(
            "❌ تعداد روز باید بزرگ‌تر از صفر باشد.",
            reply_markup=back_button(),
        )
        return USER_ADD_DURATION_CUSTOM

    return await _finish_user_add(
        update,
        context,
        days,
        reply_to_message=True,
    )


async def user_add_duration_quick(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_users"):
        return ConversationHandler.END

    try:
        days = int(query.data.split(":")[1])
    except (ValueError, IndexError):
        await safe_edit(
            query,
            "❌ مقدار نامعتبر است.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    return await _finish_user_add(
        update,
        context,
        days,
        reply_to_message=False,
    )


async def _finish_user_add(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    days: int,
    reply_to_message: bool,
):
    user_id = context.user_data.get("new_user_id")

    if not user_id:
        if reply_to_message:
            await update.message.reply_text(
                "❌ اطلاعات کاربر پیدا نشد."
            )
        else:
            await safe_edit(
                update.callback_query,
                "❌ اطلاعات کاربر پیدا نشد.",
                reply_markup=back_button(),
            )
        return ConversationHandler.END

    success = add_permission_user(
        user_id=user_id,
        days=days,
        username="",
    )

    if not success:
        text = "❌ افزودن کاربر انجام نشد."
        if reply_to_message:
            await update.message.reply_text(text)
        else:
            await safe_edit(
                update.callback_query,
                text,
                reply_markup=back_button(),
            )
        return ConversationHandler.END

    if days == 0:
        dur_text = "دائمی"
    else:
        dur_text = f"{days} روز"

    # وارد پنل ویرایش دسترسی‌ها می‌شویم
    context.user_data["edit_user_id"] = user_id

    text = (
        "✅ کاربر اضافه شد.\n\n"
        f"👤 {user_id}\n"
        f"📅 اشتراک: {dur_text}\n\n"
        "حالا دسترسی‌ها را تنظیم کنید:"
    )

    markup = _user_edit_keyboard(user_id)

    if reply_to_message:
        await update.message.reply_text(
            text,
            reply_markup=markup,
        )
    else:
        await safe_edit(
            update.callback_query,
            text,
            reply_markup=markup,
        )

    return USER_EDIT_MENU


def _user_edit_keyboard(user_id: int):
    row = get_permission(user_id)

    if not row:
        return back_button()

    buttons = []

    # چک‌باکس
    for key, label in PERMISSIONS:
        icon = "✅" if row[key] else "❌"
        buttons.append([
            InlineKeyboardButton(
                f"{icon} {label}",
                callback_data=f"perm_toggle:{key}",
            )
        ])

    buttons.append([
        InlineKeyboardButton(
            "━━━━━━━━━━━━",
            callback_data="noop",
        )
    ])

    # سقف ارسال
    limit = row["send_limit"] or 0
    buttons.append([
        InlineKeyboardButton(
            f"📊 سقف ارسال: "
            f"{'♾ نامحدود' if limit <= 0 else limit}",
            callback_data="noop",
        )
    ])
    buttons.append([
        InlineKeyboardButton(
            "♾",
            callback_data="limit:0",
        ),
        InlineKeyboardButton(
            "10",
            callback_data="limit:10",
        ),
        InlineKeyboardButton(
            "50",
            callback_data="limit:50",
        ),
        InlineKeyboardButton(
            "100",
            callback_data="limit:100",
        ),
        InlineKeyboardButton(
            "500",
            callback_data="limit:500",
        ),
        InlineKeyboardButton(
            "✏️",
            callback_data="limit_custom",
        ),
    ])

    buttons.append([
        InlineKeyboardButton(
            "━━━━━━━━━━━━",
            callback_data="noop",
        )
    ])

    buttons.append([
        InlineKeyboardButton(
            "📅 تمدید اشتراک",
            callback_data="extend_menu",
        )
    ])

    buttons.append([
        InlineKeyboardButton(
            "🔄 ریست آمار امروز",
            callback_data="reset_today",
        )
    ])

    buttons.append([
        InlineKeyboardButton(
            "🗑 حذف کاربر",
            callback_data="user_delete",
        )
    ])

    buttons.append([
        InlineKeyboardButton(
            "🔙 بازگشت",
            callback_data="user_list",
        )
    ])

    return InlineKeyboardMarkup(buttons)


def _user_edit_text(user_id: int) -> str:
    row = get_permission(user_id)

    if not row:
        return "❌ کاربر پیدا نشد."

    _maybe_reset_daily(user_id)
    row = get_permission(user_id)

    days = days_remaining(user_id)

    if days is None:
        exp_line = "📅 اشتراک: دائمی ♾"
    elif days >= 0:
        exp_line = f"📅 اشتراک: {days} روز مانده"
    else:
        exp_line = "📅 اشتراک: منقضی شده ⛔"

    limit = row["send_limit"] or 0
    if limit > 0:
        usage = f"📤 امروز: {row['sent_today']} / {limit}"
    else:
        usage = "📤 ارسال: نامحدود ♾"

    last_send = row["last_send_at"] or "—"
    if last_send and "T" in last_send:
        last_send = last_send.replace("T", " ")

    return (
        "┌──────────────────────┐\n"
        "│  ⚙️ تنظیمات کاربر    │\n"
        "└──────────────────────┘\n\n"
        f"👤 آیدی: `{user_id}`\n"
        f"{exp_line}\n"
        f"{usage}\n\n"
        f"📊 کل ارسال: {row['total_sent']}\n"
        f"❌ خطاها: {row['failed_count']}\n"
        f"🕐 آخرین ارسال: {last_send}\n\n"
        "برای تغییر روی هر دسترسی بزن:"
    )


async def user_edit_open(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_users"):
        return ConversationHandler.END

    try:
        user_id = int(query.data.split(":")[1])
    except (ValueError, IndexError):
        await safe_edit(
            query,
            "❌ شناسه نامعتبر است.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    if not get_permission(user_id):
        await safe_edit(
            query,
            "❌ این کاربر پیدا نشد.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    context.user_data["edit_user_id"] = user_id

    await safe_edit(
        query,
        _user_edit_text(user_id),
        reply_markup=_user_edit_keyboard(user_id),
        parse_mode="Markdown",
    )

    return USER_EDIT_MENU


async def user_edit_noop(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()
    return USER_EDIT_MENU


async def perm_toggle(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_users"):
        return ConversationHandler.END

    user_id = context.user_data.get("edit_user_id")

    if not user_id:
        await safe_edit(
            query,
            "❌ کاربر انتخاب نشده.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    try:
        key = query.data.split(":")[1]
    except (ValueError, IndexError):
        return USER_EDIT_MENU

    if key not in PERMISSION_KEYS:
        return USER_EDIT_MENU

    row = get_permission(user_id)
    if not row:
        return USER_EDIT_MENU

    new_val = 0 if row[key] else 1
    update_permission_field(user_id, key, new_val)

    await safe_edit(
        query,
        _user_edit_text(user_id),
        reply_markup=_user_edit_keyboard(user_id),
        parse_mode="Markdown",
    )

    return USER_EDIT_MENU


async def limit_set(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_users"):
        return ConversationHandler.END

    user_id = context.user_data.get("edit_user_id")

    if not user_id:
        return USER_EDIT_MENU

    try:
        val = int(query.data.split(":")[1])
    except (ValueError, IndexError):
        return USER_EDIT_MENU

    update_permission_field(user_id, "send_limit", val)

    await safe_edit(
        query,
        _user_edit_text(user_id),
        reply_markup=_user_edit_keyboard(user_id),
        parse_mode="Markdown",
    )

    return USER_EDIT_MENU


async def limit_custom_prompt(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_users"):
        return ConversationHandler.END

    await safe_edit(
        query,
        "✏️ سقف ارسال روزانه را وارد کنید:\n"
        "(عدد صحیح، مثلاً 200)",
        reply_markup=back_button(),
    )

    return USER_EDIT_LIMIT_CUSTOM


async def limit_custom_value(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    text = update.message.text.strip()

    if not text.isdigit():
        await update.message.reply_text(
            "❌ باید عدد باشد.",
            reply_markup=back_button(),
        )
        return USER_EDIT_LIMIT_CUSTOM

    val = int(text)

    if val <= 0:
        await update.message.reply_text(
            "❌ باید بزرگ‌تر از صفر باشد.",
            reply_markup=back_button(),
        )
        return USER_EDIT_LIMIT_CUSTOM

    user_id = context.user_data.get("edit_user_id")

    if not user_id:
        await update.message.reply_text("❌ کاربر انتخاب نشده.")
        return ConversationHandler.END

    update_permission_field(user_id, "send_limit", val)

    await update.message.reply_text(
        _user_edit_text(user_id),
        reply_markup=_user_edit_keyboard(user_id),
        parse_mode="Markdown",
    )

    return USER_EDIT_MENU


async def extend_menu(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_users"):
        return ConversationHandler.END

    user_id = context.user_data.get("edit_user_id")

    if not user_id:
        return USER_EDIT_MENU

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "7 روز",
                callback_data="extend:7",
            ),
            InlineKeyboardButton(
                "30 روز",
                callback_data="extend:30",
            ),
        ],
        [
            InlineKeyboardButton(
                "90 روز",
                callback_data="extend:90",
            ),
            InlineKeyboardButton(
                "1 سال",
                callback_data="extend:365",
            ),
        ],
        [
            InlineKeyboardButton(
                "♾ دائمی",
                callback_data="extend:0",
            ),
        ],
        [
            InlineKeyboardButton(
                "✏️ دستی",
                callback_data="extend_custom",
            ),
        ],
        [
            InlineKeyboardButton(
                "🔙 بازگشت",
                callback_data="user_edit_back",
            ),
        ],
    ])

    await safe_edit(
        query,
        "📅 مدت تمدید را انتخاب کنید:\n\n"
        "این مقدار به تاریخ فعلی اضافه می‌شود.",
        reply_markup=keyboard,
    )

    return USER_EDIT_MENU


async def extend_apply(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_users"):
        return ConversationHandler.END

    user_id = context.user_data.get("edit_user_id")

    if not user_id:
        return USER_EDIT_MENU

    try:
        days = int(query.data.split(":")[1])
    except (ValueError, IndexError):
        return USER_EDIT_MENU

    row = get_permission(user_id)
    if not row:
        return USER_EDIT_MENU

    if days == 0:
        # دائمی
        update_permission_field(user_id, "expires_at", None)
    else:
        
        
        current_exp = row["expires_at"]

        base = datetime.now()
        if current_exp:
            try:
                curr_dt = datetime.fromisoformat(current_exp)
                if curr_dt > datetime.now():
                    base = curr_dt
            except Exception:
                pass

        new_exp = (base + timedelta(days=days)).isoformat(
            timespec="seconds"
        )
        update_permission_field(user_id, "expires_at", new_exp)

    await safe_edit(
        query,
        _user_edit_text(user_id),
        reply_markup=_user_edit_keyboard(user_id),
        parse_mode="Markdown",
    )

    return USER_EDIT_MENU


async def extend_custom_prompt(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_users"):
        return ConversationHandler.END

    await safe_edit(
        query,
        "✏️ تعداد روز تمدید را وارد کنید:\n"
        "(عدد صحیح، مثلاً 60)",
        reply_markup=back_button(),
    )

    return USER_EDIT_DURATION_CUSTOM


async def extend_custom_value(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    text = update.message.text.strip()

    if not text.isdigit():
        await update.message.reply_text(
            "❌ باید عدد باشد.",
            reply_markup=back_button(),
        )
        return USER_EDIT_DURATION_CUSTOM

    days = int(text)

    if days <= 0:
        await update.message.reply_text(
            "❌ باید بزرگ‌تر از صفر باشد.",
            reply_markup=back_button(),
        )
        return USER_EDIT_DURATION_CUSTOM

    user_id = context.user_data.get("edit_user_id")

    if not user_id:
        await update.message.reply_text("❌ کاربر انتخاب نشده.")
        return ConversationHandler.END

    row = get_permission(user_id)
    if not row:
        await update.message.reply_text("❌ کاربر پیدا نشد.")
        return ConversationHandler.END

    current_exp = row["expires_at"]
    base = datetime.now()
    if current_exp:
        try:
            curr_dt = datetime.fromisoformat(current_exp)
            if curr_dt > datetime.now():
                base = curr_dt
        except Exception:
            pass

    new_exp = (base + timedelta(days=days)).isoformat(
        timespec="seconds"
    )
    update_permission_field(user_id, "expires_at", new_exp)

    await update.message.reply_text(
        _user_edit_text(user_id),
        reply_markup=_user_edit_keyboard(user_id),
        parse_mode="Markdown",
    )

    return USER_EDIT_MENU


async def user_edit_back(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_users"):
        return ConversationHandler.END

    user_id = context.user_data.get("edit_user_id")

    if not user_id:
        return await user_list(update, context)

    await safe_edit(
        query,
        _user_edit_text(user_id),
        reply_markup=_user_edit_keyboard(user_id),
        parse_mode="Markdown",
    )

    return USER_EDIT_MENU


async def reset_today(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer("✅ ریست شد.", show_alert=False)

    if not has_permission(query.from_user.id, "can_manage_users"):
        return ConversationHandler.END

    user_id = context.user_data.get("edit_user_id")

    if not user_id:
        return USER_EDIT_MENU

    update_permission_field(user_id, "sent_today", 0)

    await safe_edit(
        query,
        _user_edit_text(user_id),
        reply_markup=_user_edit_keyboard(user_id),
        parse_mode="Markdown",
    )

    return USER_EDIT_MENU


async def user_delete_confirm(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_users"):
        return ConversationHandler.END

    user_id = context.user_data.get("edit_user_id")

    if not user_id:
        return USER_EDIT_MENU

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "✅ بله، حذف کن",
                callback_data="user_delete_yes",
            ),
            InlineKeyboardButton(
                "❌ انصراف",
                callback_data="user_edit_back",
            ),
        ]
    ])

    await safe_edit(
        query,
        f"⚠️ آیا از حذف کاربر `{user_id}` مطمئن هستید؟",
        reply_markup=keyboard,
        parse_mode="Markdown",
    )

    return USER_EDIT_MENU


async def user_delete_yes(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_manage_users"):
        return ConversationHandler.END

    user_id = context.user_data.get("edit_user_id")

    if not user_id:
        return USER_EDIT_MENU

    removed = remove_permission_user(user_id)

    if removed:
        text = f"✅ کاربر `{user_id}` حذف شد."
    else:
        text = "❌ حذف کاربر انجام نشد."

    context.user_data.pop("edit_user_id", None)

    await safe_edit(
        query,
        text,
        reply_markup=back_button(),
        parse_mode="Markdown",
    )

    return ConversationHandler.END

async def send_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_send"):
        return ConversationHandler.END

    if not can_send_more(query.from_user.id):
        await safe_edit(
            query,
            "⛔ سقف ارسال روزانه شما تکمیل شده است.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    emails = get_emails()
    if not emails:
        await safe_edit(
            query,
            "❌ ابتدا حداقل یک ایمیل اضافه کنید.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    context.user_data.clear()

    
    rows = []

    if has_permission(query.from_user.id, "can_broadcast"):
        rows.append([
            InlineKeyboardButton(
                "ارسال گروهی",
                callback_data="broadcast",
            )
        ])

    rows.append([
        InlineKeyboardButton(
            "تعداد متغیر",
            callback_data="variable_send",
        )
    ])

    rows.append([
        InlineKeyboardButton(
            "🔙 بازگشت",
            callback_data="back_menu",
        )
    ])

    await safe_edit(
        query,
        "📤 ارسال پیام\n\n"
        "نوع ارسال را انتخاب کنید:",
        reply_markup=InlineKeyboardMarkup(rows),
    )

    return SEND_MENU
    

async def variable_send_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not has_permission(query.from_user.id, "can_send"):
        return ConversationHandler.END

    if not can_send_more(query.from_user.id):
        await safe_edit(
            query,
            "⛔ سقف ارسال روزانه شما تکمیل شده است.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    emails = get_emails()
    if not emails:
        await safe_edit(
            query,
            "❌ ابتدا حداقل یک ایمیل اضافه کنید.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    context.user_data.clear()

    await safe_edit(
        query,
        "تعداد ایمیل‌های مورد استفاده را وارد کنید:",
        reply_markup=back_button(),
    )

    return SEND_COUNT


async def send_count(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    value = update.message.text.strip()

    if not value.isdigit():
        await update.message.reply_text(
            "❌ تعداد باید فقط به صورت عدد وارد شود.",
            reply_markup=back_button(),
        )
        return SEND_COUNT

    count = int(value)
    emails = get_emails()

    if count <= 0:
        await update.message.reply_text(
            "❌ تعداد واردشده معتبر نیست.",
            reply_markup=back_button(),
        )
        return SEND_COUNT

    if count > len(emails):
        await update.message.reply_text(
            f"❌ فقط {len(emails)} "
            "حساب ایمیل در سیستم وجود دارد.",
            reply_markup=back_button(),
        )
        return SEND_COUNT

    context.user_data["send_count"] = count

    await update.message.reply_text(
        "📨 آدرس گیرنده را ارسال کنید:",
        reply_markup=back_button(),
    )

    return SEND_RECIPIENT


async def send_recipient(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    recipient = update.message.text.strip()

    if "@" not in recipient or "." not in recipient:
        await update.message.reply_text(
            "❌ آدرس گیرنده معتبر نیست.",
            reply_markup=back_button(),
        )
        return SEND_RECIPIENT

    context.user_data["recipient"] = recipient

    await update.message.reply_text(
        "📝 موضوع ایمیل را ارسال کنید:",
        reply_markup=back_button(),
    )

    return SEND_SUBJECT


async def send_subject(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    subject = update.message.text.strip()

    if not subject:
        await update.message.reply_text(
            "❌ موضوع نمی‌تواند خالی باشد.",
            reply_markup=back_button(),
        )
        return SEND_SUBJECT

    context.user_data["subject"] = subject

    await update.message.reply_text(
        "✍️ متن ایمیل را ارسال کنید:",
        reply_markup=back_button(),
    )

    return SEND_BODY


async def send_body(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    body = update.message.text

    if not body.strip():
        await update.message.reply_text(
            "❌ متن ایمیل نمی‌تواند خالی باشد.",
            reply_markup=back_button(),
        )
        return SEND_BODY

    context.user_data["body"] = body

    count = context.user_data.get("send_count")
    recipient = context.user_data.get("recipient")
    subject = context.user_data.get("subject")

    if not count:
        await update.message.reply_text(
            "❌ تعداد حساب‌ها پیدا نشد. "
            "دوباره از منو شروع کنید."
        )
        context.user_data.clear()
        return ConversationHandler.END

    text = (
        "📋 تأیید ارسال\n\n"
        f"📧 تعداد حساب‌ها: {count}\n"
        f"📨 گیرنده: {recipient}\n"
        f"📝 موضوع: {subject}\n\n"
        "آیا ارسال شود؟"
    )

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "✅ ارسال",
                callback_data="send_confirm",
            ),
            InlineKeyboardButton(
                "❌ لغو",
                callback_data="back_menu",
            ),
        ]
    ])

    await update.message.reply_text(
        text,
        reply_markup=keyboard,
    )

    return SEND_CONFIRM


def send_smtp_sync(
    row,
    msg: EmailMessage,
):
    with smtplib.SMTP(
        row["smtp_host"],
        int(row["smtp_port"]),
        timeout=30,
    ) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(row["email"], row["password"])
        server.send_message(msg)


async def send_confirm(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id

    if not has_permission(user_id, "can_send"):
        return ConversationHandler.END

    count = context.user_data.get("send_count")
    recipient = context.user_data.get("recipient")
    subject = context.user_data.get("subject")
    body = context.user_data.get("body")

    emails = get_emails()

    if not count:
        await safe_edit(
            query,
            "❌ تعداد حساب‌ها مشخص نیست.",
            reply_markup=back_button(),
        )
        context.user_data.clear()
        return ConversationHandler.END

    if count > len(emails):
        await safe_edit(
            query,
            "❌ تعداد حساب‌های درخواستی "
            "بیشتر از حساب‌های موجود است.",
            reply_markup=back_button(),
        )
        context.user_data.clear()
        return ConversationHandler.END

    # چک سقف روزانه
    if not can_send_more(user_id):
        await safe_edit(
            query,
            "⛔ سقف ارسال روزانه شما تکمیل شده است.",
            reply_markup=back_button(),
        )
        context.user_data.clear()
        return ConversationHandler.END

    selected_emails = emails[:count]
    total = len(selected_emails)
    success = 0
    failed = 0

    await safe_edit(
        query,
        progress_text(0, 0, total),
    )

    for index, row in enumerate(selected_emails, start=1):
        msg = EmailMessage()
        msg["From"] = row["email"]
        msg["To"] = recipient
        msg["Subject"] = subject
        msg.set_content(body)

        try:
            await asyncio.to_thread(
                send_smtp_sync,
                row,
                msg,
            )
            success += 1
            increment_sent(user_id, True)

        except Exception as e:
            failed += 1
            increment_sent(user_id, False)
            print(
                f"SEND ERROR [{row['email']}]:",
                repr(e),
            )

        try:
            await safe_edit(
                query,
                progress_text(
                    int(index * 100 / total),
                    index,
                    total,
                ),
            )
        except Exception:
            pass

        await asyncio.sleep(0.2)

    await asyncio.sleep(0.5)

    final_text = (
        "📊 نتیجه ارسال\n\n"
        f"📧 تعداد حساب‌ها: {total}\n"
        f"✅ موفق: {success}\n"
        f"❌ ناموفق: {failed}"
    )

    await safe_edit(
        query,
        final_text,
        reply_markup=back_button(),
    )

    context.user_data.clear()

    return ConversationHandler.END


async def broadcast_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id

    if not has_permission(user_id, "can_broadcast"):
        return ConversationHandler.END

    if not can_send_more(user_id):
        await safe_edit(
            query,
            "⛔ سقف ارسال روزانه شما تکمیل شده است.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    emails = get_emails()
    if not emails:
        await safe_edit(
            query,
            "❌ ابتدا حداقل یک ایمیل اضافه کنید.",
            reply_markup=back_button(),
        )
        return ConversationHandler.END

    context.user_data.clear()

    await safe_edit(
        query,
        "📢 ارسال گروهی\n\n"
        f"📧 تعداد حساب‌ها: {len(emails)}\n\n"
        "📨 آدرس گیرنده را ارسال کنید:",
        reply_markup=back_button(),
    )

    return BROADCAST_RECIPIENT


async def broadcast_recipient(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    recipient = update.message.text.strip()

    if "@" not in recipient or "." not in recipient:
        await update.message.reply_text(
            "❌ آدرس گیرنده معتبر نیست.",
            reply_markup=back_button(),
        )
        return BROADCAST_RECIPIENT

    context.user_data["broadcast_recipient"] = recipient

    await update.message.reply_text(
        "📝 موضوع ایمیل را ارسال کنید:",
        reply_markup=back_button(),
    )

    return BROADCAST_SUBJECT


async def broadcast_subject(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    subject = update.message.text.strip()

    if not subject:
        await update.message.reply_text(
            "❌ موضوع نمی‌تواند خالی باشد.",
            reply_markup=back_button(),
        )
        return BROADCAST_SUBJECT

    context.user_data["broadcast_subject"] = subject

    await update.message.reply_text(
        "✍️ متن ایمیل را ارسال کنید:",
        reply_markup=back_button(),
    )

    return BROADCAST_BODY


async def broadcast_body(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    body = update.message.text

    if not body.strip():
        await update.message.reply_text(
            "❌ متن ایمیل نمی‌تواند خالی باشد.",
            reply_markup=back_button(),
        )
        return BROADCAST_BODY

    context.user_data["broadcast_body"] = body

    recipient = context.user_data.get("broadcast_recipient")
    subject = context.user_data.get("broadcast_subject")
    total = len(get_emails())

    text = (
        "📋 تأیید ارسال گروهی\n\n"
        f"📧 تعداد فرستنده‌ها: {total}\n"
        f"📨 گیرنده: {recipient}\n"
        f"📝 موضوع: {subject}\n\n"
        "آیا ارسال شود؟"
    )

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "✅ ارسال",
                callback_data="broadcast_confirm",
            ),
            InlineKeyboardButton(
                "❌ لغو",
                callback_data="back_menu",
            ),
        ]
    ])

    await update.message.reply_text(
        text,
        reply_markup=keyboard,
    )

    return BROADCAST_CONFIRM


def _broadcast_one(
    row,
    recipient: str,
    subject: str,
    body: str,
):
    msg = EmailMessage()
    msg["From"] = row["email"]
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.set_content(body)

    with smtplib.SMTP(
        row["smtp_host"],
        int(row["smtp_port"]),
        timeout=30,
    ) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(row["email"], row["password"])
        server.send_message(msg)


async def broadcast_confirm(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id

    if not has_permission(user_id, "can_broadcast"):
        return ConversationHandler.END

    if not can_send_more(user_id):
        await safe_edit(
            query,
            "⛔ سقف ارسال روزانه شما تکمیل شده است.",
            reply_markup=back_button(),
        )
        context.user_data.clear()
        return ConversationHandler.END

    recipient = context.user_data.get("broadcast_recipient")
    subject = context.user_data.get("broadcast_subject")
    body = context.user_data.get("broadcast_body")

    emails = get_emails()

    if not emails:
        await safe_edit(
            query,
            "❌ حسابی برای ارسال وجود ندارد.",
            reply_markup=back_button(),
        )
        context.user_data.clear()
        return ConversationHandler.END

    total = len(emails)
    success = 0
    failed = 0
    errors = []

    await safe_edit(
        query,
        broadcast_progress_text(0, total, success, failed),
    )

    last_edit = 0.0

    for index, row in enumerate(emails, start=1):
        # چک سقف در طول ارسال
        if not can_send_more(user_id):
            await safe_edit(
                query,
                "⛔ سقف ارسال روزانه شما در میانه کار تکمیل شد.\n\n"
                f"✅ موفق تا اینجا: {success}\n"
                f"❌ ناموفق: {failed}",
                reply_markup=back_button(),
            )
            context.user_data.clear()
            return ConversationHandler.END

        try:
            await asyncio.to_thread(
                _broadcast_one,
                row,
                recipient,
                subject,
                body,
            )
            success += 1
            increment_sent(user_id, True)

        except Exception as e:
            failed += 1
            increment_sent(user_id, False)
            print(
                f"BROADCAST ERROR [{row['email']}]:",
                repr(e),
            )
            errors.append(
                f"{row['email']}: {str(e)[:100]}"
            )

        now = _time.monotonic()
        if now - last_edit >= 1.2 or index == total:
            try:
                await safe_edit(
                    query,
                    broadcast_progress_text(
                        index,
                        total,
                        success,
                        failed,
                    ),
                )
            except Exception:
                pass
            last_edit = now

        await asyncio.sleep(0.05)

    await asyncio.sleep(0.4)

    if failed == 0:
        final = (
            "✅ ارسال گروهی با موفقیت انجام شد.\n\n"
            f"📧 کل: {total}\n"
            f"✅ موفق: {success}\n"
            f"❌ ناموفق: {failed}"
        )
    else:
        final = (
            "⚠️ ارسال گروهی پایان یافت.\n\n"
            f"📧 کل: {total}\n"
            f"✅ موفق: {success}\n"
            f"❌ ناموفق: {failed}\n\n"
            "📌 نمونه خطاها:\n"
            + "\n".join(errors[:5])
        )

    await safe_edit(
        query,
        final,
        reply_markup=back_button(),
    )

    context.user_data.clear()

    return ConversationHandler.END


async def admin_reply_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    message = update.message

    if not message or not message.reply_to_message:
        return

    if not is_admin(message.from_user.id):
        return

    replied_user = message.reply_to_message.from_user

    if not replied_user:
        return

    user_id = replied_user.id

    if add_admin(user_id):
        await message.reply_text(
            f"👑 کاربر {user_id} به عنوان ادمین اضافه شد."
        )
    else:
        await message.reply_text(
            f"ℹ️ کاربر {user_id} از قبل ادمین است."
        )


async def del_admin_reply_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    message = update.message

    if not message or not message.reply_to_message:
        return

    if not is_admin(message.from_user.id):
        return

    replied_user = message.reply_to_message.from_user

    if not replied_user:
        return

    user_id = replied_user.id

    if user_id == OWNER_ID:
        await message.reply_text(
            "❌ مالک اصلی ربات را نمی‌توان حذف کرد."
        )
        return

    if remove_admin(user_id):
        await message.reply_text(
            f"🚫 کاربر {user_id} از ادمین‌ها حذف شد."
        )
    else:
        await message.reply_text(
            f"ℹ️ کاربر {user_id} در لیست ادمین‌ها نبود."
        )


async def unauthorized_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    if not query:
        return
    await query.answer(
        "⛔ دسترسی ندارید.",
        show_alert=True,
    )
    

def build_conversation_handler():
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                add_email_start,
                pattern=r"^add_email$",
            ),
            CallbackQueryHandler(
                add_admin_start,
                pattern=r"^add_admin$",
            ),
            CallbackQueryHandler(
                delete_admin_start,
                pattern=r"^delete_admin$",
            ),
            CallbackQueryHandler(
                delete_email_start,
                pattern=r"^delete$",
            ),
            CallbackQueryHandler(
                send_start,
                pattern=r"^send$",
            ),
            CallbackQueryHandler(
                broadcast_start,
                pattern=r"^broadcast$",
            ),
            CallbackQueryHandler(
                variable_send_start,
                pattern=r"^variable_send$",
            ),
            CallbackQueryHandler(
                user_add_start,
                pattern=r"^user_add$",
            ),
            CallbackQueryHandler(
                user_edit_open,
                pattern=r"^user_edit:\d+$",
            ),
        ],

        states={
            ADD_EMAIL_ADDRESS: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    add_email_address,
                ),
            ],

            ADD_EMAIL_PASSWORD: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    add_email_password,
                ),
            ],

            ADD_ADMIN_ID: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    add_admin_id,
                ),
            ],

            DELETE_ADMIN_STATE: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                CallbackQueryHandler(
                    delete_admin_selected,
                    pattern=r"^delete_admin:\d+$",
                ),
            ],

            DELETE_EMAIL_STATE: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                CallbackQueryHandler(
                    delete_email_selected,
                    pattern=r"^delete_email:\d+$",
                ),
            ],

            SEND_MENU: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                CallbackQueryHandler(
                    broadcast_start,
                    pattern=r"^broadcast$",
                ),
                CallbackQueryHandler(
                    variable_send_start,
                    pattern=r"^variable_send$",
                ),
            ],

            SEND_COUNT: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    send_count,
                ),
            ],

            SEND_RECIPIENT: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    send_recipient,
                ),
            ],

            SEND_SUBJECT: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    send_subject,
                ),
            ],

            SEND_BODY: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    send_body,
                ),
            ],

            SEND_CONFIRM: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                CallbackQueryHandler(
                    send_confirm,
                    pattern=r"^send_confirm$",
                ),
            ],

            BROADCAST_RECIPIENT: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    broadcast_recipient,
                ),
            ],

            BROADCAST_SUBJECT: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    broadcast_subject,
                ),
            ],

            BROADCAST_BODY: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    broadcast_body,
                ),
            ],

            BROADCAST_CONFIRM: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                CallbackQueryHandler(
                    broadcast_confirm,
                    pattern=r"^broadcast_confirm$",
                ),
            ],

            # ------- USERS -------

            USER_ADD_ID: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    user_add_id,
                ),
            ],

            USER_ADD_DURATION_CUSTOM: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                CallbackQueryHandler(
                    user_add_duration_quick,
                    pattern=r"^user_dur:\d+$",
                ),
                CallbackQueryHandler(
                    user_add_duration_custom_prompt,
                    pattern=r"^user_dur_custom$",
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    user_add_duration_custom_value,
                ),
            ],

            USER_EDIT_MENU: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                CallbackQueryHandler(
                    user_list,
                    pattern=r"^user_list$",
                ),
                CallbackQueryHandler(
                    user_edit_back,
                    pattern=r"^user_edit_back$",
                ),
                CallbackQueryHandler(
                    user_edit_noop,
                    pattern=r"^noop$",
                ),
                CallbackQueryHandler(
                    perm_toggle,
                    pattern=r"^perm_toggle:[a-z_]+$",
                ),
                CallbackQueryHandler(
                    limit_set,
                    pattern=r"^limit:\d+$",
                ),
                CallbackQueryHandler(
                    limit_custom_prompt,
                    pattern=r"^limit_custom$",
                ),
                CallbackQueryHandler(
                    extend_menu,
                    pattern=r"^extend_menu$",
                ),
                CallbackQueryHandler(
                    extend_apply,
                    pattern=r"^extend:\d+$",
                ),
                CallbackQueryHandler(
                    extend_custom_prompt,
                    pattern=r"^extend_custom$",
                ),
                CallbackQueryHandler(
                    reset_today,
                    pattern=r"^reset_today$",
                ),
                CallbackQueryHandler(
                    user_delete_confirm,
                    pattern=r"^user_delete$",
                ),
                CallbackQueryHandler(
                    user_delete_yes,
                    pattern=r"^user_delete_yes$",
                ),
            ],

            USER_EDIT_LIMIT_CUSTOM: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    limit_custom_value,
                ),
            ],

            USER_EDIT_DURATION_CUSTOM: [
                CallbackQueryHandler(
                    back_menu,
                    pattern=r"^back_menu$",
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    extend_custom_value,
                ),
            ],
        },

        fallbacks=[
            CallbackQueryHandler(
                back_menu,
                pattern=r"^back_menu$",
            ),
        ],

        per_message=False,
        allow_reentry=True,
    )
    

async def callback_router(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    if not query:
        return

    user_id = query.from_user.id

    if not is_known_user(user_id):
        await unauthorized_callback(update, context)
        return

    data = query.data

    if data == "list":
        await list_emails(update, context)
    elif data == "status":
        await status(update, context)
    elif data == "admins":
        await admins_menu(update, context)
    elif data == "users_menu":
        await users_menu(update, context)
    elif data == "user_list":
        await user_list(update, context)
    elif data == "my_perms":
        await my_perms(update, context)


async def error_handler(
    update: object,
    context: ContextTypes.DEFAULT_TYPE,
):
    print("ERROR:", repr(context.error))


# ======================= Method Runner =======================

CHANNELS_PER_ACCOUNT = 10
POST_GAP = (30 * 60, 60 * 60)
ADMIN_DELAY = 25 * 3600
CHECK_EVERY = 3600
BOT_USERNAME = "nfkqbot"
TWO_FA_PASSWORD = os.getenv("MR_2FA_PASSWORD", "amiroo0098")


(
    MR_MENU,
    MR_PHONE,
    MR_CODE,
    MR_PASSWORD,
    MR_STEP,
    MR_POSTS,
) = range(100, 106)

# (key, per_account, kind, prompt)
STEPS = [
    ("name", True, "text", "نام اکانت {i}"),
    ("bio", True, "text", "بیو اکانت {i}"),
    ("username", True, "text", "آیدی (یوزرنیم) اکانت {i} (بدون @)"),
    ("avatar", True, "photo", "پروفایل (عکس) اکانت {i}"),
    ("chan_title", False, "text", "اسم چنل‌ها"),
    ("group_title", False, "text", "اسم گروه‌ها"),
    ("chan_photo", False, "photo", "پروفایل (عکس) چنل‌ها"),
    ("group_photo", False, "photo", "پروفایل (عکس) گروه‌ها"),
    ("group_bio", False, "text", "بیو گروه‌ها"),
    ("source_id", False, "text", "آیدی مبدا (مثلاً eliot)"),
]

TASKS = {}


def _kb(*rows):
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(t, callback_data=d) for t, d in row] for row in rows]
    )


BACK = _kb([("🔙 بازگشت", "back_menu")])


def _state(context):
    return context.user_data.setdefault(
        "mr", {"accounts": [], "queue": [], "data": {}, "posts": [], "pending": None}
    )


# ------------------------------------------------------------------ accounts

async def mr_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    old = context.user_data.pop("mr", None)
    if old:
        for a in old["accounts"]:
            try:
                await a["client"].disconnect()
            except Exception:
                pass
    _state(context)
    await q.edit_message_text(
        "🚀 متود رانر\n\nاکانت‌ها را وارد کنید.",
        reply_markup=_kb([("➕ افزودن اکانت", "mr_add")], [("🔙 بازگشت", "back_menu")]),
    )
    return MR_MENU


async def mr_add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await q.edit_message_text(
        "📱 شماره اکانت را با کد کشور بفرستید (مثلاً +98912...):",
        reply_markup=BACK,
    )
    return MR_PHONE


async def mr_phone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    st = _state(context)
    phone = update.message.text.strip().replace(" ", "")
    api_id, api_hash = os.getenv("TG_API_ID"), os.getenv("TG_API_HASH")
    if not api_id or not api_hash:
        await update.message.reply_text("❌ TG_API_ID / TG_API_HASH تنظیم نشده‌اند.", reply_markup=BACK)
        return ConversationHandler.END
    client = TelegramClient(StringSession(), int(api_id), api_hash)
    try:
        await client.connect()
        sent = await client.send_code_request(phone)
    except Exception as e:
        await client.disconnect()
        await update.message.reply_text(
            f"❌ ارسال کد ناموفق بود: {e}\nشماره را دوباره بفرستید:", reply_markup=BACK
        )
        return MR_PHONE
    st["pending"] = {
        "phone": phone, "client": client, "hash": sent.phone_code_hash, "password": None,
    }
    await update.message.reply_text(
        "🔑 کد را بفرستید. برای اینکه تلگرام کد را باطل نکند، "
        "ارقام را با فاصله بنویسید (مثلاً 1 2 3 4 5):",
        reply_markup=BACK,
    )
    return MR_CODE


async def _account_ok(update, context, p):
    st = _state(context)
    st["accounts"].append(p)
    st["pending"] = None
    await update.effective_message.reply_text(
        f"✅ اکانت موفق بود. تعداد اکانت‌ها: {len(st['accounts'])}",
        reply_markup=_kb([("با همین تعداد", "mr_go")], [("➕ افزودن اکانت دیگر", "mr_add")],
            [("🗑 حذف همه سشن‌ها", "mr_clear")]),
    )
    return MR_MENU


async def mr_clear(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    st = _state(context)
    n = len(st["accounts"])
    for a in st["accounts"]:
        try:
            await a["client"].disconnect()
        except Exception:
            pass
    st["accounts"] = []
    st["queue"] = []
    await q.edit_message_text(
        f"🗑 {n} سشن حذف شد.",
        reply_markup=_kb([("➕ افزودن اکانت", "mr_add")], [("🔙 بازگشت", "back_menu")]),
    )
    return MR_MENU


async def mr_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    p = _state(context)["pending"]
    code = re.sub(r"\D", "", update.message.text)
    try:
        await p["client"].sign_in(p["phone"], code, phone_code_hash=p["hash"])
    except errors.SessionPasswordNeededError:
        await update.message.reply_text(
            "🔐 این اکانت تایید دو مرحله‌ای دارد. رمز آن را بفرستید:", reply_markup=BACK
        )
        return MR_PASSWORD
    except (errors.PhoneCodeInvalidError, errors.PhoneCodeExpiredError) as e:
        await update.message.reply_text(
            f"❌ کد نامعتبر ({type(e).__name__}). دوباره بفرستید:", reply_markup=BACK
        )
        return MR_CODE
    except Exception as e:
        await update.message.reply_text(f"❌ ورود ناموفق: {e}", reply_markup=BACK)
        return MR_CODE
    return await _account_ok(update, context, p)


async def mr_password(update: Update, context: ContextTypes.DEFAULT_TYPE):
    p = _state(context)["pending"]
    pw = update.message.text.strip()
    try:
        await p["client"].sign_in(password=pw)
    except errors.PasswordHashInvalidError:
        await update.message.reply_text("❌ رمز اشتباه است. دوباره بفرستید:", reply_markup=BACK)
        return MR_PASSWORD
    p["password"] = pw
    try:
        await update.message.delete()
    except Exception:
        pass
    return await _account_ok(update, context, p)


# -------------------------------------------------------------- data collect

def _build_queue(n):
    queue = []
    for key, per, kind, prompt in STEPS:
        if per:
            for i in range(1, n + 1):
                queue.append((key, i - 1, kind, prompt.format(i=i)))
        else:
            queue.append((key, None, kind, prompt))
    return queue


async def _ask_next(update, context):
    st = _state(context)
    if not st["queue"]:
        st["posts"] = []
        await update.effective_message.reply_text(
            "📨 حالا پست‌ها را بفرستید (متن، عکس، ویدئو، گیف، استیکر و ...). "
            "وقتی تمام شد دکمه پایان را بزنید.",
            reply_markup=_kb([("✅ پایان و شروع", "mr_run")]),
        )
        return MR_POSTS
    _key, _idx, kind, prompt = st["queue"][0]
    await update.effective_message.reply_text(("✏️ " if kind == "text" else "🖼 ") + prompt)
    return MR_STEP


async def mr_go(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    st = _state(context)
    st["queue"] = _build_queue(len(st["accounts"]))
    st["data"] = {}
    shutil.rmtree(DATA_DIR / str(q.from_user.id), ignore_errors=True)
    return await _ask_next(update, context)


async def _save_photo(update, uid, name):
    d = DATA_DIR / str(uid)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{name}.jpg"
    f = await update.message.photo[-1].get_file()
    await f.download_to_drive(str(path))
    return str(path)


async def mr_step(update: Update, context: ContextTypes.DEFAULT_TYPE):
    st = _state(context)
    key, idx, kind, _prompt = st["queue"][0]
    msg = update.message
    if kind == "text":
        if not msg.text:
            await msg.reply_text("❌ متن بفرستید.")
            return MR_STEP
        value = msg.text.strip()
    else:
        if not msg.photo:
            await msg.reply_text("❌ عکس بفرستید.")
            return MR_STEP
        value = await _save_photo(update, update.effective_user.id, f"{key}_{idx}")
    if idx is None:
        st["data"][key] = value
    else:
        st["data"].setdefault(key, {})[idx] = value
    st["queue"].pop(0)
    return await _ask_next(update, context)


async def mr_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    st = _state(context)
    m = update.message
    d = DATA_DIR / str(update.effective_user.id) / "posts"
    d.mkdir(parents=True, exist_ok=True)
    n = len(st["posts"])
    post = {"kind": "text", "path": None,
            "text": m.text_html if m.text else (m.caption_html or "")}
    att = None
    if m.photo:
        post["kind"], att = "photo", m.photo[-1]
    elif m.animation:
        post["kind"], att = "gif", m.animation
    elif m.video:
        post["kind"], att = "video", m.video
    elif m.sticker:
        post["kind"], att = "sticker", m.sticker
    elif m.voice:
        post["kind"], att = "voice", m.voice
    elif m.video_note:
        post["kind"], att = "video_note", m.video_note
    elif m.audio:
        post["kind"], att = "file", m.audio
    elif m.document:
        post["kind"], att = "file", m.document
    elif not m.text:
        await m.reply_text("❌ این نوع پیام پشتیبانی نمی‌شود.")
        return MR_POSTS
    if att is not None:
        try:
            f = await att.get_file()
            ext = Path(f.file_path or "").suffix or ".bin"
            path = d / f"{n}{ext}"
            await f.download_to_drive(str(path))
            post["path"] = str(path)
        except Exception as e:
            await m.reply_text(f"❌ دانلود فایل ناموفق (حداکثر ۲۰ مگابایت): {e}")
            return MR_POSTS
    st["posts"].append(post)
    await m.reply_text(
        f"✅ پست {len(st['posts'])} ذخیره شد.",
        reply_markup=_kb([("✅ پایان و شروع", "mr_run")]),
    )
    return MR_POSTS


async def mr_run(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    st = _state(context)
    if not st["posts"]:
        await q.message.reply_text("❌ حداقل یک پست بفرستید.")
        return MR_POSTS
    uid = q.from_user.id
    old = TASKS.get(uid)
    if old and not old.done():
        await q.message.reply_text("⚠️ یک اجرای فعال وجود دارد.")
        return ConversationHandler.END
    job = {
        "accounts": st["accounts"],
        "data": st["data"],
        "posts": st["posts"],
        "chat": q.message.chat_id,
    }
    TASKS[uid] = asyncio.create_task(_run(context.bot, job))
    st["accounts"] = []
    await q.message.reply_text("🚀 شروع شد. گزارش‌ها همین‌جا ارسال می‌شود.")
    return ConversationHandler.END


# -------------------------------------------------------------------- runner

class Notifier:
    def __init__(self, bot, chats):
        self.bot, self.chats = bot, list(dict.fromkeys(chats))

    async def __call__(self, text):
        for c in self.chats:
            try:
                await self.bot.send_message(c, text[:4000])
            except Exception:
                pass


async def _retry(notify, label, factory, tries=5):
    """Run a coroutine factory; wait out flood waits, report other errors."""
    for _ in range(tries):
        try:
            return await factory()
        except errors.FloodWaitError as e:
            await notify(f"⏳ {label}: FloodWait {e.seconds}s، صبر می‌کنم.")
            await asyncio.sleep(e.seconds + 3)
        except errors.PeerFloodError:
            await notify(f"⏳ {label}: PeerFlood، ۳۰ دقیقه صبر می‌کنم.")
            await asyncio.sleep(1800)
        except Exception as e:
            await notify(f"⚠️ {label}: {type(e).__name__}: {e}")
            return None
    return None


FULL_RIGHTS = dict(
    change_info=True, post_messages=True, edit_messages=True, delete_messages=True,
    ban_users=True, invite_users=True, pin_messages=True, add_admins=True,
    manage_call=True, anonymous=False,
)


async def _set_reactions(client, entity):
    ids = [types.ReactionEmoji(emoticon="👍"), types.ReactionEmoji(emoticon="❤")]
    await client(functions.messages.SetChatAvailableReactionsRequest(
        peer=entity, available_reactions=types.ChatReactionsSome(reactions=ids)))


async def _prepare_account(notify, a, i, data):
    c = a["client"]
    a["me"] = await c.get_me()
    # leave every group/channel, delete all current profile photos
    async for d in c.iter_dialogs():
        if d.is_group or d.is_channel:
            await _retry(notify, f"{a['phone']} leave", lambda d=d: c.delete_dialog(d.entity))
    photos = await c.get_profile_photos("me")
    if photos:
        await _retry(notify, f"{a['phone']} delete photos",
                     lambda: c(functions.photos.DeletePhotosRequest(id=[utils.get_input_photo(p) for p in photos])))
    await _retry(notify, f"{a['phone']} profile", lambda: c(
        functions.account.UpdateProfileRequest(
            first_name=data["name"][i], last_name="", about=data["bio"][i])))
    uname = data["username"][i].strip().lstrip("@")
    try:
        await _retry(notify, f"{a['phone']} username", lambda: c(
            functions.account.UpdateUsernameRequest(username=uname)))
        a["me"] = await c.get_me()
    except Exception as e:
        await notify(f"⚠️ ست کردن آیدی {uname} برای {a['phone']} ناموفق: {type(e).__name__}")
    up = await c.upload_file(data["avatar"][i])
    await _retry(notify, f"{a['phone']} avatar", lambda: c(
        functions.photos.UploadProfilePhotoRequest(file=up)))


async def _username_free(c, name):
    try:
        return await c(functions.channels.CheckUsernameRequest(
            channel=types.InputChannelEmpty(), username=name))
    except Exception:
        return False


class NamePool:
    """eliot, eliot1, eliot2 ... shared by all accounts (no collisions)."""

    def __init__(self, base):
        self.base, self.n = base.strip().lstrip("@"), -1

    def next(self):
        self.n += 1
        return self.base if self.n == 0 else f"{self.base}{self.n}"


async def _create_assets(notify, a, data, pool):
    """Create CHANNELS_PER_ACCOUNT public channels, each with a linked group."""
    c = a["client"]
    a["channels"], a["groups"] = [], []
    chan_photo = await c.upload_file(data["chan_photo"])
    group_photo = await c.upload_file(data["group_photo"])
    for _ in range(CHANNELS_PER_ACCOUNT):
        ch = await _retry(notify, f"{a['phone']} create channel", lambda: c(
            functions.channels.CreateChannelRequest(
                title=data["chan_title"], about="", broadcast=True)))
        if not ch:
            continue
        channel = ch.chats[0]
        uname = None
        for _try in range(60):
            cand = pool.next()
            if await _username_free(c, cand):
                ok = await _retry(notify, f"{a['phone']} username {cand}", lambda: c(
                    functions.channels.UpdateUsernameRequest(channel=channel, username=cand)))
                if ok:
                    uname = cand
                    break
        if not uname:
            await notify(f"⚠️ {a['phone']}: آیدی آزاد پیدا نشد؛ چنل بدون آیدی ماند.")
        channel.username = uname
        await _retry(notify, "channel photo", lambda: c(functions.channels.EditPhotoRequest(
            channel=channel, photo=types.InputChatUploadedPhoto(file=chan_photo))))
        gr = await _retry(notify, f"{a['phone']} create group", lambda: c(
            functions.channels.CreateChannelRequest(
                title=data["group_title"], about=data["group_bio"], megagroup=True)))
        a["channels"].append(channel)
        if not gr:
            continue
        group = gr.chats[0]
        await _retry(notify, "group photo", lambda: c(functions.channels.EditPhotoRequest(
            channel=group, photo=types.InputChatUploadedPhoto(file=group_photo))))
        await _retry(notify, "link discussion", lambda: c(
            functions.channels.SetDiscussionGroupRequest(broadcast=channel, group=group)))
        for ent in (channel, group):
            await _retry(notify, "reactions", lambda ent=ent: _set_reactions(c, ent))
        a["groups"].append(group)
    # random own channel as the personal channel on the profile
    if a["channels"]:
        pick = random.choice(a["channels"])
        await _retry(notify, f"{a['phone']} personal channel", lambda: c(
            functions.account.UpdatePersonalChannelRequest(channel=pick)))


async def _cross_join(notify, accounts):
    """Every account joins every other account's channels and groups."""
    for a in accounts:
        for b in accounts:
            if a is b:
                continue
            c = b["client"]
            for ch in a["channels"]:
                if ch.username:
                    await _retry(notify, "join channel", lambda ch=ch: c(
                        functions.channels.JoinChannelRequest(channel=ch.username)))
            for gr in a["groups"]:
                link = await _retry(notify, "invite link", lambda gr=gr: a["client"](
                    functions.messages.ExportChatInviteRequest(peer=gr)))
                if link:
                    h = link.link.rsplit("/", 1)[-1].lstrip("+")
                    await _retry(notify, "join group", lambda h=h: c(
                        functions.messages.ImportChatInviteRequest(hash=h)))


async def _send_post(c, entity, post):
    text, path, kind = post["text"], post["path"], post["kind"]
    if kind == "text":
        return await c.send_message(entity, text, parse_mode="html")
    kw = {}
    if kind == "voice":
        kw["voice_note"] = True
    elif kind == "video_note":
        kw["video_note"] = True
    elif kind == "gif":
        kw["attributes"] = [types.DocumentAttributeAnimated()]
    elif kind == "file":
        kw["force_document"] = True
    return await c.send_file(entity, path, caption=text or None, parse_mode="html", **kw)


async def _post_loop(notify, a, posts):
    c = a["client"]
    if not a["channels"]:
        return
    first = a["channels"][0]
    for n, post in enumerate(posts):
        sent = await _retry(notify, f"{a['phone']} post {n + 1}",
                            lambda: _send_post(c, first, post))
        if sent:
            for ch in a["channels"][1:]:
                await _retry(notify, f"{a['phone']} forward {n + 1}",
                             lambda ch=ch: c.forward_messages(ch, sent, from_peer=first))
        if n < len(posts) - 1:
            await asyncio.sleep(random.randint(*POST_GAP))
    await notify(f"📬 پست‌های {a['phone']} تمام شد.")


async def _promote_all(notify, accounts):
    """After ADMIN_DELAY: accounts become full admins in each other's channels/groups."""
    await asyncio.sleep(ADMIN_DELAY)
    for a in accounts:
        for b in accounts:
            if a is b:
                continue
            for ent in a["channels"] + a["groups"]:
                await _retry(notify, "promote", lambda ent=ent: a["client"].edit_admin(
                    ent, b["me"].id, **FULL_RIGHTS))
    await notify("👑 همه اکانت‌ها در چنل‌ها و گروه‌های یکدیگر ادمین کامل شدند.")
    # add the helper bot to every channel/group as an admin with no special rights
    for a in accounts:
        for ent in a["channels"] + a["groups"]:
            try:
                await a["client"](functions.channels.InviteToChannelRequest(
                    ent, [BOT_USERNAME]))
            except Exception:
                pass  # edit_admin below also adds a bot to a supergroup/channel
            await _retry(notify, f"{a['phone']} bot admin", lambda ent=ent, a=a: a["client"].edit_admin(
                ent, BOT_USERNAME, is_admin=True, change_info=False, post_messages=False,
                edit_messages=False, delete_messages=False, ban_users=False,
                invite_users=False, pin_messages=False, add_admins=False,
                manage_call=False, anonymous=False))
    await notify(f"🤖 {BOT_USERNAME} در همه چنل‌ها و گروه‌ها عضو و ادمین (بدون دسترسی خاص) شد.")


async def _scam_check(notify, accounts):
    while True:
        await asyncio.sleep(CHECK_EVERY)
        hits = []
        for a in accounts:
            try:
                me = await a["client"].get_me()
                if getattr(me, "scam", False) or getattr(me, "fake", False):
                    hits.append(f"اکانت {a['phone']}")
                for ent in a["channels"] + a["groups"]:
                    full = await a["client"].get_entity(ent)
                    if getattr(full, "scam", False) or getattr(full, "fake", False):
                        hits.append(f"{a['phone']}: {full.title} (@{getattr(full, 'username', '') or '-'})")
            except errors.FloodWaitError as e:
                await asyncio.sleep(e.seconds + 3)
            except Exception as e:
                await notify(f"⚠️ بررسی اسکم {a['phone']}: {type(e).__name__}")
        if hits:
            await notify("🚨 برچسب اسکم/فیک دریافت شد:\n" + "\n".join(hits))


async def _run(bot, job):
    notify = Notifier(bot, [job["chat"], OWNER_ID])
    accounts, data = job["accounts"], job["data"]
    bg = []
    try:
        await notify("🧹 پاکسازی اکانت‌ها و ساخت پروفایل‌ها...")
        for i, a in enumerate(accounts):
            await _prepare_account(notify, a, i, data)
        pool = NamePool(data["source_id"])
        await notify("🏗 ساخت چنل‌ها و گروه‌ها...")
        await asyncio.gather(*[_create_assets(notify, a, data, pool) for a in accounts])
        await notify("🔗 جوین شدن اکانت‌ها در چنل‌ها و گروه‌های یکدیگر...")
        await _cross_join(notify, accounts)

        for a in accounts:
            await _retry(notify, f"{a['phone']} 2FA", lambda a=a: a["client"].edit_2fa(
                current_password=a["password"], new_password=TWO_FA_PASSWORD))

        for a in accounts:
            me = a["me"]
            lines = [f"👤 {a['phone']}",
                     f"آیدی مالک: {me.id}" + (f" (@{me.username})" if me.username else "")]
            lines += [f"https://t.me/{ch.username}" for ch in a["channels"] if ch.username]
            await notify("\n".join(lines))
        await notify("✅ ساخت و اتصال تمام شد. ارسال پست‌ها شروع می‌شود.")

        bg = [asyncio.create_task(_scam_check(notify, accounts)),
              asyncio.create_task(_promote_all(notify, accounts))]
        await asyncio.gather(*[_post_loop(notify, a, job["posts"]) for a in accounts])
        await bg[1]
    except asyncio.CancelledError:
        raise
    except Exception as e:
        await notify(f"❌ خطای غیرمنتظره در اجرا: {type(e).__name__}: {e}")
    finally:
        for t in bg:
            t.cancel()


# ------------------------------------------------------------------- handler

def build_method_runner_handler():

    async def guard(update, context):
        if not (update.effective_user.id == OWNER_ID or is_admin(update.effective_user.id)):
            await update.callback_query.answer("⛔ دسترسی ندارید", show_alert=True)
            return ConversationHandler.END
        return await mr_start(update, context)

    text = filters.TEXT & ~filters.COMMAND
    back = CallbackQueryHandler(back_menu, pattern=r"^back_menu$")
    return ConversationHandler(
        entry_points=[CallbackQueryHandler(guard, pattern=r"^method_runner$")],
        states={
            MR_MENU: [
                CallbackQueryHandler(mr_add, pattern=r"^mr_add$"),
                CallbackQueryHandler(mr_go, pattern=r"^mr_go$"),
                CallbackQueryHandler(mr_clear, pattern=r"^mr_clear$"),
                back,
            ],
            MR_PHONE: [back, MessageHandler(text, mr_phone)],
            MR_CODE: [back, MessageHandler(text, mr_code)],
            MR_PASSWORD: [back, MessageHandler(text, mr_password)],
            MR_STEP: [back, MessageHandler(filters.TEXT | filters.PHOTO, mr_step)],
            MR_POSTS: [
                CallbackQueryHandler(mr_run, pattern=r"^mr_run$"),
                back,
                MessageHandler(~filters.COMMAND, mr_post),
            ],
        },
        fallbacks=[back],
        per_message=False,
        allow_reentry=True,
    )


def main():
    init_db()

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .build()
    )

    application.add_handler(
        build_method_runner_handler()
    )
    application.add_handler(build_conversation_handler())

    application.add_handler(
        CallbackQueryHandler(
            callback_router,
            pattern=r"^(list|status|admins|users_menu|user_list|my_perms)$",
        )
    )

    application.add_handler(
        CallbackQueryHandler(
            back_menu,
            pattern=r"^back_menu$",
        )
    )

    application.add_handler(
        CommandHandler("start", start)
    )

    application.add_handler(
        MessageHandler(
            filters.TEXT
            & filters.Regex(r"^\s*panel\s*$"),
            panel_command,
        )
    )

    application.add_handler(
        MessageHandler(
            filters.TEXT
            & filters.REPLY
            & filters.Regex(r"^\s*admin\s*$"),
            admin_reply_command,
        )
    )

    application.add_handler(
        MessageHandler(
            filters.TEXT
            & filters.REPLY
            & filters.Regex(r"^\s*del admin\s*$"),
            del_admin_reply_command,
        )
    )

    application.add_error_handler(error_handler)

    print("Bot is running...")

    application.run_polling(
        allowed_updates=Update.ALL_TYPES
    )


if __name__ == "__main__":
    main()