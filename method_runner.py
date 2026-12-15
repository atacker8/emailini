"""Method Runner: Telethon-based setup of the user's own Telegram accounts.

Flow (all inside the bot, owner/admin only):
  1. add accounts (phone -> code -> optional 2FA password)
  2. collect names, bios, avatars, channel/group info, source id, posts
  3. run: clean accounts, create channels + linked groups, cross-join,
     post with random 30-60 min spacing, report to the owner,
     promote accounts to full admins after 25 h, hourly scam check.
"""

import asyncio
import os
import random
import re
import shutil
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    CallbackQueryHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

from telethon import TelegramClient, errors, functions, types, utils
from telethon.sessions import StringSession

CHANNELS_PER_ACCOUNT = 10
POST_GAP = (30 * 60, 60 * 60)
ADMIN_DELAY = 25 * 3600
CHECK_EVERY = 3600
TWO_FA_PASSWORD = os.getenv("MR_2FA_PASSWORD", "amiroo0098")
DATA_DIR = Path(__file__).resolve().parent / "mr_data"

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
        reply_markup=_kb([("با همین تعداد", "mr_go")], [("➕ افزودن اکانت دیگر", "mr_add")]),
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
    owner = os.getenv("_MR_OWNER")
    notify = Notifier(bot, [job["chat"], int(owner) if owner else job["chat"]])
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

def build_method_runner_handler(back_menu, is_allowed, owner_id):
    os.environ["_MR_OWNER"] = str(owner_id)

    async def guard(update, context):
        if not is_allowed(update.effective_user.id):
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
