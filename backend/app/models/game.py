from sqlalchemy import (
    BigInteger, Integer, String, TIMESTAMP, text, ForeignKey,
    Enum, DECIMAL, JSON, UniqueConstraint, Index
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.dialects.mysql import TIMESTAMP as MySQLTimestamp
from app.core.db import Base

GameStatus = Enum("LOBBY","RUNNING","ENDED", name="game_status")

class Game(Base):
    __tablename__ = "games"
    __table_args__ = (
        UniqueConstraint("display_code", name="uq_games_display_code"),
        Index("idx_group_status", "tg_group_id", "status"),
        Index("idx_group_topic_status", "tg_group_id", "tg_topic_id", "status"),
        Index("idx_games_draw_mode", "draw_mode"),
        Index("idx_games_level_status", "game_level", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    display_code: Mapped[str | None] = mapped_column(String(32))
    tg_group_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tg_topic_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    status: Mapped[str] = mapped_column(GameStatus, nullable=False, server_default="LOBBY")
    admin_user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)

    card_price: Mapped[int] = mapped_column(BigInteger, nullable=False)
    game_level: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 1 = legacy 4x5 / 20 numbers; 2 = 3x9 / 15 numbers / zero blanks.
    card_layout_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    # LEGACY / LINE / FULL_CARD; historical games remain LEGACY.
    game_rule: Mapped[str] = mapped_column(String(16), nullable=False, server_default="LEGACY")
    execution_source: Mapped[str] = mapped_column(String(16), nullable=False, server_default="ADMIN")
    scheduled_start_at: Mapped[str | None] = mapped_column(TIMESTAMP, nullable=True)
    autopilot_ready_at: Mapped[str | None] = mapped_column(TIMESTAMP, nullable=True)

    sold_amount: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    commission_rate: Mapped[str] = mapped_column(DECIMAL(5,4), nullable=False, server_default="0.1000")
    commission_amount: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    prize_pool: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")

    col_prize_amount: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    row_prize_amount: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")

    prize_locked: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    started_at: Mapped[str | None] = mapped_column(TIMESTAMP, nullable=True)
    ended_at: Mapped[str | None] = mapped_column(TIMESTAMP, nullable=True)

    # Draw mode is selected while the game is in LOBBY and becomes immutable
    # when the game transitions to RUNNING. Database triggers enforce this too.
    draw_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    draw_interval_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    draw_mode_selected_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    draw_mode_selected_at: Mapped[str | None] = mapped_column(TIMESTAMP, nullable=True)
    draw_mode_locked_at: Mapped[str | None] = mapped_column(TIMESTAMP, nullable=True)

    col_paid: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    payout_state_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    row_winner_user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)

    created_at: Mapped[str] = mapped_column(
        TIMESTAMP, server_default=text("CURRENT_TIMESTAMP"), nullable=False
    )

class GamePurchase(Base):
    __tablename__ = "game_purchases"
    __table_args__ = (Index("idx_game_user", "game_id", "user_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    game_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("games.id"), nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)

    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_price: Mapped[int] = mapped_column(BigInteger, nullable=False)

    wallet_tx_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("wallet_txs.id"), nullable=False)

    created_at: Mapped[str] = mapped_column(
        TIMESTAMP, server_default=text("CURRENT_TIMESTAMP"), nullable=False
    )

class GameCard(Base):
    __tablename__ = "game_cards"
    __table_args__ = (
        UniqueConstraint("game_id", "display_serial", name="uq_game_card_serial"),
        UniqueConstraint("game_id", "fingerprint", name="uq_game_cards_game_fp"),
        Index("idx_game_user", "game_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    game_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("games.id"), nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    purchase_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("game_purchases.id"), nullable=False)

    display_serial: Mapped[int | None] = mapped_column(Integer)
    numbers_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)

    created_at: Mapped[str] = mapped_column(
        TIMESTAMP, server_default=text("CURRENT_TIMESTAMP"), nullable=False
    )

class GameCalledNumber(Base):
    __tablename__ = "game_called_numbers"
    __table_args__ = (UniqueConstraint("game_id", "number", name="uq_game_number"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    game_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("games.id"), nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)

    called_by: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    created_at: Mapped[str] = mapped_column(
        TIMESTAMP, server_default=text("CURRENT_TIMESTAMP"), nullable=False
    )


class GameAutoDraw(Base):
    __tablename__ = "game_auto_draws"

    game_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("games.id"),
        primary_key=True,
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="STOPPED")
    interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False, server_default="10")
    sequence_json: Mapped[list] = mapped_column(JSON, nullable=False)
    sequence_commitment: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cursor: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    next_draw_at: Mapped[str | None] = mapped_column(
        TIMESTAMP().with_variant(MySQLTimestamp(fsp=6), "mysql"), nullable=True, index=True)
    started_by: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    started_at: Mapped[str | None] = mapped_column(
        TIMESTAMP().with_variant(MySQLTimestamp(fsp=6), "mysql"), nullable=True)
    paused_at: Mapped[str | None] = mapped_column(TIMESTAMP, nullable=True)
    stopped_at: Mapped[str | None] = mapped_column(TIMESTAMP, nullable=True)
    created_at: Mapped[str] = mapped_column(
        TIMESTAMP, server_default=text("CURRENT_TIMESTAMP"), nullable=False
    )
    updated_at: Mapped[str] = mapped_column(
        TIMESTAMP,
        server_default=text("CURRENT_TIMESTAMP"),
        onupdate=text("CURRENT_TIMESTAMP"),
        nullable=False,
    )
