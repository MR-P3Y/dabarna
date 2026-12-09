from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import (
    USER_TOPIC_GAME_HIGH_ID,
    USER_TOPIC_GAME_LOW_ID,
    USER_TOPIC_GAME_MEDIUM_ID,
)
from app.models.game import Game
from app.models.game_autopilot import GameAutopilotConfig
from app.models.settings import AppSetting
from app.services.game_auto_draw_service import AUTO_DRAW_INTERVALS, FULL_CARD_DRAW_INTERVALS


AUTOPILOT_LEVELS = ("LOW", "MEDIUM", "HIGH")
AUTOPILOT_MODES = {"AUTO", "MANUAL"}
DEFAULT_COMMISSION_RATE = Decimal("0.1000")
AUTOPILOT_MAINTENANCE_KEY = "game_autopilot_maintenance"


def _normalize_level(level: str | None) -> str | None:
    raw = str(level or "").strip().upper()
    if not raw:
        return None
    if raw not in AUTOPILOT_LEVELS:
        raise HTTPException(status_code=400, detail="invalid game level")
    return raw


def _normalize_mode(value: str | None, field: str) -> str:
    raw = str(value or "").strip().upper()
    if raw not in AUTOPILOT_MODES:
        raise HTTPException(status_code=400, detail=f"{field} must be AUTO or MANUAL")
    return raw


def _normalize_commission_rate(value: Any) -> Decimal:
    try:
        rate = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(status_code=400, detail="invalid commission_rate")
    if rate < Decimal("0") or rate >= Decimal("1"):
        raise HTTPException(status_code=400, detail="commission_rate must be between 0 and 1")
    return rate.quantize(Decimal("0.0001"))


def _positive_int(value: Any, field: str, *, minimum: int = 1, maximum: int = 86400) -> int:
    try:
        out = int(value)
    except Exception:
        raise HTTPException(status_code=400, detail=f"invalid {field}")
    if out < minimum or out > maximum:
        raise HTTPException(status_code=400, detail=f"{field} must be {minimum}..{maximum}")
    return out


MAX_PLAYER_THRESHOLD = 2_147_483_647  # Signed INTEGER column.


def player_threshold(value: int) -> int:
    if type(value) is not int or not 1 <= value <= MAX_PLAYER_THRESHOLD:
        raise HTTPException(status_code=400, detail="حداقل بازیکن باید یک عدد صحیح مثبت باشد.")
    return value


class GameAutopilotConfigService:
    @staticmethod
    def normalize_level(level: str | None) -> str | None:
        return _normalize_level(level)

    @staticmethod
    def normalize_commission_rate(value: Any) -> Decimal:
        return _normalize_commission_rate(value)

    @staticmethod
    def topic_id_for_level(level: str | None) -> int | None:
        normalized = _normalize_level(level)
        mapping = {
            "LOW": USER_TOPIC_GAME_LOW_ID,
            "MEDIUM": USER_TOPIC_GAME_MEDIUM_ID,
            "HIGH": USER_TOPIC_GAME_HIGH_ID,
        }
        value = mapping.get(normalized) if normalized else None
        return int(value) if value is not None else None

    @staticmethod
    def level_for_topic(tg_topic_id: int | None) -> str | None:
        if tg_topic_id is None:
            return None
        topic = int(tg_topic_id)
        mapping: dict[int, str] = {}
        if USER_TOPIC_GAME_LOW_ID is not None:
            mapping[int(USER_TOPIC_GAME_LOW_ID)] = "LOW"
        if USER_TOPIC_GAME_MEDIUM_ID is not None:
            mapping[int(USER_TOPIC_GAME_MEDIUM_ID)] = "MEDIUM"
        if USER_TOPIC_GAME_HIGH_ID is not None:
            mapping[int(USER_TOPIC_GAME_HIGH_ID)] = "HIGH"
        return mapping.get(topic)

    @staticmethod
    def get(db: Session, level: str) -> GameAutopilotConfig:
        normalized = _normalize_level(level)
        row = db.get(GameAutopilotConfig, normalized)
        if row is None:
            raise HTTPException(status_code=404, detail="autopilot config not found")
        return row

    @staticmethod
    def lock_for_update(db: Session, level: str) -> GameAutopilotConfig:
        """Serialize game creation per level inside the current DB transaction."""
        normalized = _normalize_level(level)
        row = db.execute(
            select(GameAutopilotConfig)
            .where(GameAutopilotConfig.level == normalized)
            .with_for_update()
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="autopilot config not found")
        return row

    @staticmethod
    def _maintenance_value(row: AppSetting | None) -> bool:
        if row is None:
            return False  # Existing installations start with maintenance off.
        value = row.v_json
        # A corrupt setting must not unexpectedly start or create a round.
        if not isinstance(value, dict) or type(value.get("paused")) is not bool:
            return True
        return value["paused"]

    @staticmethod
    def maintenance_paused(db: Session, *, lock: bool = False) -> bool:
        row = db.get(
            AppSetting, AUTOPILOT_MAINTENANCE_KEY,
            with_for_update=lock, populate_existing=True,
        )
        return GameAutopilotConfigService._maintenance_value(row)

    @staticmethod
    def set_maintenance(db: Session, *, paused: bool) -> dict[str, Any]:
        if type(paused) is not bool:
            raise HTTPException(status_code=400, detail="invalid maintenance state")
        # Workers hold their lane's configuration lock until their transaction
        # ends. Acquire all lane locks in fixed order BEFORE the setting lock.
        # Once this transaction commits, no earlier worker tick can still
        # create/start a game under the previous state.
        for level in AUTOPILOT_LEVELS:
            GameAutopilotConfigService.lock_for_update(db, level)
        row = db.get(
            AppSetting, AUTOPILOT_MAINTENANCE_KEY,
            with_for_update=True, populate_existing=True,
        )
        before = GameAutopilotConfigService._maintenance_value(row)
        value = {"paused": paused}
        if row is None:
            if paused:
                db.add(AppSetting(k=AUTOPILOT_MAINTENANCE_KEY, v_json=value))
        elif row.v_json != value:
            row.v_json = value
        reset_count = 0
        if before != paused:
            # Drop expired/armed deadlines on a state transition. Resume must
            # arm a fresh countdown; never touch RUNNING or manual games.
            result = db.execute(
                update(Game).where(
                    Game.execution_source == "SYSTEM",
                    Game.status == "LOBBY",
                    or_(Game.autopilot_ready_at.is_not(None), Game.scheduled_start_at.is_not(None)),
                ).values(autopilot_ready_at=None, scheduled_start_at=None)
            )
            reset_count = max(0, int(result.rowcount or 0))
        db.flush()
        return {"before": before, "paused": paused, "reset_lobbies": reset_count}

    @staticmethod
    def list(db: Session) -> list[GameAutopilotConfig]:
        rows = db.execute(
            select(GameAutopilotConfig).order_by(GameAutopilotConfig.level.asc())
        ).scalars().all()
        by_level = {str(row.level).upper(): row for row in rows}
        return [by_level[level] for level in AUTOPILOT_LEVELS if level in by_level]

    @staticmethod
    def serialize(row: GameAutopilotConfig) -> dict[str, Any]:
        return {
            "level": str(row.level).upper(),
            "enabled": bool(int(row.enabled or 0)),
            "scheduler_mode": str(row.scheduler_mode or "MANUAL").upper(),
            "start_mode": str(row.start_mode or "MANUAL").upper(),
            "draw_mode": str(row.draw_mode or "MANUAL").upper(),
            "card_price": int(row.card_price) if row.card_price is not None else None,
            "game_rule": str(getattr(row, "game_rule", "LINE") or "LINE").upper(),
            "commission_rate": float(Decimal(str(row.commission_rate if row.commission_rate is not None else DEFAULT_COMMISSION_RATE))),
            "announce_before_seconds": int(row.announce_before_seconds),
            "countdown_seconds": int(row.countdown_seconds),
            "repeat_interval_seconds": int(row.repeat_interval_seconds),
            "draw_interval_seconds": int(row.draw_interval_seconds),
            "cooldown_seconds": int(row.cooldown_seconds),
            "min_unique_players": int(row.min_unique_players),
            "start_requirement": row.start_requirement,
            "min_cards_sold": int(row.min_cards_sold),
            "topic_id": GameAutopilotConfigService.topic_id_for_level(str(row.level)),
            "updated_by": int(row.updated_by) if row.updated_by is not None else None,
            "updated_at": str(row.updated_at) if row.updated_at is not None else None,
        }

    @staticmethod
    def commission_rate_for_level(db: Session, level: str | None) -> Decimal:
        normalized = _normalize_level(level)
        if not normalized:
            return DEFAULT_COMMISSION_RATE
        row = db.get(GameAutopilotConfig, normalized)
        if row is None:
            return DEFAULT_COMMISSION_RATE
        return _normalize_commission_rate(row.commission_rate)

    @staticmethod
    def configured_card_price(db: Session, level: str | None) -> int | None:
        normalized = _normalize_level(level)
        if not normalized:
            return None
        row = db.get(GameAutopilotConfig, normalized)
        if row is None or row.card_price is None:
            return None
        return int(row.card_price)

    @staticmethod
    def update(
        db: Session,
        *,
        level: str,
        values: dict[str, Any],
        updated_by: int | None,
        allow_commission_change: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if any(values.get(key) is not None for key in ("enabled", "min_unique_players", "min_cards_sold", "start_requirement")):
            threshold = player_threshold(values["min_unique_players"]) if values.get("min_unique_players") is not None else None
            row = db.get(GameAutopilotConfig, _normalize_level(level), with_for_update=True)
            if row is None:
                raise HTTPException(status_code=404, detail="autopilot config not found")
        else:
            threshold = None
            row = GameAutopilotConfigService.get(db, level)
        before = GameAutopilotConfigService.serialize(row)

        if "enabled" in values and values["enabled"] is not None:
            row.enabled = 1 if bool(values["enabled"]) else 0

        for field in ("scheduler_mode", "start_mode", "draw_mode"):
            if field in values and values[field] is not None:
                setattr(row, field, _normalize_mode(values[field], field))

        if "card_price" in values and values["card_price"] is not None:
            row.card_price = _positive_int(values["card_price"], "card_price", minimum=1000, maximum=10_000_000_000)

        if "commission_rate" in values and values["commission_rate"] is not None:
            if not allow_commission_change:
                raise HTTPException(status_code=403, detail="commission can only be changed by super admin")
            row.commission_rate = _normalize_commission_rate(values["commission_rate"])

        numeric_rules = {
            "announce_before_seconds": (10, 86400),
            "countdown_seconds": (5, 600),
            "repeat_interval_seconds": (60, 86400),
            "cooldown_seconds": (0, 3600),
        }
        for field, (minimum, maximum) in numeric_rules.items():
            if field in values and values[field] is not None:
                setattr(row, field, _positive_int(values[field], field, minimum=minimum, maximum=maximum))

        if "draw_interval_seconds" in values and values["draw_interval_seconds"] is not None:
            draw_interval = _positive_int(
                values["draw_interval_seconds"],
                "draw_interval_seconds",
                minimum=2,
                maximum=15,
            )
            allowed = FULL_CARD_DRAW_INTERVALS if row.game_rule == 'FULL_CARD' else AUTO_DRAW_INTERVALS
            if draw_interval not in allowed:
                raise HTTPException(
                    status_code=400,
                    detail="فاصله ۲، ۳ و ۴ ثانیه فقط برای بازی پرکردنی مجاز است.",
                )
            row.draw_interval_seconds = draw_interval

        mode = values.get("start_requirement")
        if mode is not None and mode not in {"PLAYERS", "CARDS", "BOTH"}:
            raise HTTPException(status_code=400, detail="invalid start requirement")
        cards = values.get("min_cards_sold")
        if cards is not None:
            cards = _positive_int(cards, "min_cards_sold", minimum=1, maximum=10000)
        if threshold is not None:
            row.min_unique_players = threshold
        if mode is not None:
            row.start_requirement = mode
        if cards is not None:
            row.min_cards_sold = cards
        if before["enabled"] != bool(row.enabled) or any(before[key] != getattr(row, key) for key in ("min_unique_players", "min_cards_sold", "start_requirement")):
            # Re-enable must not start immediately using a deadline armed before disable.
            lane = Game.game_level == row.level
            topic = GameAutopilotConfigService.topic_id_for_level(row.level)
            if topic is not None:
                lane = or_(lane, and_(Game.game_level.is_(None), Game.tg_topic_id == topic))
            db.execute(
                update(Game).where(
                    lane, Game.execution_source == "SYSTEM", Game.status == "LOBBY",
                    or_(Game.autopilot_ready_at.is_not(None), Game.scheduled_start_at.is_not(None)),
                ).values(autopilot_ready_at=None, scheduled_start_at=None)
            )
        row.updated_by = int(updated_by) if updated_by is not None else None

        db.flush()
        after = GameAutopilotConfigService.serialize(row)
        return before, after
