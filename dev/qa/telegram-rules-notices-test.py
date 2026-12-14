"""Offline contract tests for the real cancellation and lifecycle functions.

No Telegram token, database, network or wallet operations. AST loading isolates
the exact production function bodies from app startup and bot dependencies.
"""
import ast
import asyncio
import importlib.util
import logging
from pathlib import Path
import time
import unittest
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[2]
BOT = ROOT / "davarna-bot" / "bot"
spec = importlib.util.spec_from_file_location("public_rules", BOT / "services/public_rules.py")
rules = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rules)


def load_functions(path, names, ns):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    nodes = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    assert {node.name for node in nodes} == set(names)
    code = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), *nodes], type_ignores=[])
    ast.fix_missing_locations(code)
    exec(compile(code, str(path), "exec"), ns)


class TelegramContract(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.acks, self.meta, self.sent = {}, {}, []
        self.fail_lane = False
        self.results = 99
        async def send_lane(bot, **kwargs):
            self.sent.append(("lane", kwargs))
            return not self.fail_lane
        async def send_results(bot, **kwargs):
            self.sent.append(("results", kwargs))
            return True
        self.ns = dict(
            logger=logging.getLogger("test"), time=time, datetime=datetime, timezone=timezone,
            get_event_marker=lambda gid, key: self.acks.get((gid,key),0),
            set_event_marker=lambda gid,key,value:self.acks.__setitem__((gid,key),value),
            get_meta_marker=lambda key,default="":self.meta.get(key,default),
            set_meta_marker=lambda key,value:self.meta.__setitem__(key,value),
            _is_user_forum_game=lambda r:r["game"].get("tg_group_id")==-100123,
            game_topic_name_for_id=lambda t:{6:"game_low",7:"game_medium",8:"game_high"}.get(t),
            user_game_topic_title=lambda t:"خطی ۱",
            user_topic_id=lambda name:self.results if name=="results" else None,
            navigation_keyboard=lambda **kwargs:None,
            game_start_announcement_topic=lambda:"announce",
            _is_configured_game_lane=lambda game: game.get("tg_topic_id")==6,
            _game_start_draw_line=lambda event:"شماره‌خوان دستی",
            _game_rule_notice_line=lambda game:"قانون بازی\n",
            send_to_game_topic=send_lane, send_to_user_topic=send_results,
            cancellation_notice_text=rules.cancellation_notice_text,
            FIRST_SEEN_RECOVERY_SECONDS=3600,
        )
        load_functions(BOT/"services/lifecycle_delivery.py", {"_event_timestamp","deliver_lifecycle_event"}, self.ns)
        load_functions(BOT/"workers/notifier.py", {"_to_int","_event_payload","_event_created_ts","_latest_event","_process_public_cancellation","_process_game_lifecycle_reports","_send_game_started_to_lane"}, self.ns)
        self.now=time.time()
        self.report={"game":{"status":"ENDED","tg_group_id":-100123,"tg_topic_id":6,"display_code":"A1"},
                     "events":[{"id":42,"kind":"GAME_LOBBY_CLOSED","created_at":datetime.fromtimestamp(self.now,timezone.utc).isoformat(),
                         "payload_json":{"status_before":"LOBBY","status_after":"ENDED","cancel_reason":"کمبود بازیکن <tag>","refund_total":10000,
                         "refunds":[{"tg_user_id":123456789,"amount":10000}]}}]}
    async def run_notice(self):
        await self.ns["_process_game_lifecycle_reports"](None,game_id=115,report=self.report,
            runtime_started_ts=self.now-10,is_first_seen=True)
    async def test_cancel_delivery_and_retry(self):
        self.fail_lane=True
        await self.run_notice()
        self.assertEqual([x[0] for x in self.sent],["lane","results"])
        self.assertEqual(self.sent[0][1]["game_topic_id"],6)
        self.assertEqual(self.sent[1][1]["name"],"results")
        self.assertIn("&lt;tag&gt;",self.sent[0][1]["text"])
        self.assertIn("10,000",self.sent[0][1]["text"])
        self.assertNotIn("123456789",self.sent[0][1]["text"])
        self.fail_lane=False
        await self.run_notice()
        await self.run_notice()
        self.assertEqual([x[0] for x in self.sent],["lane","results","lane"])
    async def test_skip_historical(self):
        self.meta["public_cancel_notice_activation_ts_v1"]=str(self.now+60)
        await self.run_notice()
        self.assertFalse(self.sent)
    async def test_wrong_group_or_topic_or_status(self):
        game=self.report["game"]
        for field,value in [("tg_group_id",-100999),("tg_topic_id",987),("status","RUNNING")]:
            original=game[field]
            game[field]=value
            await self.run_notice()
            game[field]=original
        self.assertFalse(self.sent)
    async def test_same_topic_only_once(self):
        self.results=6
        await self.run_notice()
        await self.run_notice()
        self.assertEqual([x[0] for x in self.sent],["lane"])
    async def test_invalid_transition(self):
        self.report["events"][0]["payload_json"]["status_before"]="RUNNING"
        await self.run_notice()
        self.assertFalse(self.sent)
    async def test_manual_and_system_start_in_lane(self):
        for source in ("ADMIN","SYSTEM"):
            self.report["game"]["execution_source"]=source
            sent=await self.ns["_send_game_started_to_lane"](None,game_id=115,report=self.report)
            self.assertTrue(sent)
        self.assertEqual([x[0] for x in self.sent],["lane","lane"])
        self.assertIn("قانون بازی",self.sent[0][1]["text"])
        self.report["game"]["tg_topic_id"]=987
        self.assertFalse(await self.ns["_send_game_started_to_lane"](None,game_id=115,report=self.report))
        self.assertEqual(len(self.sent),2)
    def test_public_text_and_rules(self):
        for reason in ["شماره 09123456789","شماره ۰۹۱۲۳۴۵۶۷۸۹","@private_user","https://example.com/x","IR123456789012345678901234"]:
            message=rules.cancellation_notice_text("A1","خطی",{"cancel_reason":reason})
            self.assertNotIn(reason,message)
            self.assertIn("قابل تأیید نیست",message)
        self.assertIn("صفر تومان",rules.cancellation_notice_text("A1","خطی",{"refund_total":0}))
        self.assertIn("قابل تأیید نیست",rules.cancellation_notice_text("A1","خطی",{"refund_total":True}))
        for t in (rules.RULES_TEXT,rules.TUTORIAL_TEXT):
            self.assertLess(len(t),3800)
        for t in ("۱۵ عدد","۳ ردیف","۹ ستون","یک‌سوم","۲۰عددی","تورنا"):
            self.assertIn(t,rules.RULES_TEXT)
        help_source=(BOT/"routers/help.py").read_text(encoding="utf-8")
        self.assertIn('Command("rules")',help_source)
        self.assertIn("body=RULES_TEXT",help_source)
        self.assertIn("body=TUTORIAL_TEXT",help_source)


if __name__=="__main__":
    unittest.main(verbosity=2)
