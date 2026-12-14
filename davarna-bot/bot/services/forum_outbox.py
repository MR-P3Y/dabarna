"""Persistent, single-notifier public Telegram outbox.

Local SQLite on the existing persistent Bot storage volume. No wallet access.
A successful API response is acknowledged only after SQLite commits. Telegram
cannot guarantee exactly-once sends across a lost response / crash boundary.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger(__name__)
DB_PATH = Path("storage/forum_outbox.sqlite3")


@contextmanager
def connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("""CREATE TABLE IF NOT EXISTS jobs (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, job_key TEXT NOT NULL UNIQUE,
            chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
            payload TEXT NOT NULL, operation TEXT NOT NULL DEFAULT 'send',
            message_id INTEGER, status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0,
            created_at REAL NOT NULL, expires_at REAL, last_error TEXT
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS announcement (
            game_id INTEGER PRIMARY KEY, desired TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 0, terminal INTEGER NOT NULL DEFAULT 0
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS live_state (
            game_id INTEGER PRIMARY KEY, numbers TEXT NOT NULL
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS jobs_pending ON jobs(status,next_at,seq)")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _insert(db, key, chat, thread, payload, *, operation="send", message_id=None, expires_at=None):
    if int(chat) >= 0 or int(thread) <= 0:
        raise ValueError("invalid forum destination")
    db.execute("""INSERT OR IGNORE INTO jobs
        (job_key,chat_id,thread_id,payload,operation,message_id,created_at,expires_at)
        VALUES(?,?,?,?,?,?,?,?)""",
        (key, int(chat), int(thread), _json(payload), operation, message_id, time.time(), expires_at))
    row = db.execute("SELECT * FROM jobs WHERE job_key=?", (key,)).fetchone()
    if (row["chat_id"], row["thread_id"], row["operation"]) != (int(chat), int(thread), operation):
        raise RuntimeError("outbox key destination drift")
    return row


def enqueue_send(key, chat, thread, payload, expires_at=None):
    with connection() as db:
        return _insert(db, key, chat, thread, payload, expires_at=expires_at)["status"] == "sent"


def has_announcement(game_id):
    with connection() as db:
        return db.execute("SELECT 1 FROM announcement WHERE game_id=?", (game_id,)).fetchone() is not None


def sync_announcement(game_id, chat, thread, payload, *, allow_create, terminal=False):
    """Update an unsent original or schedule an edit to its exact returned ID."""
    gid = int(game_id)
    key = f"announcement:{gid}"
    desired = _json(payload)
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM jobs WHERE job_key=?", (key,)).fetchone()
        state = db.execute("SELECT * FROM announcement WHERE game_id=?", (gid,)).fetchone()
        if row is None:
            if not allow_create:
                return False
            _insert(db, key, chat, thread, payload)
            db.execute("INSERT INTO announcement(game_id,desired,terminal) VALUES(?,?,?)", (gid, desired, int(terminal)))
            return True
        if not state or (row["chat_id"],row["thread_id"]) != (int(chat),int(thread)):
            raise RuntimeError("announcement destination or state drift")
        if state["desired"] == desired:
            return True
        revision = state["revision"] + 1
        db.execute("UPDATE announcement SET desired=?,revision=?,terminal=? WHERE game_id=?", (desired,revision,int(terminal),gid))
        if row["status"] == "pending":
            db.execute("UPDATE jobs SET payload=? WHERE job_key=?", (desired,key))
        elif row["status"] == "sent" and row["message_id"]:
            # Do not let an older retry overwrite a newer authoritative status.
            db.execute("UPDATE jobs SET status='superseded' WHERE job_key LIKE ? AND status='pending'",
                       (f"announcement-edit:{gid}:%",))
            _insert(db, f"announcement-edit:{gid}:{revision}",chat,thread,payload,
                    operation="edit",message_id=row["message_id"])
        else:
            raise RuntimeError("original announcement has no editable receipt")
        return True


def sync_live(game_id, chat, thread, numbers, correction_jobs, number_payload, *, replay_initial=False):
    """Atomically persist current snapshot AND the corresponding public jobs."""
    gid = int(game_id)
    numbers = list(numbers)
    if len(set(numbers)) != len(numbers) or any(type(n) is not int or not 1 <= n <= 90 for n in numbers):
        raise ValueError("invalid called-number snapshot")
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT numbers FROM live_state WHERE game_id=?", (gid,)).fetchone()
        previous = json.loads(row["numbers"]) if row else ([] if replay_initial else numbers)
        common = 0
        while common < min(len(previous),len(numbers)) and previous[common] == numbers[common]:
            common += 1
        new_correction = False
        for event_id, payload in correction_jobs:
            key = f"undo:{gid}:{int(event_id)}"
            if db.execute("SELECT 1 FROM jobs WHERE job_key=?", (key,)).fetchone() is None:
                _insert(db,key,chat,thread,payload)
                new_correction = True
        if previous[common:] and not new_correction:
            # Snapshot reconciliation also covers an undo event outside the API window.
            _insert(db,f"reconcile:{gid}:{time.time_ns()}",chat,thread,
                    number_payload(None,numbers))
        elif not new_correction:
            for idx in range(common,len(numbers)):
                # An individual number may be called again after a legitimate undo.
                _insert(db,f"draw:{gid}:{time.time_ns()}:{idx}",chat,thread,
                        number_payload(numbers[idx],numbers[:idx+1]))
        # A correction notice includes the latest authoritative list. Do not
        # subsequently replay intermediate prefixes from that same snapshot.
        db.execute("INSERT INTO live_state(game_id,numbers) VALUES(?,?) ON CONFLICT(game_id) DO UPDATE SET numbers=excluded.numbers",
                   (gid,_json(numbers)))


def pending_announcement_games():
    with connection() as db:
        pending = {int(row["job_key"].split(":")[1]) for row in db.execute(
            "SELECT job_key FROM jobs WHERE status='pending' AND (job_key LIKE 'announcement:%' OR job_key LIKE 'announcement-edit:%')")}
        # An original sent before an outage still requires terminal reconciliation.
        pending.update(int(row["game_id"]) for row in db.execute("SELECT game_id FROM announcement WHERE terminal=0"))
        return pending


def stats():
    with connection() as db:
        row = db.execute("""SELECT COUNT(*) AS pending,
            COALESCE(SUM(CASE WHEN attempts>0 THEN 1 ELSE 0 END),0) AS failed,
            COALESCE(MIN(created_at),0) AS oldest
            FROM jobs WHERE status='pending'""").fetchone()
        return dict(row)


async def drain(bot, *, allowed_chat, allowed_threads, ready_announcements, limit=30):
    """One running Bot owns this worker; no concurrent drain calls."""
    from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
    from aiogram.types import InlineKeyboardMarkup

    now = time.time()
    with connection() as db:
        db.execute("UPDATE jobs SET status='expired' WHERE status='pending' AND expires_at IS NOT NULL AND expires_at<=?", (now,))
        # Preserve destination ordering while a failed job is waiting for retry.
        rows = [dict(row) for row in db.execute("""SELECT j.* FROM jobs j
            WHERE j.status='pending' AND j.next_at<=?
            AND NOT EXISTS (SELECT 1 FROM jobs p WHERE p.status='pending'
              AND p.chat_id=j.chat_id AND p.thread_id=j.thread_id AND p.seq<j.seq)
            ORDER BY j.seq LIMIT ?""",(now,limit)).fetchall()]
    delivered_or_attempted = 0
    for row in rows:
        if row["job_key"].startswith(("announcement:","announcement-edit:")) and int(row["job_key"].split(":")[1]) not in ready_announcements:
            # Never send stale buy-open text when the current game report is unavailable.
            continue
        delivered_or_attempted += 1
        try:
            if row["chat_id"] != allowed_chat or row["thread_id"] not in allowed_threads:
                raise RuntimeError("destination no longer configured")
            if row["expires_at"] is not None and time.time() >= row["expires_at"]:
                with connection() as db:
                    db.execute("UPDATE jobs SET status='expired' WHERE seq=?", (row["seq"],))
                continue
            payload = json.loads(row["payload"])
            markup = payload.pop("reply_markup",None)
            if markup:
                payload["reply_markup"] = InlineKeyboardMarkup.model_validate(markup)
            if row["operation"] == "edit":
                payload.pop("disable_notification",None)
                try:
                    await bot.edit_message_text(chat_id=row["chat_id"],message_id=row["message_id"],**payload)
                except TelegramBadRequest as exc:
                    if "message is not modified" not in str(exc).lower():
                        raise
                mid = row["message_id"]
            else:
                result = await bot.send_message(chat_id=row["chat_id"],message_thread_id=row["thread_id"],**payload)
                mid = int(result.message_id)
                if mid <= 0:
                    raise RuntimeError("invalid Telegram receipt")
            with connection() as db:
                db.execute("UPDATE jobs SET status='sent',message_id=?,last_error=NULL WHERE seq=?", (mid,row["seq"]))
        except Exception as exc:
            attempts = row["attempts"] + 1
            delay = min(300,2 ** min(attempts,8))
            if isinstance(exc,TelegramRetryAfter):
                delay = max(delay,float(exc.retry_after)+1)
            error = type(exc).__name__
            with connection() as db:
                db.execute("UPDATE jobs SET attempts=?,next_at=?,last_error=? WHERE seq=?",
                           (attempts,time.time()+delay,error,row["seq"]))
            logger.warning("forum outbox delivery failed job=%s thread=%s attempts=%s error=%s",
                           row["job_key"],row["thread_id"],attempts,error)
    return delivered_or_attempted
