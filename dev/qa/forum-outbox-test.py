"""Offline SQLite and simulated Telegram tests. No production, tokens or money."""
import importlib.util
import json
from pathlib import Path
import tempfile
import time
import unittest
from types import SimpleNamespace
import sys
import types

ROOT=Path(__file__).resolve().parents[2]
PATH=ROOT/"davarna-bot/bot/services/forum_outbox.py"

def load(db_path):
    spec=importlib.util.spec_from_file_location("forum_outbox_test_instance",PATH)
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.DB_PATH=db_path
    return mod

# The outbox uses aiogram types only at the delivery boundary. Fake them to
# test SQLite, retry and exact message targeting without Telegram access.
class TelegramBadRequest(Exception): pass
class TelegramRetryAfter(Exception):
    retry_after=10
class InlineKeyboardMarkup:
    @staticmethod
    def model_validate(value): return value
sys.modules["aiogram"]=types.ModuleType("aiogram")
exceptions=types.ModuleType("aiogram.exceptions")
exceptions.TelegramBadRequest=TelegramBadRequest
exceptions.TelegramRetryAfter=TelegramRetryAfter
sys.modules["aiogram.exceptions"]=exceptions
markup=types.ModuleType("aiogram.types")
markup.InlineKeyboardMarkup=InlineKeyboardMarkup
sys.modules["aiogram.types"]=markup

class FakeBot:
    def __init__(self):
        self.sent=[]
        self.edited=[]
        self.fail=False
        self.not_modified=False
    async def send_message(self,**kw):
        if self.fail: raise ConnectionError("fixture outage")
        self.sent.append(kw)
        return SimpleNamespace(message_id=100+len(self.sent))
    async def edit_message_text(self,**kw):
        if self.fail: raise ConnectionError("fixture outage")
        self.edited.append(kw)
        if self.not_modified: raise TelegramBadRequest("message is not modified")

class ForumOutboxTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"outbox.sqlite3"
        self.q=load(self.path)
        self.bot=FakeBot()
    def jobs(self):
        with self.q.connection() as db:
            return [dict(row) for row in db.execute("SELECT * FROM jobs ORDER BY seq")]
    def payload(self,text):
        return {"text":text,"parse_mode":"HTML","disable_notification":True,
                "reply_markup":{"inline_keyboard":[[{"text":"details","url":"https://t.me/toofandabarna_bot?start=game_1"}]]}}
    async def drain(self,ready=(),threads=(6,7)):
        return await self.q.drain(self.bot,allowed_chat=-100123,allowed_threads=set(threads),ready_announcements=set(ready))
    def reset_retry(self):
        with self.q.connection() as db: db.execute("UPDATE jobs SET next_at=0 WHERE status='pending'")
    async def test_unsent_notice_refresh_and_exact_edit(self):
        self.q.sync_announcement(1,-100123,6,self.payload("buy open"),allow_create=True)
        self.assertEqual(await self.drain(),0)
        self.q=load(self.path)
        self.q.sync_announcement(1,-100123,6,self.payload("running"),allow_create=False)
        await self.drain((1,))
        self.assertEqual([x["text"] for x in self.bot.sent],["running"])
        self.assertIn(1,self.q.pending_announcement_games())
        self.q.sync_announcement(1,-100123,6,self.payload("ended"),allow_create=False,terminal=True)
        self.q.sync_announcement(1,-100123,6,self.payload("cancelled"),allow_create=False,terminal=True)
        self.assertEqual(await self.drain(),0)
        await self.drain((1,))
        self.assertEqual([x["text"] for x in self.bot.edited],["cancelled"])
        self.assertEqual(self.bot.edited[0]["message_id"],101)
        self.assertNotIn("disable_notification",self.bot.edited[0])
        self.assertNotIn(1,self.q.pending_announcement_games())
        self.assertEqual([x["status"] for x in self.jobs()],["sent","superseded","sent"])
        await self.drain((1,))
        self.assertEqual(len(self.bot.edited),1)
    async def test_retry_survives_reload_and_fifo(self):
        self.q.enqueue_send("first",-100123,6,self.payload("first"))
        self.q.enqueue_send("second",-100123,6,self.payload("second"))
        self.q.enqueue_send("other",-100123,7,self.payload("other"))
        self.bot.fail=True
        await self.drain()
        self.assertEqual(self.q.stats()["failed"],2)
        self.assertEqual(self.q.stats()["pending"],3)
        self.q=load(self.path)
        self.bot.fail=False
        self.reset_retry()
        await self.drain()
        await self.drain()
        self.assertEqual([x["text"] for x in self.bot.sent],["first","other","second"])
        self.assertTrue(self.q.enqueue_send("first",-100123,6,self.payload("first")))
        self.assertEqual(self.q.stats()["pending"],0)
    async def test_expired_and_wrong_destination(self):
        self.q.enqueue_send("expired",-100123,6,self.payload("countdown"),time.time()-1)
        self.q.enqueue_send("misconfigured",-100123,8,self.payload("do not send"))
        await self.drain()
        self.assertFalse(self.bot.sent)
        self.assertEqual([x["status"] for x in self.jobs()],["expired","pending"])
        self.assertEqual(self.q.stats()["failed"],1)
        self.reset_retry()
        await self.drain(threads=(6,7,8))
        self.assertEqual(len(self.bot.sent),1)
    async def test_undo_snapshot_and_idempotency(self):
        def draw(n,nums): return self.payload(f"{n}:{nums}")
        self.q.sync_live(9,-100123,6,[7,42],[],draw)
        self.assertEqual(len(self.jobs()),0) # old game baseline
        self.q.sync_live(9,-100123,6,[7,42,18],[],draw)
        self.q.sync_live(9,-100123,6,[7,42,18],[],draw)
        self.assertEqual(len(self.jobs()),1)
        self.q=load(self.path)
        corrections=[(51,self.payload("undo 18; current [7,42,19]"))]
        self.q.sync_live(9,-100123,6,[7,42,19],corrections,draw)
        self.q.sync_live(9,-100123,6,[7,42,19],corrections,draw)
        self.assertEqual(len(self.jobs()),2)
        self.q.sync_live(9,-100123,6,[7,42],corrections,draw)
        self.assertEqual(len(self.jobs()),3)
        self.assertIn("None:[7, 42]",json.loads(self.jobs()[-1]["payload"])["text"])
        self.q.sync_live(9,-100123,6,[7,42,18],corrections,draw)
        self.assertEqual(len(self.jobs()),4)
        self.assertIn("18:",json.loads(self.jobs()[-1]["payload"])["text"])
        with self.assertRaises(ValueError):
            self.q.sync_live(9,-100123,6,[7,7],[],draw)
    async def test_legacy_and_no_wrong_edit(self):
        self.assertFalse(self.q.sync_announcement(8,-100123,6,self.payload("legacy"),allow_create=False))
        self.q.sync_announcement(1,-100123,6,self.payload("open"),allow_create=True)
        await self.drain((1,))
        with self.assertRaises(RuntimeError):
            self.q.sync_announcement(1,-100123,7,self.payload("ended"),allow_create=False)
        self.assertFalse(self.bot.edited)
        self.q.sync_announcement(1,-100123,6,self.payload("ended"),allow_create=False,terminal=True)
        self.bot.not_modified=True
        await self.drain((1,))
        self.assertEqual(self.q.stats()["pending"],0)

if __name__=="__main__":
    unittest.main(verbosity=2)
