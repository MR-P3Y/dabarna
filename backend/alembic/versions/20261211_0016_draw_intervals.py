"""Allow integer draw intervals 1–10 and 15 and store precise deadlines."""
from alembic import op
from sqlalchemy import text

revision = "20261211_0016"
down_revision = "20261128_0015"
branch_labels = None
depends_on = None

GUARD = "trg_games_draw_mode_guard"
ACTIVATE = "trg_games_auto_draw_activate"
OLD_GUARD = "(NEW.draw_interval_seconds NOT IN (5, 8, 10, 15) AND NOT (NEW.game_rule = 'FULL_CARD' AND NEW.card_layout_version = 2 AND NEW.draw_interval_seconds IN (2, 3, 4)))"
NEW_GUARD = "NEW.draw_interval_seconds NOT IN (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 15)"


def _body(bind, name, timing):
    result = bind.execute(text(
        "SELECT ACTION_STATEMENT FROM information_schema.TRIGGERS "
        "WHERE TRIGGER_SCHEMA=DATABASE() AND TRIGGER_NAME=:name "
        "AND EVENT_OBJECT_TABLE='games' AND EVENT_MANIPULATION='UPDATE' AND ACTION_TIMING=:timing"
    ), {"name": name, "timing": timing}).scalar_one_or_none()
    if not isinstance(result, str):
        raise RuntimeError(f"Unrecognized trigger {name}; migration refused")
    return result


def _replace(bind, name, timing, previous, updated):
    bind.exec_driver_sql(f"DROP TRIGGER {name}")
    try:
        bind.exec_driver_sql(f"CREATE TRIGGER {name} {timing} UPDATE ON games FOR EACH ROW {updated}")
    except Exception:
        bind.exec_driver_sql(f"CREATE TRIGGER {name} {timing} UPDATE ON games FOR EACH ROW {previous}")
        raise


def _migrate(bind, *, backwards=False):
    old, new = (NEW_GUARD, OLD_GUARD) if backwards else (OLD_GUARD, NEW_GUARD)
    now, replacement = ("UTC_TIMESTAMP(6)", "UTC_TIMESTAMP()") if backwards else ("UTC_TIMESTAMP()", "UTC_TIMESTAMP(6)")
    guard = _body(bind, GUARD, "BEFORE")
    activate = _body(bind, ACTIVATE, "AFTER")
    if guard.count(old) != 1 or activate.count(now) != 2:
        raise RuntimeError("Unexpected draw trigger bodies; migration refused before DDL")

    precision = "TIMESTAMP" if backwards else "TIMESTAMP(6)"
    bind.exec_driver_sql(f"ALTER TABLE game_auto_draws "
                         f"MODIFY next_draw_at {precision} NULL DEFAULT NULL, "
                         f"MODIFY started_at {precision} NULL DEFAULT NULL")
    _replace(bind, GUARD, "BEFORE", guard, guard.replace(old, new))
    try:
        _replace(bind, ACTIVATE, "AFTER", activate, activate.replace(now, replacement))
    except Exception:
        _replace(bind, GUARD, "BEFORE", guard.replace(old, new), guard)
        raise


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name == "mysql":
        _migrate(bind)


def downgrade():
    bind = op.get_bind()
    for table in ("games", "game_autopilot_configs"):
        legacy = ("draw_interval_seconds IN (5, 8, 10, 15) OR "
                  "(game_rule = 'FULL_CARD' AND card_layout_version = 2 AND draw_interval_seconds IN (2, 3, 4))"
                  if table == "games" else
                  "draw_interval_seconds IN (5, 8, 10, 15) OR "
                  "(game_rule = 'FULL_CARD' AND draw_interval_seconds IN (2, 3, 4))")
        if bind.execute(text(f"SELECT COUNT(*) FROM {table} WHERE draw_interval_seconds IS NOT NULL "
                             f"AND NOT COALESCE(({legacy}), FALSE)")).scalar_one():
            raise RuntimeError("Expanded draw intervals are in use; downgrade refused")
    if bind.dialect.name == "mysql":
        if bind.execute(text("SELECT COUNT(*) FROM game_auto_draws WHERE status='RUNNING'")).scalar_one():
            raise RuntimeError("AUTO draws are active; deadline precision downgrade refused")
        _migrate(bind, backwards=True)
