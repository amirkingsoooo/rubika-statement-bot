import os
import re
import time
import json
import sqlite3
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

# -------------------- تنظیمات محرمانه از محیط هاست --------------------
TOKEN = os.getenv("RUBIKA_TOKEN", "").strip()
ADMIN_IDS = {x.strip() for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "").strip()
POLL_SECONDS = float(os.getenv("POLL_SECONDS", "1.5"))
DB_PATH = os.getenv("DB_PATH", "bot_data.sqlite3")
TZ = ZoneInfo("Asia/Tehran")

API = f"https://botapi.rubika.ir/v3/{TOKEN}"
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("statement-bot")

if not TOKEN:
    raise SystemExit("RUBIKA_TOKEN تنظیم نشده است.")
if not ADMIN_IDS:
    raise SystemExit("ADMIN_IDS تنظیم نشده است؛ شناسه عددی/روبیکایی مدیر را وارد کنید.")

# -------------------- پایگاه داده --------------------
db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row

def init_db():
    db.executescript("""
    CREATE TABLE IF NOT EXISTS users(
        user_id TEXT PRIMARY KEY,
        username TEXT DEFAULT '',
        first_name TEXT DEFAULT '',
        country TEXT DEFAULT '',
        blocked INTEGER DEFAULT 0,
        admin_ok INTEGER DEFAULT 0,
        state TEXT DEFAULT '',
        draft_text TEXT DEFAULT '',
        draft_photo_id TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS statements(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        country TEXT NOT NULL,
        body TEXT NOT NULL,
        photo_id TEXT DEFAULT '',
        status TEXT NOT NULL,
        created_at TEXT NOT NULL,
        published_at TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS events(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        body TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS settings(
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS admins(
        user_id TEXT PRIMARY KEY
    );
    """)
    for aid in ADMIN_IDS:
        db.execute("INSERT OR IGNORE INTO admins(user_id) VALUES(?)", (aid,))
    db.commit()

def now():
    return datetime.now(TZ).isoformat(timespec="seconds")

def get_user(uid):
    return db.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()

def ensure_user(uid, username="", first_name=""):
    db.execute("""INSERT OR IGNORE INTO users(user_id, username, first_name)
                  VALUES(?,?,?)""", (uid, username, first_name))
    if username or first_name:
        db.execute("""UPDATE users SET username=COALESCE(NULLIF(?,''),username),
                      first_name=COALESCE(NULLIF(?,''),first_name) WHERE user_id=?""",
                   (username, first_name, uid))
    db.commit()
    return get_user(uid)

def set_state(uid, state):
    db.execute("UPDATE users SET state=? WHERE user_id=?", (state, uid))
    db.commit()

def set_setting(key, value):
    db.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, value))
    db.commit()

def setting(key, default=""):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default

# -------------------- ارتباط با API روبیکا --------------------
def api(method, payload=None):
    url = f"{API}/{method}"
    response = requests.post(url, json=payload or {}, timeout=35)
    response.raise_for_status()
    data = response.json()
    if data.get("status") != "OK":
        raise RuntimeError(f"Rubika API {method}: {data}")
    return data.get("data", {})

def send(chat_id, text, keypad=None, inline=None):
    body = {"chat_id": chat_id, "text": text}
    if keypad is not None:
        body["chat_keypad_type"] = "New"
        body["chat_keypad"] = keypad
    if inline is not None:
        body["inline_keypad"] = inline
    return api("sendMessage", body)

def forward(from_chat, message_id, to_chat):
    return api("forwardMessage", {
        "from_chat_id": from_chat,
        "message_id": message_id,
        "to_chat_id": to_chat
    })

def rows_keyboard(labels, columns=2):
    rows = []
    for i in range(0, len(labels), columns):
        buttons = []
        for label in labels[i:i+columns]:
            buttons.append({"id": label, "type": "Simple", "button_text": label})
        rows.append({"buttons": buttons})
    return {"rows": rows, "resize_keyboard": True, "on_time_keyboard": False}

def inline_buttons(items, columns=2):
    rows = []
    for i in range(0, len(items), columns):
        rows.append({"buttons": [
            {"id": key, "type": "Simple", "button_text": title}
            for key, title in items[i:i+columns]
        ]})
    return {"rows": rows}

USER_MENU = [
    "📝 ارسال بیانیه", "📚 راهنمای ربات",
    "👤 اطلاعات حساب کاربری", "📁 تعداد بیانیه های من",
    "📅 بررسی ایونت‌های روز"
]
ADMIN_MENU = [
    "🌍 مدیریت کشورها 🗺️", "📅 ثبت ایونت روز",
    "📊 آمار ربات", "📢 ارسال همگانی",
    "📊 شمارش بیانیه‌های کشورها", "📢 ثبت کانال",
    "🗑️ حذف کانال", "👥 مدیریت کاربران"
]
COUNTRY_MENU = ["🌍 لیست کشور", "🔄 ریست کشورها", "📋 مشاهده کشورهای ثبت‌شده", "↩️ بازگشت"]
GUIDE = """📚 راهنمای بـیـانـیـه

📝 قوانین ارسال بیانیه

❑ متن بیانیه باید حداقل 30 کلمه داشته باشد
❑ متن را رسمی، روشن و محترمانه بنویسید
❑ فحاشی، توهین یا تحقیر دیگران ممنوع است
❑ احترام سایر کاربران را حفظ کنید
❑ متن بی‌ربط، بسیار کوتاه یا عمداً تکراری نفرستید
❑ متن نباید حاوی لینک یا آیدی باشد
❑ محتوای تهدیدآمیز، خشونت‌طلبانه یا تبلیغ خشونت منتشر نمی‌شود

لطفاً متن و تصویر بیانیه خود را ارسال کنید 📩"""
ERROR_TEXT = "⚠️ «ارور» بیانیه شما دارای مشکل است\n\nآنرا اصلاح کنید و مجدد ارسال کنید 🌱"

def is_admin(uid):
    return uid in ADMIN_IDS or db.execute("SELECT 1 FROM admins WHERE user_id=?", (uid,)).fetchone() is not None

def main_menu(uid):
    send(uid, "از منوی زیر گزینه موردنظر را انتخاب کنید:", rows_keyboard(USER_MENU))

def admin_menu(uid):
    send(uid, "🛠️ پنل مدیریت", rows_keyboard(ADMIN_MENU))

def start(uid, username="", first_name=""):
    user = ensure_user(uid, username, first_name)
    if user["blocked"]:
        send(uid, "دسترسی شما به ربات مسدود شده است.")
        return
    country = user["country"] or "هنوز ثبت نشده"
    send(uid, f"""سلام {user['first_name'] or 'کاربر'} عزیز، خوش آمدید 👋

به ربات ارسال و انتشار بیانیه خوش آمدید.

شناسه کاربری شما: {uid}
آیدی شما: {user['username'] or 'ثبت نشده'}
🏳️ نام کشور شما: {country}""")
    send(uid, GUIDE)
    main_menu(uid)

def word_count(text):
    return len([w for w in re.split(r"\s+", text.strip()) if w])

def safe_statement(text):
    # بررسی اولیه ساده؛ تصمیم نهایی انتشار باید توسط مدیر انسانی انجام شود.
    if word_count(text) < 30:
        return False
    if re.search(r"(https?://|www\.|t\.me/|@\w+)", text, re.I):
        return False
    if re.search(r"\b(kill|attack|bomb|weapon|terror|داعش|انتحاری|بمب|حمله مسلحانه)\b", text, re.I):
        return False
    return True

def statement_stats(uid):
    rows = db.execute("""SELECT status, COUNT(*) n FROM statements
                         WHERE user_id=? GROUP BY status""", (uid,)).fetchall()
    counts = {r["status"]: r["n"] for r in rows}
    return counts.get("published", 0), counts.get("cancelled", 0), counts.get("rejected", 0)

def save_draft_text(uid, text):
    db.execute("UPDATE users SET draft_text=?, state='wait_photo' WHERE user_id=?", (text, uid))
    db.commit()

def save_draft_photo(uid, photo_id):
    db.execute("UPDATE users SET draft_photo_id=?, state='confirm_draft' WHERE user_id=?", (photo_id, uid))
    db.commit()

def submit_statement(uid):
    u = get_user(uid)
    if not u or not u["country"]:
        send(uid, "کشوری به شما سپرده نشده ❌", rows_keyboard(USER_MENU))
        return
    body = u["draft_text"]
    photo_id = u["draft_photo_id"]
    if not safe_statement(body) or not photo_id:
        db.execute("UPDATE users SET state='',draft_text='',draft_photo_id='' WHERE user_id=?", (uid,))
        db.commit()
        send(uid, ERROR_TEXT, rows_keyboard(USER_MENU))
        return
    cur = db.execute("""INSERT INTO statements(user_id,country,body,photo_id,status,created_at)
                        VALUES(?,?,?,?,?,?)""",
                     (uid, u["country"], body, photo_id, "pending", now()))
    db.commit()
    sid = cur.lastrowid
    db.execute("UPDATE users SET state='',draft_text='',draft_photo_id='' WHERE user_id=?", (uid,))
    db.commit()
    send(uid, "درخواست شما برای بررسی مدیر ارسال شد. پس از بررسی نتیجه اعلام می‌شود.", rows_keyboard(USER_MENU))
    admin_text = f"""📨 بیانیه جدید برای بررسی مدیر
شناسه درخواست: {sid}
کشور: {u['country']}
کاربر: {uid}

{body}

⚠️ فقط محتوای عمومی و غیرخشونت‌آمیز را بررسی و در صورت مناسب بودن منتشر کنید."""
    for aid in ADMIN_IDS:
        try:
            send(aid, admin_text, inline=inline_buttons([
                (f"approve:{sid}", "تأیید و انتشار ✅"),
                (f"reject:{sid}", "رد بیانیه ❌")
            ]))
            forward(uid, photo_id, aid)
        except Exception:
            log.exception("ارسال درخواست به مدیر ناموفق بود")

def approve_statement(admin_id, sid):
    row = db.execute("SELECT * FROM statements WHERE id=?", (sid,)).fetchone()
    channel = setting("channel_id")
    if not row or row["status"] != "pending":
        send(admin_id, "این درخواست قبلاً بررسی شده یا وجود ندارد.")
        return
    if not channel:
        send(admin_id, "فعلاً کانالی ثبت نیست.")
        return
    try:
        # انتشار با ارسال متن و سپس فوروارد تصویر از گفت‌وگوی کاربر
        send(channel, f"🏳️ {row['country']}\n\n{row['body']}")
        forward(row["user_id"], row["photo_id"], channel)
        db.execute("UPDATE statements SET status='published', published_at=? WHERE id=?", (now(), sid))
        db.commit()
        send(row["user_id"], "بیانیه شما پس از بررسی منتشر شد ✅", rows_keyboard(USER_MENU))
        send(admin_id, "بیانیه منتشر شد ✅")
    except Exception as e:
        log.exception("انتشار ناموفق")
        send(admin_id, f"انتشار انجام نشد؛ دسترسی کانال و مجوز ربات را بررسی کنید.\n{e}")

def reject_statement(admin_id, sid):
    row = db.execute("SELECT * FROM statements WHERE id=?", (sid,)).fetchone()
    if not row or row["status"] != "pending":
        send(admin_id, "این درخواست قبلاً بررسی شده یا وجود ندارد.")
        return
    db.execute("UPDATE statements SET status='rejected' WHERE id=?", (sid,))
    db.commit()
    send(row["user_id"], ERROR_TEXT, rows_keyboard(USER_MENU))
    send(admin_id, "بیانیه رد شد.")

def admin_country_flow(uid, text):
    u = get_user(uid)
    if u["state"] == "country_name":
        db.execute("UPDATE users SET draft_text=?, state='country_user' WHERE user_id=?", (text.strip(), uid))
        db.commit()
        send(uid, f"آیدی کشور «{text.strip()}» را بفرستید 🆔")
        return True
    if u["state"] == "country_user":
        country = u["draft_text"]
        target = text.strip().lstrip("@")
        db.execute("INSERT OR IGNORE INTO users(user_id) VALUES(?)", (target,))
        db.execute("UPDATE users SET country=? WHERE user_id=?", (country, target))
        db.execute("UPDATE users SET state='',draft_text='' WHERE user_id=?", (uid,))
        db.commit()
        send(uid, f"✅ کشور با موفقیت برای کاربر ثبت شد.\n\n🏳️ کشور: {country}\n\n👤 آیدی کاربر: {target}", rows_keyboard(COUNTRY_MENU))
        return True
    return False

def handle_admin_state(uid, text):
    u = get_user(uid)
    state = u["state"]
    if state == "admin_password":
        if ADMIN_PASSWORD and text == ADMIN_PASSWORD:
            db.execute("UPDATE users SET admin_ok=1,state='' WHERE user_id=?", (uid,))
            db.commit()
            send(uid, "خوش برگشتید مدیر گرامی 🌹")
            admin_menu(uid)
        else:
            db.execute("UPDATE users SET admin_ok=0,state='' WHERE user_id=?", (uid,))
            db.commit()
            send(uid, "رمز وارد شده اشتباه است ❌")
            main_menu(uid)
        return True
    if state == "country_name" or state == "country_user":
        return admin_country_flow(uid, text)
    if state == "event_text":
        db.execute("INSERT INTO events(body,created_at) VALUES(?,?)", (text, now()))
        db.execute("UPDATE users SET state='' WHERE user_id=?", (uid,))
        db.commit()
        send(uid, "ایونت با موفقیت ثبت شد ✅", rows_keyboard(ADMIN_MENU))
        return True
    if state == "channel_id":
        set_setting("channel_id", text.strip())
        db.execute("UPDATE users SET state='' WHERE user_id=?", (uid,))
        db.commit()
        send(uid, "کانال موردنظر ثبت شد. مطمئن شوید ربات در کانال مدیر و دارای مجوز انتشار است.", rows_keyboard(ADMIN_MENU))
        return True
    if state == "broadcast":
        db.execute("UPDATE users SET state='' WHERE user_id=?", (uid,))
        db.commit()
        sent_count = 0
        for row in db.execute("SELECT user_id FROM users WHERE blocked=0").fetchall():
            try:
                send(row["user_id"], text)
                sent_count += 1
                time.sleep(0.05)
            except Exception:
                pass
        send(uid, f"ارسال همگانی انجام شد. تعداد ارسال موفق: {sent_count}", rows_keyboard(ADMIN_MENU))
        return True
    if state == "user_manage":
        target = text.strip().lstrip("@")
        row = get_user(target)
        if row:
            new_status = 0 if row["blocked"] else 1
            db.execute("UPDATE users SET blocked=? WHERE user_id=?", (new_status, target))
            db.commit()
            send(uid, "عملیات با موفقیت انجام شد ✅", rows_keyboard(ADMIN_MENU))
        else:
            send(uid, "کاربر در پایگاه داده پیدا نشد.")
        db.execute("UPDATE users SET state='' WHERE user_id=?", (uid,))
        db.commit()
        return True
    if state == "broadcast_confirm":
        return True
    return False

def handle_text(uid, text, username="", first_name=""):
    u = ensure_user(uid, username, first_name)
    if u["blocked"]:
        return
    if handle_admin_state(uid, text):
        return

    if text in ("/start", "شروع"):
        start(uid, username, first_name); return
    if text == "/managed":
        db.execute("UPDATE users SET state='admin_password' WHERE user_id=?", (uid,))
        db.commit()
        send(uid, "🫵 برای ورود به پنل مدیریت رمز را وارد کنید")
        return

    u = get_user(uid)
    if u["state"] == "wait_text":
        if not safe_statement(text):
            send(uid, ERROR_TEXT, rows_keyboard(USER_MENU)); return
        save_draft_text(uid, text)
        send(uid, "اکنون تصویر بیانیه را ارسال کنید 📷")
        return

    if text == "📝 ارسال بیانیه":
        if not u["country"]:
            send(uid, "کشوری به شما سپرده نشده ❌", rows_keyboard(USER_MENU)); return
        db.execute("UPDATE users SET state='wait_text',draft_text='',draft_photo_id='' WHERE user_id=?", (uid,))
        db.commit()
        send(uid, GUIDE)
        return
    if text == "📚 راهنمای ربات":
        send(uid, GUIDE, rows_keyboard(USER_MENU)); return
    if text == "👤 اطلاعات حساب کاربری":
        send(uid, f"👤 اطلاعات حساب کاربری شما\n\n🆔 شناسه کاربری: {uid}\n👤 آیدی: {u['username'] or 'ثبت نشده'}\n🏳️ کشور ثبت‌شده: {u['country'] or 'ثبت نشده'}", rows_keyboard(USER_MENU)); return
    if text == "📁 تعداد بیانیه های من":
        p, c, r = statement_stats(uid)
        send(uid, f"📁 آمار بیانیه‌های شما\n\n✅ منتشرشده: {p}\n❌ لغوشده: {c}\n⚠️ ردشده: {r}", rows_keyboard(USER_MENU)); return
    if text == "📅 بررسی ایونت‌های روز":
        row = db.execute("SELECT body FROM events ORDER BY id DESC LIMIT 1").fetchone()
        send(uid, row["body"] if row else "📅 ایونتی برای امروز ثبت نشده است.", rows_keyboard(USER_MENU)); return

    if is_admin(uid) and get_user(uid)["admin_ok"]:
        if text == "🌍 مدیریت کشورها 🗺️":
            send(uid, "مدیریت کشورها", rows_keyboard(COUNTRY_MENU)); return
        if text == "🌍 لیست کشور":
            db.execute("UPDATE users SET state='country_name' WHERE user_id=?", (uid,)); db.commit()
            send(uid, "🌍 نام کشور مد نظر خود را بنویسید!"); return
        if text == "🔄 ریست کشورها":
            send(uid, "⚠️ آیا از ریست کردن اطلاعات کشورهای ثبت‌شده اطمینان دارید؟",
                 inline=inline_buttons([("reset_yes","تأیید ✅"),("reset_no","لغو ❌")]))
            return
        if text == "📋 مشاهده کشورهای ثبت‌شده":
            items = db.execute("SELECT country,user_id FROM users WHERE country<>'' ORDER BY country").fetchall()
            body = "🌍 فهرست کشورهای ثبت‌شده\n\n"
            body += "\n\n".join(f"🏳️ کشور: {x['country']}\n👤 آیدی کاربر: {x['user_id']}" for x in items)
            body += f"\n\n📊 تعداد کل کشورهای ثبت‌شده: {len(items)}"
            send(uid, body, rows_keyboard(COUNTRY_MENU)); return
        if text == "↩️ بازگشت":
            admin_menu(uid); return
        if text == "📅 ثبت ایونت روز":
            db.execute("UPDATE users SET state='event_text' WHERE user_id=?", (uid,)); db.commit()
            send(uid, "مدیریت گرامی ، لطفاً متن و جزئیات ایونت \n\nموردنظر خود را ارسال کنید 📅\n\nپس از ثبت ، ایونت برای کاربران \n\nدر بخش «بررسی ایونت‌های روز» نمایش داده خواهد شد.")
            return
        if text == "📊 آمار ربات":
            total = db.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
            countries = db.execute("SELECT COUNT(*) n FROM users WHERE country<>''").fetchone()["n"]
            total_s = db.execute("SELECT COUNT(*) n FROM statements").fetchone()["n"]
            published = db.execute("SELECT COUNT(*) n FROM statements WHERE status='published'").fetchone()["n"]
            rejected = db.execute("SELECT COUNT(*) n FROM statements WHERE status='rejected'").fetchone()["n"]
            cancelled = db.execute("SELECT COUNT(*) n FROM statements WHERE status='cancelled'").fetchone()["n"]
            send(uid, f"📊 گـزارش آمـاری ربـات\n\n👥 تعداد کل کاربران: {total}\n🌍 تعداد کشورهای ثبت‌شده: {countries}\n📨 تعداد کل بیانیه‌ها: {total_s}\n✅ منتشرشده: {published}\n❌ ردشده: {rejected}\n🚫 لغوشده: {cancelled}", rows_keyboard(ADMIN_MENU)); return
        if text == "📢 ارسال همگانی":
            db.execute("UPDATE users SET state='broadcast' WHERE user_id=?", (uid,)); db.commit()
            send(uid, "لطفا پیام مد نظر خود را ارسال کنید 📢")
            return
        if text == "📢 ثبت کانال":
            db.execute("UPDATE users SET state='channel_id' WHERE user_id=?", (uid,)); db.commit()
            send(uid, "📢 لطفاً چت آیدی کانال موردنظر را ارسال کنید.\nربات باید در کانال مدیر و دارای مجوز انتشار باشد.")
            return
        if text == "🗑️ حذف کانال":
            send(uid, "آیا از حذف کانال خود اطمینان دارید؟",
                 inline=inline_buttons([("delete_channel_yes","تایید ✅"),("delete_channel_no","لغو ❌")]))
            return
        if text == "👥 مدیریت کاربران":
            db.execute("UPDATE users SET state='user_manage' WHERE user_id=?", (uid,)); db.commit()
            send(uid, "مدیر گرامی سلام !👋\n\nجهت مسدود یا رفع مسدود کاربر\n\nآیدی آن را در پیوی ربات بفرستید")
            return
        if text == "📊 شمارش بیانیه‌های کشورها":
            send(uid, "نام کشور مدنظر را بنویسید تا آمار بیانیه‌های منتشرشده آن نمایش داده شود.")
            db.execute("UPDATE users SET state='country_count' WHERE user_id=?", (uid,)); db.commit()
            return
        if get_user(uid)["state"] == "country_count":
            count = db.execute("SELECT COUNT(*) n FROM statements WHERE country=? AND status='published' AND substr(published_at,1,10)=?",
                               (text.strip(), datetime.now(TZ).date().isoformat())).fetchone()["n"]
            send(uid, f"📊 گزارش تعداد بیانیه کشورها\n\n🏳️ کشور: {text.strip()}\n\n📨 تعداد بیانیه‌های منتشرشده: {count}", rows_keyboard(ADMIN_MENU))
            db.execute("UPDATE users SET state='' WHERE user_id=?", (uid,)); db.commit()
            return

    if text == "تایید ✅" or text == "لغو ❌":
        send(uid, "برای این مرحله از دکمه‌های تأیید داخل پیام استفاده کنید.")
        return
    send(uid, "لطفاً یکی از گزینه‌های منو را انتخاب کنید.", rows_keyboard(USER_MENU))

def handle_callback(uid, button_id):
    if button_id == "draft_yes":
        submit_statement(uid); return
    if button_id == "draft_no":
        db.execute("UPDATE users SET state='',draft_text='',draft_photo_id='' WHERE user_id=?", (uid,))
        db.commit()
        send(uid, "ارسال بیانیه لغو شد.", rows_keyboard(USER_MENU)); return
    if button_id.startswith("approve:") and is_admin(uid):
        approve_statement(uid, int(button_id.split(":",1)[1])); return
    if button_id.startswith("reject:") and is_admin(uid):
        reject_statement(uid, int(button_id.split(":",1)[1])); return
    if button_id == "reset_yes" and is_admin(uid):
        db.execute("UPDATE users SET country=''")
        db.commit()
        send(uid, "✅ تمام کشورهای ثبت‌شده با موفقیت ریست شدند.", rows_keyboard(COUNTRY_MENU)); return
    if button_id == "reset_no" and is_admin(uid):
        send(uid, "عملیات لغو شد.", rows_keyboard(COUNTRY_MENU)); return
    if button_id == "delete_channel_yes" and is_admin(uid):
        set_setting("channel_id", "")
        send(uid, "عملیات با موفقیت انجام شد ✅", rows_keyboard(ADMIN_MENU)); return
    if button_id == "delete_channel_no" and is_admin(uid):
        send(uid, "عملیات با موفقیت لغو شد ❌", rows_keyboard(ADMIN_MENU)); return

def extract_update(update):
    # ساختار رایج NewMessage و inline_message در Rubika Bot API
    typ = update.get("type", "")
    if typ == "NewMessage":
        msg = update.get("new_message", update.get("message", {})) or {}
        chat_id = msg.get("chat_id") or update.get("chat_id")
        sender = msg.get("sender_id") or update.get("sender_id")
        text = msg.get("text") or ""
        message_id = msg.get("message_id") or ""
        chat = msg.get("chat", {}) or {}
        username = chat.get("username", "") or msg.get("username", "")
        first_name = chat.get("first_name", "") or msg.get("first_name", "")
        # عکس ممکن است در ساختارهای مختلف update قرار بگیرد.
        photo_id = ""
        for key in ("file_id", "photo_file_id"):
            if msg.get(key):
                photo_id = msg[key]
        photo = msg.get("photo") or msg.get("file") or {}
        if isinstance(photo, dict):
            photo_id = photo.get("file_id") or photo.get("fileId") or photo_id
        return ("message", chat_id, sender, text, message_id, username, first_name, photo_id)
    if typ == "UpdatedMessage":
        im = update.get("updated_message", update.get("inline_message", {})) or {}
        return ("callback", im.get("chat_id"), im.get("sender_id"), "", "", "", "", im.get("aux_data", {}).get("button_id", ""))
    return None

def main():
    init_db()
    offset = None
    log.info("Rubika statement bot started.")
    while True:
        try:
            payload = {"limit": 100}
            if offset:
                payload["offset_id"] = offset
            result = api("getUpdates", payload)
            updates = result.get("updates", [])
            offset = result.get("next_offset_id", offset)
            for update in updates:
                try:
                    parsed = extract_update(update)
                    if not parsed:
                        continue
                    kind, chat_id, sender_id, text, message_id, username, first_name, extra = parsed
                    if not sender_id or not chat_id:
                        continue
                    ensure_user(sender_id, username, first_name)
                    if kind == "callback":
                        handle_callback(sender_id, extra)
                    else:
                        u = get_user(sender_id)
                        if u and u["state"] == "wait_photo" and extra:
                            save_draft_photo(sender_id, extra)
                            send(sender_id, "تصویر دریافت شد. پس از بررسی اولیه، درخواست برای بررسی مدیر آماده است.",
                                 inline=inline_buttons([("draft_yes","ارسال برای بررسی ✅"),("draft_no","لغو ❌")]))
                        elif text:
                            if text == "/start":
                                start(sender_id, username, first_name)
                            elif text == "/managed":
                                handle_text(sender_id, text, username, first_name)
                            elif text:
                                handle_text(sender_id, text, username, first_name)
                except Exception:
                    log.exception("خطا در پردازش یک آپدیت")
            time.sleep(POLL_SECONDS)
        except Exception:
            log.exception("خطا در دریافت آپدیت‌ها")
            time.sleep(5)

if __name__ == "__main__":
    main()
