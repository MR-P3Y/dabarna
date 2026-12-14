from datetime import datetime, timedelta
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.test_tracking_center import TrackingTests
from app.routers import public_results_router as results
from app.routers.mini_router import router as mini_router
from app.models.game import Game
from app.models.game_event import GameEvent

class PublicResultsTests(TrackingTests):
    def setUp(self):
        super().setUp()
        self.client.app.include_router(results.router)
        self.db.get(Game,1).ended_at=datetime(2026,11,25,10)
        self.db.get(Game,2).ended_at=datetime(2026,11,25,9)
        self.db.commit()

    def test_verified_card_share_and_privacy(self):
        r=self.client.get('/mini-api/games/recent-results')
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.headers['cache-control'],'private, no-store')
        first=r.json()['items'][0]
        self.assertEqual(first['winners'][0]['amount'],30)
        self.assertEqual(len(first['winners']),1)
        self.assertTrue(first['incomplete']) # second card is not owned by the recorded winner
        self.assertNotIn('user_id',r.text)
        self.assertNotIn('username',r.text)
        self.assertNotIn('tg_user_id',r.text)
        self.assertNotIn('amount_total',r.text)
        self.assertNotIn('user1',r.text)

    def test_exactly_five_completed_games_by_end_time(self):
        for i in range(3,10):
            self.db.add(Game(id=i,tg_group_id=1,admin_user_id=1,card_price=5,status='ENDED',
                game_rule='LINE',card_layout_version=2,ended_at=datetime(2026,11,25,10)+timedelta(minutes=i)))
        self.db.commit()
        rows=self.client.get('/mini-api/games/recent-results').json()['items']
        self.assertEqual([g['game_id'] for g in rows],[9,8,7,6,5])

    def test_unknown_amount_is_not_event_total(self):
        ev=self.db.get(GameEvent,1);ev.payload_json={'winner_card_ids':[1],'winner_user_ids':[1],'amount_total':9999}
        self.db.commit()
        row=self.client.get('/mini-api/games/recent-results').json()['items'][0]
        self.assertIsNone(row['winners'][0]['amount'])

    def test_full_card_never_exposes_tourna(self):
        self.db.add(GameEvent(id=2,game_id=1,kind='PRIZE_COL',payload_json={'winner_card_ids':[1],'winner_user_ids':[1],'amounts_by_card':[50]}));self.db.commit()
        row=self.client.get('/mini-api/games/recent-results').json()['items'][0]
        self.assertTrue(row['incomplete'])
        self.assertTrue(all(w['kind']=='PRIZE_ROW' for w in row['winners']))

    def test_statistics_preserve_stored_values_and_count_actual_cards(self):
        game=self.db.get(Game,1)
        game.sold_amount=0;game.prize_pool=0;game.commission_amount=0
        self.db.commit()
        row=self.client.get('/mini-api/games/recent-results').json()['items'][0]
        self.assertEqual(row['card_price'],5)
        self.assertEqual(row['sold_cards'],1)
        self.assertEqual(row['sold_amount'],0) # never substitute price * count
        self.assertEqual(row['prize_pool'],0)
        self.assertEqual(row['commission_amount'],0)
        self.assertEqual(row['winners_count'],1) # verified distinct user, not event count

    def test_requires_authentication(self):
        app=FastAPI();app.include_router(results.router)
        with TestClient(app) as client:self.assertEqual(client.get('/mini-api/games/recent-results').status_code,401)

    def test_live_tourna_snapshot_survives_event_window_and_masks_other_winners(self):
        self.client.app.include_router(mini_router)
        game = self.db.get(Game, 1)
        game.status = "RUNNING"
        game.game_rule = "LINE"
        game.col_paid = 1
        game.payout_state_json = {
            "col": {"winner_card_ids": [1, 999], "winner_user_ids": [1, 2], "amount_total": 30}
        }
        self.db.add(GameEvent(id=2, game_id=1, kind="NUMBER_CALLED", payload_json={"number": 20}))
        self.db.commit()
        snapshot = "/mini-api/games/1/snapshot?events_limit=1"
        own = self.client.get(snapshot)
        self.assertEqual(own.status_code, 200)
        self.assertEqual(own.json()["state"]["live_tourna"], [{"alias": "us•••", "card": 1, "my_card_id": 1}])
        self.assertEqual(own.json()["recent_events"][0]["kind"], "NUMBER_CALLED")
        self.uid = 2
        self.assertEqual(self.client.get(snapshot).json()["state"]["live_tourna"],
                         [{"alias": "us•••", "card": 1, "my_card_id": None}])
        for status, rule, col in [
            ("RUNNING", "FULL_CARD", game.payout_state_json["col"]),
            ("ENDED", "LINE", game.payout_state_json["col"]),
            ("RUNNING", "LINE", {**game.payout_state_json["col"], "absorbed_into_row": True}),
            ("RUNNING", "LINE", {"winner_card_ids": [1], "winner_user_ids": [2]}),
        ]:
            game.status, game.game_rule, game.payout_state_json = status, rule, {"col": col}
            self.db.commit()
            self.assertEqual(self.client.get(snapshot).json()["state"]["live_tourna"], [])
