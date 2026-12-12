"""HTTP/WS card projection retains exactly the ordered purchased cells."""
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.models.game import Game, GameCard, GameCalledNumber
from app.models.game_event import GameEvent
from app.models.settings import AppSetting
from app.models.user import User
from app.routers import mini_router
from app.utils.bingo import card_fingerprint
from app.utils.bingo_v2 import generate_tambola_card, is_valid_tambola_card


def test_card_reads_reject_conflicting_order_without_repairing_purchase(caplog):
    engine = create_engine("sqlite://")
    for model in (User, Game, GameCard, GameCalledNumber, GameEvent, AppSetting):
        model.__table__.create(engine)
    sessions = sessionmaker(bind=engine)
    cells = generate_tambola_card("a")
    conflicting = cells.copy()
    conflicting[0], conflicting[9], conflicting[2], conflicting[11] = 0, 2, 28, 0
    assert is_valid_tambola_card(conflicting)
    try:
        with Session(engine) as db:
            db.add_all([
                User(id=42, tg_user_id=770042),
                Game(id=51, tg_group_id=1, admin_user_id=42, card_price=5000,
                     game_rule="FULL_CARD", card_layout_version=2),
                GameCard(id=71, game_id=51, user_id=42, purchase_id=81,
                         numbers_json=cells, fingerprint=card_fingerprint(cells)),
            ])
            db.commit()
            with patch.object(mini_router, "SessionLocal", sessions):
                http = mini_router.game_snapshot(51, 20, 42, db)
                ws = mini_router._mini_ws_game_snapshot_dict(user_id=42, game_id=51)
                cards = mini_router.list_my_cards(51, 30, 0, 42, db)
                assert http.my_cards[0].numbers == ws["my_cards"][0]["numbers"] == cards.items[0].numbers == cells

                # Corrupt only disposable data; the read path must neither display nor repair it.
                db.get(GameCard, 71).numbers_json = conflicting
                db.commit()
                assert mini_router.game_snapshot(51, 20, 42, db).my_cards[0].numbers == []
                assert mini_router._mini_ws_game_snapshot_dict(user_id=42, game_id=51)["my_cards"][0]["numbers"] == []
                assert mini_router.list_my_cards(51, 30, 0, 42, db).items[0].numbers == []
                db.expire_all()
                assert db.get(GameCard, 71).numbers_json == conflicting
                assert "invalid stored card layout card_id=71" in caplog.text
    finally:
        engine.dispose()
