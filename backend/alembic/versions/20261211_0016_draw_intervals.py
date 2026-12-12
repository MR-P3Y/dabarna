"""Allow integer draw intervals 1–10 and 15 and store precise deadlines."""
import json
import os
import re
from pathlib import Path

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
TRIGGER_FIELDS = (
    "TRIGGER_NAME", "EVENT_OBJECT_TABLE", "EVENT_MANIPULATION", "ACTION_TIMING",
    "ACTION_ORDER", "ACTION_ORIENTATION", "ACTION_STATEMENT", "DEFINER",
    "SQL_MODE", "CHARACTER_SET_CLIENT", "COLLATION_CONNECTION", "DATABASE_COLLATION",
)
TARGETS = {GUARD: "BEFORE", ACTIVATE: "AFTER"}


def _require(ok, message):
    if not ok:
        raise RuntimeError(message)


def _identifier(value):
    return "`" + value.replace("`", "``") + "`"


def _triggers(bind):
    rows = bind.execute(text(
        f"SELECT {','.join(TRIGGER_FIELDS)} FROM information_schema.TRIGGERS "
        "WHERE TRIGGER_SCHEMA=DATABASE() ORDER BY TRIGGER_NAME"
    )).all()
    return {row[0]: dict(zip(TRIGGER_FIELDS, row)) for row in rows}


def _snapshot(bind):
    identity = list(bind.execute(text("SELECT DATABASE(), @@server_uuid")).one())
    versions = bind.execute(text("SELECT version_num FROM alembic_version ORDER BY version_num")).scalars().all()
    columns = bind.execute(text(
        "SELECT COLUMN_NAME, DATA_TYPE, DATETIME_PRECISION, IS_NULLABLE, COLUMN_DEFAULT, EXTRA, COLUMN_COMMENT "
        "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='game_auto_draws' "
        "AND COLUMN_NAME IN ('next_draw_at','started_at') ORDER BY COLUMN_NAME"
    )).all()
    _require([r[0] for r in columns] == ["next_draw_at", "started_at"] and
             all(r[1] == "timestamp" and r[2] in (0, 6) and r[3] == "YES" and
                 r[4:] == (None, "", "") for r in columns), "unexpected AUTO timestamp column definition")
    _require(columns[0][2] == columns[1][2], "inconsistent AUTO timestamp precision")
    return {"identity": identity, "versions": list(versions), "precision": columns[0][2],
            "triggers": _triggers(bind)}


def _ddl(trigger, triggers):
    name = trigger["TRIGGER_NAME"]
    table = trigger["EVENT_OBJECT_TABLE"]
    event = trigger["EVENT_MANIPULATION"]
    timing = trigger["ACTION_TIMING"]
    _require(name in TARGETS and table == "games" and event == "UPDATE" and timing == TARGETS[name] and
             trigger["ACTION_ORIENTATION"] == "ROW", "unexpected trigger identity")
    user, host = trigger["DEFINER"].rsplit("@", 1)
    _require(all(re.fullmatch(r"[A-Za-z0-9_.:%-]+", value) for value in (user, host)),
             "unsupported trigger definer")
    siblings = sorted((t for t in triggers.values()
                       if t["EVENT_OBJECT_TABLE"] == table and t["EVENT_MANIPULATION"] == event and
                       t["ACTION_TIMING"] == timing and t["ACTION_ORDER"] > trigger["ACTION_ORDER"]),
                      key=lambda t: t["ACTION_ORDER"])
    order = f" PRECEDES {_identifier(siblings[0]['TRIGGER_NAME'])}" if siblings else ""
    return (f"CREATE DEFINER={_identifier(user)}@{_identifier(host)} TRIGGER {_identifier(name)} "
            f"{timing} {event} ON {_identifier(table)} FOR EACH ROW{order} "
            f"{trigger['ACTION_STATEMENT']}")


def _settings(bind, trigger):
    charset = trigger["CHARACTER_SET_CLIENT"]
    collation = trigger["COLLATION_CONNECTION"]
    _require(all(re.fullmatch(r"[A-Za-z0-9_]+", v) for v in (charset, collation)), "invalid trigger charset")
    bind.execute(text("SET SESSION sql_mode=:mode"), {"mode": trigger["SQL_MODE"]})
    bind.exec_driver_sql(f"SET NAMES {charset} COLLATE {collation}")


def _create(bind, trigger, triggers):
    previous = bind.execute(text(
        "SELECT @@session.sql_mode, @@session.character_set_client, @@session.collation_connection, "
        "@@session.character_set_connection, @@session.character_set_results"
    )).one()
    database_collation = bind.execute(text("SELECT @@collation_database")).scalar_one()
    _require(database_collation == trigger["DATABASE_COLLATION"], "database collation changed")
    ddl = _ddl(trigger, triggers)
    try:
        _settings(bind, trigger)
        bind.exec_driver_sql(ddl, execution_options={"no_parameters": True})
    finally:
        bind.execute(text(
            "SET SESSION sql_mode=:mode, character_set_client=:client, "
            "character_set_connection=:connection, collation_connection=:collation, character_set_results=:results"
        ), dict(zip(("mode", "client", "collation", "connection", "results"), previous)))


def _creation_preflight(bind, triggers):
    user, binlog, trust, db_collation = bind.execute(text(
        "SELECT CURRENT_USER(), @@GLOBAL.log_bin, @@GLOBAL.log_bin_trust_function_creators, @@collation_database"
    )).one()
    grants = bind.execute(text("SHOW GRANTS FOR CURRENT_USER")).scalars().all()
    global_grants = " ".join(line.upper().split(" ON *.*", 1)[0] for line in grants if " ON *.*" in line.upper())
    trigger_grant = any(re.search(r"\b(?:TRIGGER|ALL PRIVILEGES)\b", line.upper().split(" ON ", 1)[0])
                        for line in grants)
    super_grant = bool(re.search(r"\b(?:SUPER|ALL PRIVILEGES)\b", global_grants))
    definer_grant = super_grant or bool(re.search(r"\b(?:SET_USER_ID|SET_ANY_DEFINER)\b", global_grants))
    _require(trigger_grant and (not binlog or trust or super_grant), "trigger creation grants not verified")
    for name in TARGETS:
        trigger = triggers[name]
        _require(user == trigger["DEFINER"] or definer_grant, "migration account cannot recreate existing definer")
        _require(db_collation == trigger["DATABASE_COLLATION"], "database collation changed")


def _precision(bind, digits):
    kind = "TIMESTAMP(6)" if digits == 6 else "TIMESTAMP"
    bind.exec_driver_sql(f"ALTER TABLE game_auto_draws MODIFY next_draw_at {kind} NULL DEFAULT NULL, "
                         f"MODIFY started_at {kind} NULL DEFAULT NULL")


def _same_definition(a, b):
    # Missing peers can temporarily shift ordinal values during recovery.
    return a is not None and b is not None and all(a[k] == b[k] for k in TRIGGER_FIELDS if k != "ACTION_ORDER")


def verify_upgrade(bind, journal):
    """Check the final revision and schema against the completed upgrade journal."""
    _require(journal["before"]["versions"] == [down_revision] and journal["intended"]["precision"] == 6,
             "expected an upgrade journal")
    expected = {**journal["intended"], "versions": [revision]}
    _require(_snapshot(bind) == expected, "upgraded schema differs from journal; keep writers stopped")


def recover(bind, journal, *, verify_only=False):
    """Restore only the two known definitions and original precision, never rows."""
    before, intended = journal["before"], journal["intended"]
    current = _snapshot(bind)
    _require(current["identity"] == before["identity"], "journal database identity mismatch")
    _require(current["versions"] == before["versions"], "revision changed; recovery refused")
    actual, original, changed = current["triggers"], before["triggers"], intended["triggers"]
    _require({k: v for k, v in actual.items() if k not in TARGETS}.keys() ==
             {k: v for k, v in original.items() if k not in TARGETS}.keys(),
             "unrelated trigger inventory changed")
    for name in actual:
        if name in TARGETS:
            _require(_same_definition(actual[name], original[name]) or _same_definition(actual[name], changed[name]),
                     f"unreviewed definition for {name}; recovery refused")
        else:
            _require(_same_definition(actual[name], original[name]), f"unrelated trigger {name} changed")
    if verify_only:
        _require(current == before, "recovery contract does not match the journal")
        return
    _creation_preflight(bind, original)
    for name in TARGETS:
        if _same_definition(actual.get(name), original[name]):
            continue
        if name in actual:
            bind.exec_driver_sql(f"DROP TRIGGER {_identifier(name)}")
        _create(bind, original[name], original)
    if current["precision"] != before["precision"]:
        if before["precision"] == 0:
            _reject_fractional_data(bind)
        _precision(bind, before["precision"])
    _require(_snapshot(bind) == before, "restored schema differs from journal; keep writers stopped")


def _reject_fractional_data(bind):
    _require(not bind.execute(text(
        "SELECT EXISTS(SELECT 1 FROM game_auto_draws WHERE MICROSECOND(next_draw_at)<>0 OR MICROSECOND(started_at)<>0)"
    )).scalar_one(), "fractional deadlines exist; precision reduction would alter stored data")


def _journal(bind, before, intended):
    output = os.environ.get("DAVARNA_PR77_DDL_JOURNAL")
    _require(output, "DAVARNA_PR77_DDL_JOURNAL must name a new file in a private directory")
    path = Path(output)
    _require(path.is_absolute() and path.parent.is_dir() and not path.parent.is_symlink() and
             not path.parent.stat().st_mode & 0o077, "migration journal directory must be private")
    payload = {"before": before, "intended": intended,
               "show_create": {name: dict(bind.exec_driver_sql(f"SHOW CREATE TRIGGER {_identifier(name)}").mappings().one())
                               for name in TARGETS}}
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as file:
        json.dump(payload, file, indent=2, default=str)
        file.flush()
        os.fsync(file.fileno())
    descriptor = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return payload


def _migrate(bind, *, backwards=False):
    before = _snapshot(bind)
    expected_rev = revision if backwards else down_revision
    _require(before["versions"] == [expected_rev] and before["precision"] == (6 if backwards else 0),
             "unexpected Alembic revision or timestamp precision")
    original = before["triggers"]
    new = {name: dict(value) for name, value in original.items()}
    old_clause, new_clause = (NEW_GUARD, OLD_GUARD) if backwards else (OLD_GUARD, NEW_GUARD)
    now, replacement = ("UTC_TIMESTAMP(6)", "UTC_TIMESTAMP()") if backwards else ("UTC_TIMESTAMP()", "UTC_TIMESTAMP(6)")
    for name, old, updated, count in ((GUARD, old_clause, new_clause, 1), (ACTIVATE, now, replacement, 2)):
        _require(name in original and original[name]["ACTION_STATEMENT"].count(old) == count,
                 "unexpected draw trigger body; migration refused before DDL")
        _ddl(original[name], original)
        new[name]["ACTION_STATEMENT"] = original[name]["ACTION_STATEMENT"].replace(old, updated)
    intended = {**before, "triggers": new, "precision": 0 if backwards else 6}
    _creation_preflight(bind, original)
    journal = _journal(bind, before, intended)
    try:
        for name in TARGETS:
            bind.exec_driver_sql(f"DROP TRIGGER {_identifier(name)}")
            _create(bind, new[name], new)
        _precision(bind, intended["precision"])
        _require(_snapshot(bind) == intended, "trigger metadata or column precision changed unexpectedly")
    except BaseException as failure:
        try:
            recover(bind, journal)
        except BaseException as recovery_failure:
            raise RuntimeError("DDL recovery incomplete; keep writers stopped and use the persisted journal") from recovery_failure
        raise failure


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
        _reject_fractional_data(bind)
        _migrate(bind, backwards=True)
