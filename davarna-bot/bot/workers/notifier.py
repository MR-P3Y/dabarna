from __future__ import annotations

import asyncio
import json
import math
import logging
import time
from html import escape as html_escape
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)

from bot.services.game_rules import rule_kind
from bot.config import settings
from bot.keyboards.crypto import admin_crypto_item_kb
from bot.services.api_client import ApiClient
from bot.services.admin_topics import ensure_topic_rules, forum_enabled, now_stamp, send_to_topic
from bot.services.jalali import format_jalali_datetime
from bot.services.user_topics import (
    game_topic_title as user_game_topic_title,
    game_start_announcement_topic,
    game_topic_name_for_id,
    topic_id as user_topic_id,
    send_to_game_topic,
    send_to_topic as send_to_user_topic,
)
from bot.services.user_forum_navigation import navigation_keyboard
from bot.services.lifecycle_delivery import deliver_lifecycle_event
from bot.services.public_rules import cancellation_notice_text
from bot.services import forum_outbox
from bot.services.notify_store import (
    get_event_marker,
    get_last_seen_count,
    get_meta_marker,
    get_subscribers,
    list_tracked_game_ids,
    set_event_marker,
    set_last_seen_count,
    set_meta_marker,
    unsubscribe,
)
from bot.services.tg_display import resolve_tg_identity
from bot.services.ui import panel

logger = logging.getLogger(__name__)
_crypto_admin_delivered: set[int] = set()
_crypto_user_delivered: set[int] = set()
_crypto_pending_delivered: set[int] = set()
_crypto_variance_delivered: set[int] = set()


@dataclass(slots=True)
class _SendJob:
    game_id: int
    user_id: int
    text: str


@dataclass(slots=True)
class _SendStats:
    processed: int = 0
    ok: int = 0
    dead_fail: int = 0
    transient_fail: int = 0
    retry_after_hits: int = 0


def _fmt_last(nums: list[int], n: int = 10) -> str:
    tail = nums[-n:] if len(nums) > n else nums
    return "، ".join(str(x) for x in tail)


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _fmt_toman(value: Any) -> str:
    return f"{_to_int(value, 0):,} تومان"


async def _process_crypto_notifications(bot: Bot, api: ApiClient) -> None:
    payload = await api.bot_crypto_notifications(limit=30)

    for item in payload.get("admin") or []:
        invoice_id = _to_int(item.get("id"), 0)
        tg_user_id = _to_int(item.get("tg_user_id"), 0)
        if invoice_id <= 0:
            continue
        if invoice_id in _crypto_admin_delivered:
            try:
                await api.bot_ack_crypto_notification(invoice_id, audience="admin")
                _crypto_admin_delivered.discard(invoice_id)
            except Exception:
                logger.exception("crypto admin notification ack retry failed: invoice_id=%s", invoice_id)
            continue
        status = str(item.get("status") or "").upper()
        display_name = await resolve_tg_identity(
            bot,
            tg_user_id,
            username=str(item.get("tg_username") or "").strip() or None,
        )
        if status == "NEEDS_REVIEW":
            title = "واریز رمزارز نیازمند بررسی"
            status_line = "⚠️ وضعیت: <b>نیازمند بررسی ادمین</b>"
        else:
            title = "واریز رمزارز تایید خودکار"
            status_line = "✅ وضعیت: <b>کیف پول خودکار شارژ شد</b>"
        text = panel(
            title,
            "#واریز #رمزارز\n"
            f"🧾 فاکتور: <b>{invoice_id}</b>\n"
            f"👤 کاربر: <b>{html_escape(display_name)}</b>\n"
            f"💵 مبلغ کیف پول: <b>{_fmt_toman(item.get('amount_toman'))}</b>\n"
            f"💎 مبلغ شبکه: <code>{html_escape(str(item.get('paid_amount_crypto') or item.get('amount_crypto') or '0'))} "
            f"{html_escape(str(item.get('asset') or ''))}</code>\n"
            f"🌐 شبکه: <b>{html_escape(str(item.get('network') or '—'))}</b>\n"
            f"🔗 تراکنش: <code>{html_escape(str(item.get('tx_hash') or '—'))}</code>\n"
            f"{status_line}",
        )
        markup = admin_crypto_item_kb(
            invoice_id=invoice_id,
            status=status,
            tg_user_id=tg_user_id,
        )
        sent = await send_to_topic(
            bot,
            name="deposit",
            text=text,
            reply_markup=markup,
            parse_mode="HTML",
            disable_notification=status != "NEEDS_REVIEW",
        )
        if not sent and bool(settings.ADMIN_TOPIC_ENABLE_DM_FALLBACK):
            for admin_id in sorted(settings.admin_ids):
                try:
                    await bot.send_message(
                        chat_id=int(admin_id),
                        text=text,
                        reply_markup=markup,
                        parse_mode="HTML",
                    )
                    sent = True
                    break
                except Exception:
                    continue
        if sent:
            _crypto_admin_delivered.add(invoice_id)
            try:
                await api.bot_ack_crypto_notification(invoice_id, audience="admin")
                _crypto_admin_delivered.discard(invoice_id)
            except Exception:
                logger.exception("crypto admin notification ack failed: invoice_id=%s", invoice_id)

    for item in payload.get("user") or []:
        invoice_id = _to_int(item.get("id"), 0)
        tg_user_id = _to_int(item.get("tg_user_id"), 0)
        if invoice_id <= 0 or tg_user_id <= 0:
            continue
        if invoice_id in _crypto_user_delivered:
            try:
                await api.bot_ack_crypto_notification(invoice_id, audience="user")
                _crypto_user_delivered.discard(invoice_id)
            except Exception:
                logger.exception("crypto user notification ack retry failed: invoice_id=%s", invoice_id)
            continue
        status = str(item.get("status") or "").upper()
        if status == "CREDITED":
            text = panel(
                "واریز رمزارز تایید شد",
                f"✅ وضعیت: <b>پرداخت تایید شد</b>\n"
                f"💵 مبلغ افزوده‌شده: <b>{_fmt_toman(item.get('amount_toman'))}</b>\n"
                f"🔗 کد پیگیری شبکه:\n<code>{html_escape(str(item.get('tx_hash') or '—'))}</code>",
            )
        elif status == "REJECTED":
            text = panel(
                "واریز رمزارز رد شد",
                f"❌ وضعیت: <b>ردشده</b>\n"
                f"💵 مبلغ درخواست: <b>{_fmt_toman(item.get('amount_toman'))}</b>\n"
                f"علت: {html_escape(str(item.get('failure_reason') or 'تراکنش تایید نشد.'))}",
            )
        else:
            continue
        try:
            await bot.send_message(chat_id=tg_user_id, text=text, parse_mode="HTML")
        except Exception:
            continue
        _crypto_user_delivered.add(invoice_id)
        try:
            await api.bot_ack_crypto_notification(invoice_id, audience="user")
            _crypto_user_delivered.discard(invoice_id)
        except Exception:
            logger.exception("crypto user notification ack failed: invoice_id=%s", invoice_id)

    for item in payload.get("pending") or []:
        invoice_id = _to_int(item.get("id"), 0)
        if invoice_id <= 0:
            continue
        if invoice_id in _crypto_pending_delivered:
            try:
                await api.bot_ack_crypto_notification(invoice_id, audience="pending")
                _crypto_pending_delivered.discard(invoice_id)
            except Exception:
                logger.exception("crypto pending alert ack retry failed: invoice_id=%s", invoice_id)
            continue
        text = panel(
            "هشدار فاکتور رمزارز معلق",
            "#هشدار #رمزارز #پرداخت_معلق\n"
            f"🧾 فاکتور: <b>{invoice_id}</b>\n"
            f"👤 شناسه تلگرام: <code>{_to_int(item.get('tg_user_id'), 0)}</code>\n"
            f"💵 مبلغ: <b>{_fmt_toman(item.get('amount_toman'))}</b>\n"
            f"💎 مبلغ شبکه: <code>{html_escape(str(item.get('amount_crypto') or '0'))} "
            f"{html_escape(str(item.get('asset') or ''))}</code>\n"
            f"🌐 شبکه: <b>{html_escape(str(item.get('network') or '—'))}</b>\n"
            f"وضعیت: <b>{html_escape(str(item.get('status') or '—'))}</b>",
        )
        sent = await send_to_topic(
            bot,
            name="alerts",
            text=text,
            parse_mode="HTML",
            reply_markup=admin_crypto_item_kb(
                invoice_id=invoice_id,
                status=str(item.get("status") or ""),
                tg_user_id=_to_int(item.get("tg_user_id"), 0),
            ),
        )
        if not sent:
            continue
        _crypto_pending_delivered.add(invoice_id)
        try:
            await api.bot_ack_crypto_notification(invoice_id, audience="pending")
            _crypto_pending_delivered.discard(invoice_id)
        except Exception:
            logger.exception("crypto pending alert ack failed: invoice_id=%s", invoice_id)

    for item in payload.get("variance") or []:
        invoice_id = _to_int(item.get("id"), 0)
        if invoice_id <= 0:
            continue
        if invoice_id in _crypto_variance_delivered:
            try:
                await api.bot_ack_crypto_notification(invoice_id, audience="variance")
                _crypto_variance_delivered.discard(invoice_id)
            except Exception:
                logger.exception("crypto variance alert ack retry failed: invoice_id=%s", invoice_id)
            continue
        variance = str(item.get("payment_variance") or "").upper()
        variance_label = "پرداخت ناقص" if variance == "UNDERPAID" else "پرداخت اضافی"
        text = panel(
            f"هشدار {variance_label} رمزارز",
            "#هشدار #رمزارز #اختلاف_مبلغ\n"
            f"🧾 فاکتور: <b>{invoice_id}</b>\n"
            f"👤 شناسه تلگرام: <code>{_to_int(item.get('tg_user_id'), 0)}</code>\n"
            f"💎 مبلغ فاکتور: <code>{html_escape(str(item.get('amount_crypto') or '0'))} "
            f"{html_escape(str(item.get('asset') or ''))}</code>\n"
            f"💰 مبلغ دریافتی: <code>{html_escape(str(item.get('paid_amount_crypto') or '0'))} "
            f"{html_escape(str(item.get('asset') or ''))}</code>\n"
            f"📏 اختلاف: <code>{html_escape(str(item.get('variance_amount_crypto') or '0'))} "
            f"{html_escape(str(item.get('asset') or ''))}</code>\n"
            f"🔗 تراکنش: <code>{html_escape(str(item.get('tx_hash') or '—'))}</code>",
        )
        sent = await send_to_topic(
            bot,
            name="alerts",
            text=text,
            parse_mode="HTML",
            reply_markup=admin_crypto_item_kb(
                invoice_id=invoice_id,
                status=str(item.get("status") or ""),
                tg_user_id=_to_int(item.get("tg_user_id"), 0),
            ),
        )
        if not sent:
            continue
        _crypto_variance_delivered.add(invoice_id)
        try:
            await api.bot_ack_crypto_notification(invoice_id, audience="variance")
            _crypto_variance_delivered.discard(invoice_id)
        except Exception:
            logger.exception("crypto variance alert ack failed: invoice_id=%s", invoice_id)


def _as_int_list(values: Any) -> list[int]:
    if not isinstance(values, list):
        return []
    out: list[int] = []
    for v in values:
        try:
            out.append(int(v))
        except Exception:
            continue
    return out


def _latest_event(events: list[dict], kind: str) -> dict | None:
    for ev in events or []:
        if str((ev or {}).get("kind") or "").strip().upper() == kind:
            return ev
    return None


def _event_payload(event: dict | None) -> dict[str, Any]:
    payload = (event or {}).get("payload_json")
    return payload if isinstance(payload, dict) else {}


def _event_created_ts(event: dict | None) -> float | None:
    raw = str((event or {}).get("created_at") or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return float(dt.timestamp())


def _is_recent_event_for_runtime(event: dict | None, runtime_started_ts: float, *, skew_sec: float = 3.0) -> bool:
    created_ts = _event_created_ts(event)
    if created_ts is None:
        return False
    return created_ts >= (runtime_started_ts - float(skew_sec))


def _prize_amount(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _amount_text(amount: int | None) -> str:
    return f"{amount:,} تومان" if amount is not None else "مبلغ قابل تأیید نیست"


def _winner_shares(game: dict, payload: dict, bucket: str) -> dict[int, list[tuple[int, int | None]]]:
    """Use the settled owners, matching explicit event receipts by card and both identities."""
    cards = game.get(f"{bucket}_winner_card_ids") or []
    users = game.get(f"{bucket}_winner_user_ids") or []
    recipients = game.get(f"{bucket}_winner_tg_user_ids") or []
    if not all(isinstance(v, list) for v in (cards, users, recipients)):
        return {}
    if len(cards) != len(users) or len(cards) != len(recipients):
        return {}
    if not all(type(cid) is int and cid > 0 for cid in cards) or len(cards) != len(set(cards)):
        return {}

    rows = payload.get("winner_users")
    receipts = {}
    if isinstance(rows, list) and len(rows) == len(cards):
        for row in rows:
            if not isinstance(row, dict):
                break
            identity = tuple(row.get(k) for k in ("card_id", "user_id", "tg_user_id"))
            if not all(type(v) is int and v > 0 for v in identity) or identity in receipts:
                break
            receipts[identity] = _prize_amount(row.get("amount"))
    owners = list(zip(cards, users, recipients))
    if (not all(type(v) is int for owner in owners for v in owner)
            or set(receipts) != set(owners)):
        receipts.clear()
    # A complete set of shares must reconcile to the recorded event total.
    if receipts and "amount_total" in payload and all(n is not None for n in receipts.values()):
        if _prize_amount(payload["amount_total"]) != sum(receipts.values()):
            receipts.clear()
    grouped = {}
    for card_id, uid, tg_uid in owners:
        if type(uid) is int and uid > 0 and type(tg_uid) is int and tg_uid > 0:
            grouped.setdefault(tg_uid, []).append((card_id, receipts.get((card_id, uid, tg_uid))))
    return grouped


def _personal_amount(cards: list[tuple[int, int | None]]) -> str:
    amounts = [amount for _, amount in cards]
    return _amount_text(sum(amounts) if amounts and None not in amounts else None)


def _fmt_cards(items: list[tuple[int, int | None]]) -> str:
    return "، ".join(str(card_id) for card_id, _ in items)


async def _fmt_winner_rows(bot: Bot, grouped: dict) -> str:
    lines = []
    for tg_uid, cards in sorted(grouped.items()):
        display_name = await resolve_tg_identity(bot, tg_uid)
        lines.append(f"• <b>{html_escape(display_name)}</b> | کارت: <code>{_fmt_cards(cards)}</code> | سهم: {_personal_amount(cards)}")
    return "\n".join(lines) or "هنوز ثبت نشده"


def _winners_topic_kb(game_id: int | None = None):
    kb = InlineKeyboardBuilder()
    if game_id is not None and int(game_id) > 0:
        kb.button(text="🏆 مشاهده کارت‌های برنده همین بازی", callback_data=f"admin:games:winners:{int(game_id)}:ENDED:0")
        kb.button(text="🧾 گزارش بازی", callback_data=f"admin:games:report:{int(game_id)}:ENDED:0")
    kb.button(text="🏆 آرشیو کارت‌های برنده", callback_data="admin:games:winners:archive:0")
    kb.button(text="🛠 ادمین بازی", callback_data="admin:games")
    kb.button(text="📡 داشبورد عملیات", callback_data="admin:ops:dashboard")
    kb.adjust(1)
    return kb.as_markup()


def _games_topic_kb(game_id: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="👁 مشاهده بازی", callback_data=f"admin:games:view:{int(game_id)}:LOBBY|RUNNING|ENDED:0")
    kb.button(text="📡 مانیتور بازی", callback_data=f"admin:games:monitor:{int(game_id)}:LOBBY|RUNNING|ENDED:0")
    kb.button(text="🛠 ادمین بازی", callback_data="admin:games")
    kb.button(text="🏆 آرشیو کارت‌های برنده", callback_data="admin:games:winners:archive:0")
    kb.button(text="📡 داشبورد عملیات", callback_data="admin:ops:dashboard")
    kb.adjust(1)
    return kb.as_markup()


def _event_time_text(event: dict | None) -> str:
    dt = _parse_dt((event or {}).get("created_at"))
    if dt is None:
        return now_stamp()
    return format_jalali_datetime(dt, seconds=True, tz_name=str(settings.ADMIN_TOPIC_TIMEZONE or "Asia/Tehran"))


def _called_numbers_from_report(report: dict) -> list[int]:
    out: list[int] = []
    for item in (report.get("called_numbers") or []):
        if isinstance(item, dict):
            n = _to_int(item.get("number"), 0)
        else:
            n = _to_int(item, 0)
        if n > 0:
            out.append(n)
    return out


def _purchase_card_ids_from_events(events: list[dict]) -> list[int]:
    card_ids: set[int] = set()
    for ev in events or []:
        if str((ev or {}).get("kind") or "").strip().upper() != "CARDS_PURCHASED":
            continue
        payload = _event_payload(ev)
        for x in payload.get("card_ids") or []:
            n = _to_int(x, 0)
            if n > 0:
                card_ids.add(n)
    return sorted(card_ids)


def _fmt_int_list(values: list[int], *, max_items: int = 120) -> str:
    if not values:
        return "—"
    if len(values) <= max_items:
        return ", ".join(str(x) for x in values)
    head = ", ".join(str(x) for x in values[:max_items])
    return f"{head}, ... (مابقی حذف شد)"


def _fa_game_status(status: str | None) -> str:
    raw = str(status or "").strip().upper()
    mapping = {
        "LOBBY": "در انتظار شروع",
        "RUNNING": "در حال اجرا",
        "ACTIVE": "در حال اجرا",
        "ENDED": "پایان‌یافته",
    }
    return mapping.get(raw, "نامشخص")


def _end_reason_fa(reason: str | None) -> str:
    raw = str(reason or "").strip().upper()
    mapping = {
        "ROW_WIN": "برد تمام",
        "LINE_WIN": "برد خطی (۵ عدد یک ردیف)",
        "FULL_CARD_WIN": "برد پرکردنی (۱۵ عدد کامل)",
        "COL_WIN": "برد تورنا",
        "MANUAL_END": "پایان دستی",
        "LOBBY_CLOSED": "بسته شدن لابی",
    }
    return mapping.get(raw, "نامشخص")


def _meta_int(key: str, default: int = 0) -> int:
    try:
        return int(get_meta_marker(key, str(int(default))) or default)
    except Exception:
        return int(default)


def _set_meta_int(key: str, value: int) -> None:
    set_meta_marker(key, str(int(value)))


def _throttle_alert(meta_key: str, *, window_sec: int = 180) -> bool:
    now_ts = int(time.time())
    prev = _meta_int(meta_key, 0)
    if prev > 0 and (now_ts - prev) < int(window_sec):
        return False
    _set_meta_int(meta_key, now_ts)
    return True


async def _send_operational_alert(bot: Bot, *, title: str, detail: str, throttle_key: str) -> None:
    if not _throttle_alert(throttle_key):
        return
    text = panel(
        "هشدار فوری",
        "#فوری #پایش_عملیاتی\n"
        f"🕒 زمان: <code>{now_stamp()}</code>\n"
        f"🔎 نوع: <b>{title}</b>\n"
        f"جزئیات: <code>{detail}</code>",
    )
    await send_to_topic(bot, name="alerts", text=text, parse_mode="HTML", disable_notification=False)


def _is_user_forum_game(report: dict) -> bool:
    target_group_id = settings.USER_FORUM_CHAT_ID or settings.BOT_JOIN_GROUP_ID
    if target_group_id is None:
        return False
    game = report.get("game") or {}
    game_group_id = _to_int(game.get("tg_group_id"), 0)
    return game_group_id != 0 and game_group_id == int(target_group_id)


def _game_rule_notice_line(game: dict) -> str:
    """Show stored rules for each game, regardless of Telegram topic."""
    rule = rule_kind(game)
    if rule == "UNKNOWN":
        return "⚠️ قانون و ساختار ذخیره‌شدهٔ بازی ناقص یا ناسازگار است.\n"
    if rule == "FULL_CARD":
        return "🏆 قانون: <b>پرکردنی ۱۵ عدد کامل؛ بدون تورنا</b>\n"
    if rule == "LINE":
        return "🃏 کارت: <b>۳ ردیف × ۹ ستون، ۵ عدد در هر ردیف</b>\n🏆 برد: <b>تورنا ۳ عدد از یک ردیف؛ خطی ۵ عدد از یک ردیف</b>\n"
    return "🃏 کارت قدیمی: <b>۴×۵، شامل ۲۰ عدد</b>\n🏆 برد قدیمی: <b>تورنا ستون ۴ عددی؛ تکمیل ردیف ۵ عددی</b>\n"


def _game_start_draw_line(event: dict | None) -> str:
    payload = _event_payload(event)
    mode = str(payload.get("draw_mode") or "").upper()
    interval = _to_int(payload.get("draw_interval_seconds"), 0)
    if mode == "AUTO":
        if interval > 0:
            return f"⚡ اعلام اعداد: <b>خودکار</b> • هر <b>{interval} ثانیه</b>"
        return "⚡ اعلام اعداد: <b>خودکار</b>"
    if mode == "MANUAL":
        return "🔢 اعلام اعداد: <b>دستی</b> • توسط ادمین"
    return ""


# Countdown uses the *existing* scheduled_start_at written by Autopilot.
# No additional scheduler, game mutation, or repeated Telegram per-second edits.
def _autopilot_countdown_notice_state(game: dict, *, now_ts: float | None = None) -> tuple[str, int] | None:
    if str(game.get("status") or "").upper() != "LOBBY":
        return None
    if str(game.get("execution_source") or "ADMIN").upper() != "SYSTEM":
        return None
    if not bool(game.get("countdown_enabled")):
        return None
    scheduled_raw = str(game.get("scheduled_start_at") or "").strip()
    scheduled = _parse_dt(scheduled_raw)
    if scheduled is None:
        return None
    left = int(math.ceil(scheduled.timestamp() - (time.time() if now_ts is None else now_ts)))
    notice_window = _to_int(game.get("announce_before_seconds"), 0) or _to_int(game.get("countdown_seconds"), 30)
    if not 0 < left <= max(5, min(notice_window, 86400)):
        return None
    return scheduled.isoformat(), left


def _is_configured_game_lane(game: dict) -> bool:
    expected = {"LOW": "game_low", "MEDIUM": "game_medium", "HIGH": "game_high"}.get(game.get("game_level"))
    return expected is not None and game_topic_name_for_id(game.get("tg_topic_id")) == expected


async def _notify_autopilot_start_countdown(bot: Bot, *, game_id: int, report: dict) -> bool:
    if not _is_user_forum_game(report):
        return False
    game = report.get("game") or {}
    topic = _to_int(game.get("tg_topic_id"), 0)
    if not _is_configured_game_lane(game):
        return False
    state = _autopilot_countdown_notice_state(game)
    if state is None:
        return False
    schedule_key, seconds_left = state
    mode = str(game.get("draw_mode") or "").upper()
    mode_label = "خودکار" if mode == "AUTO" else "دستی توسط ادمین" if mode == "MANUAL" else "در حال آماده‌سازی"
    message = (
        f"⏳ <b>بازی #{game.get('display_code') or game_id} در آستانه شروع است!</b>\n"
        f"🎮 {user_game_topic_title(topic)}\n"
        f"⏱ شروع خودکار طبق ساعت سرور: <b>حدود {seconds_left} ثانیه دیگر</b>\n"
        f"🔢 شماره‌خوان: <b>{mode_label}</b>\n"
        "🃏 کارت‌های خود را آماده کنید. شروع قطعی پس از تأیید سیستم اعلام می‌شود."
    )
    # Two independent acknowledgments: one message in the game's own thread,
    # one in public announcements. A failure in one never duplicates the other.
    delivered = True
    expires_at = datetime.fromisoformat(schedule_key).timestamp()
    destinations = ["game"] if topic == user_topic_id("announce") else ["game", "announce"]
    start_topic = user_topic_id("game_start")
    if start_topic and start_topic not in {topic, user_topic_id("announce")}:
        destinations.append("game_start")
    for destination in destinations:
        marker_key = f"autopilot_countdown_notice:{int(game_id)}:{destination}"
        if get_meta_marker(marker_key, "") == schedule_key:
            continue
        markup = navigation_keyboard(game_topic_id=topic, game_id=game_id, show_live=True)
        if destination == "game":
            sent = await send_to_game_topic(
                bot, game_topic_id=topic, text=message, parse_mode="HTML",
                reply_markup=markup, disable_notification=False, expires_at=expires_at,
                delivery_key=f"countdown:{game_id}:{destination}:{schedule_key}",
            )
        else:
            sent = await send_to_user_topic(
                bot, name=destination, text=message, parse_mode="HTML",
                reply_markup=markup, disable_notification=True, expires_at=expires_at,
                delivery_key=f"countdown:{game_id}:{destination}:{schedule_key}",
            )
        if sent:
            set_meta_marker(marker_key, schedule_key)
        else:
            delivered = False
    return delivered


async def _send_game_started_to_lane(bot: Bot, *, game_id: int, report: dict, event: dict | None = None) -> bool:
    if not _is_user_forum_game(report):
        return True
    game = report.get("game") or {}
    topic = _to_int(game.get("tg_topic_id"), 0)
    if topic == user_topic_id(game_start_announcement_topic()):
        return True
    if topic <= 0 or game_topic_name_for_id(topic) is None:
        return False
    if game.get("execution_source") == "SYSTEM" and not _is_configured_game_lane(game):
        return False
    mode_line = _game_start_draw_line(event)
    message = (
        f"🚀 <b>بازی #{game.get('display_code') or game_id} شروع شد!</b>\n"
        f"🎮 {user_game_topic_title(topic)}\n"
        f"{_game_rule_notice_line(game)}"
        f"{mode_line + chr(10) if mode_line else ''}"
        "🔢 اعداد را در بخش «اعداد زنده» دنبال کنید."
    )
    return await send_to_game_topic(
        bot, game_topic_id=topic, text=message, parse_mode="HTML",
        reply_markup=navigation_keyboard(game_topic_id=topic, game_id=game_id, show_live=True),
        disable_notification=False, delivery_key=f"started-lane:{game_id}:{(event or {}).get('id',0)}",
    )


async def _send_user_game_started_notice(bot: Bot, *, game_id: int, report: dict, event: dict | None = None) -> bool:
    if not _is_user_forum_game(report):
        return True
    game = report.get("game") or {}
    topic_id = _to_int(game.get("tg_topic_id"), 0)
    mode_line = _game_start_draw_line(event)
    text = (
        f"▶️ <b>بازی #{game.get('display_code') or game_id} شروع شد</b>\n"
        f"🎮 {user_game_topic_title(topic_id or None)}\n"
        f"{_game_rule_notice_line(game)}"
        f"{mode_line + chr(10) if mode_line else ''}"
        "🔢 اعداد بازی را در «اعداد زنده» ببینید.\n"
        "🃏 کارت‌های خود را در ربات دنبال کنید."
    )
    return await send_to_user_topic(
        bot, name=game_start_announcement_topic(), text=text, parse_mode="HTML",
        reply_markup=navigation_keyboard(game_topic_id=topic_id or None, game_id=game_id, show_live=True),
        disable_notification=False, delivery_key=f"started:{game_id}:{(event or {}).get('id',0)}",
    )

async def _send_user_game_created_notice(bot: Bot, *, game_id: int, report: dict, event: dict) -> bool:
    if not _is_user_forum_game(report):
        return True
    game = report.get("game") or {}
    topic_id = _to_int(game.get("tg_topic_id"), 0)
    text = (
        f"🎮 <b>بازی #{game.get('display_code') or game_id} | خرید کارت باز است</b>\n"
        f"🎯 {user_game_topic_title(topic_id or None)}\n"
        f"💳 قیمت هر کارت: <b>{_fmt_amount(_to_int(game.get('card_price'), 0))} تومان</b>\n"
        f"{_game_rule_notice_line(game)}"
        "👥 شروع بازی پس از احراز شرایط بازی تأیید می‌شود.\n"
        "⏳ شروع واقعی جداگانه اعلام می‌شود.\n"
        "🛒 برای خرید، ربات را خصوصی باز کنید."
    )
    return await send_to_user_topic(
        bot, name="announce", text=text, parse_mode="HTML",
        reply_markup=navigation_keyboard(game_topic_id=topic_id or None, game_id=game_id, show_rules=True),
        disable_notification=False,
    )

async def _send_user_game_ended_notice(bot: Bot, *, game_id: int, report: dict, end_reason: str | None, event_id: int) -> bool:
    if not _is_user_forum_game(report):
        return True
    game = report.get("game") or {}
    topic_id = _to_int(game.get("tg_topic_id"), 0)
    called = _called_numbers_from_report(report)
    text = (
        f"🏁 <b>بازی #{game.get('display_code') or game_id} پایان یافت</b>\n"
        f"🎮 {user_game_topic_title(topic_id or None)}\n"
        f"📌 نتیجه: {_end_reason_fa(end_reason)}\n"
        f"{_game_rule_notice_line(game)}"
        f"🔢 اعداد اعلام‌شده: <b>{len(called)}</b>\n"
        "🏆 جزئیات برندگان و کارت‌ها را در ربات ببینید."
    )
    return await send_to_user_topic(
        bot, name="results", text=text, parse_mode="HTML",
        reply_markup=navigation_keyboard(game_topic_id=topic_id or None, game_id=game_id),
        disable_notification=False, delivery_key=f"ended:{game_id}:{event_id}",
    )

async def _send_user_live_number_notice(
    bot: Bot,
    *,
    game_id: int,
    game_topic_id: int | None,
    number: int,
    display_code: str | None = None,
    called_numbers: list[int],
) -> None:
    # One short message per draw: no repeated guide, inline keyboard or
    # verbose header (particularly important at five-second draw intervals).
    text = (
        f"🔢 <b>بازی #{display_code or game_id} | عدد {number}</b>\n"
        f"۱۰ عدد آخر: {_fmt_last(called_numbers, 10)}"
    )
    await send_to_user_topic(
        bot, name="live", text=text,
        parse_mode="HTML", disable_notification=True,
    )

async def _send_game_report_topic(
    bot: Bot, *, game_id: int, text: str,
) -> bool:
    """Only acknowledge the admin report if its configured destinations ACK.

    When topic delivery fails and DM fallback is configured, *all* eligible
    admin DMs must succeed. A partial fallback is retried (possible duplicate
    in successful DM destinations; Telegram has no send idempotency token).
    """
    sent_to_topic = await send_to_topic(
        bot, name="game_audit", text=text,
        reply_markup=_games_topic_kb(game_id), parse_mode="HTML",
    )
    if sent_to_topic:
        return True
    if not bool(settings.ADMIN_TOPIC_ENABLE_DM_FALLBACK):
        return False
    receivers = sorted(int(uid) for uid in settings.admin_ids if int(uid) > 0)
    if not receivers:
        return False
    all_sent = True
    for admin_uid in receivers:
        try:
            await bot.send_message(
                chat_id=int(admin_uid), text=text, parse_mode="HTML",
                reply_markup=_games_topic_kb(game_id),
            )
        except Exception:
            logger.exception(
                "admin game audit fallback failed: game=%s recipient=%s",
                game_id, admin_uid,
            )
            all_sent = False
    return all_sent


async def _send_game_started_report(bot: Bot, *, game_id: int, report: dict, event: dict) -> bool:
    g = report.get("game") or {}
    purchases = report.get("purchases") or {}
    events = report.get("events") or []

    cards_sold = _to_int(purchases.get("cards_sold"), 0)
    purchases_count = _to_int(purchases.get("purchases_count"), 0)
    sales_total = _to_int(purchases.get("sales_total"), 0)
    sold_amount = _to_int(g.get("sold_amount"), 0)
    prize_pool = _to_int(g.get("prize_pool"), 0)
    col_prize = _to_int(g.get("col_prize_amount"), 0)
    row_prize = _to_int(g.get("row_prize_amount"), 0)
    card_price = _to_int(g.get("card_price"), 0)
    rule = rule_kind(g)
    final_label = {"FULL_CARD": "پرکردنی", "LINE": "خطی", "LEGACY": "ردیفی"}.get(rule, "با قانون نامشخص")
    intermediate_prize = (
        "" if rule in ("FULL_CARD", "UNKNOWN")
        else f"🏆 جایزه برد تورنا: <b>{_fmt_amount(col_prize)} تومان</b>\n"
    )

    sold_card_ids = _purchase_card_ids_from_events(events)
    sold_cards_text = _fmt_int_list(sold_card_ids, max_items=160)
    coverage_note = ""
    if cards_sold > 0 and len(sold_card_ids) < cards_sold:
        coverage_note = (
            "\nℹ️ نمایش شناسه کارت‌ها بر اساس رخدادهای ثبت‌شده است و ممکن است بخشی از کارت‌های خیلی قدیمی در این گزارش نباشند."
        )

    text = panel(
        "شروع بازی",
        "#گزارش_بازی #شروع_بازی\n"
        f"🕒 زمان شروع: <code>{_event_time_text(event)}</code>\n"
        f"🎮 بازی: <b>#{game_id}</b>\n"
        f"{(_game_start_draw_line(event) + chr(10)) if _game_start_draw_line(event) else ''}"
        f"وضعیت: <b>{_fa_game_status(str(g.get('status') or 'RUNNING'))}</b>\n\n"
        f"💳 قیمت هر کارت: <b>{_fmt_amount(card_price)} تومان</b>\n"
        f"🧾 تعداد خریدها: <b>{_fmt_amount(purchases_count)}</b>\n"
        f"🃏 تعداد کارت فروخته‌شده: <b>{_fmt_amount(cards_sold)}</b>\n"
        f"💰 مبلغ فروش: <b>{_fmt_amount(max(sales_total, sold_amount))} تومان</b>\n"
        f"🎁 جایزه کل: <b>{_fmt_amount(prize_pool)} تومان</b>\n"
        f"{intermediate_prize}"
        f"🏁 جایزه برد {final_label}: <b>{_fmt_amount(row_prize)} تومان</b>\n\n"
        f"🪪 کارت‌های فروخته‌شده: <code>{sold_cards_text}</code>"
        f"{coverage_note}",
    )
    return await _send_game_report_topic(bot, game_id=game_id, text=text)


async def _send_game_ended_report(bot: Bot, *, game_id: int, report: dict, event: dict) -> bool:
    g = report.get("game") or {}
    rule = rule_kind(g)
    final_label = {"FULL_CARD": "پرکردنی", "LINE": "خطی", "LEGACY": "ردیفی"}.get(rule, "با قانون نامشخص")
    purchases = report.get("purchases") or {}
    events = report.get("events") or []
    payload = _event_payload(event)

    called = _called_numbers_from_report(report)
    last_number = called[-1] if called else None

    col_users = _as_int_list(g.get("col_winner_user_ids"))
    row_users = _as_int_list(g.get("row_winner_user_ids"))
    col_cards = _as_int_list(g.get("col_winner_card_ids"))
    row_cards = _as_int_list(g.get("row_winner_card_ids"))

    col_event = _latest_event(events, "PRIZE_COL")
    row_event = _latest_event(events, "PRIZE_ROW")
    col_paid_total = _to_int(_event_payload(col_event).get("amount_total"), 0)
    row_paid_total = _to_int(_event_payload(row_event).get("amount_total"), 0)
    intermediate_report = (
        "" if rule in ("FULL_CARD", "UNKNOWN") else
        f"🏆 جایزه تورنا (تعریف‌شده/پرداخت): <b>{_fmt_amount(_to_int(g.get('col_prize_amount'), 0))} تومان</b> / <b>{_fmt_amount(col_paid_total)} تومان</b>\n"
        f"👥 برندگان تورنا: <b>{_fmt_amount(len(set(col_users)))}</b> | کارت: <b>{_fmt_amount(len(set(col_cards)))}</b>\n"
    )

    text = panel(
        "پایان بازی",
        "#گزارش_بازی #پایان_بازی\n"
        f"🕒 زمان پایان: <code>{_event_time_text(event)}</code>\n"
        f"🎮 بازی: <b>#{game_id}</b>\n"
        f"📌 دلیل پایان: <b>{_end_reason_fa(payload.get('end_reason'))}</b>\n\n"
        f"💳 قیمت هر کارت: <b>{_fmt_amount(_to_int(g.get('card_price'), 0))} تومان</b>\n"
        f"🧾 تعداد خریدها: <b>{_fmt_amount(_to_int(purchases.get('purchases_count'), 0))}</b>\n"
        f"🃏 تعداد کارت فروخته‌شده: <b>{_fmt_amount(_to_int(purchases.get('cards_sold'), 0))}</b>\n"
        f"💰 مبلغ بازی (فروش): <b>{_fmt_amount(_to_int(g.get('sold_amount'), 0))} تومان</b>\n"
        f"🎁 جایزه کل: <b>{_fmt_amount(_to_int(g.get('prize_pool'), 0))} تومان</b>\n"
        f"{intermediate_report}"
        f"🏁 جایزه {final_label} (تعریف‌شده/پرداخت): <b>{_fmt_amount(_to_int(g.get('row_prize_amount'), 0))} تومان</b> / <b>{_fmt_amount(row_paid_total)} تومان</b>\n"
        f"👥 برندگان {final_label}: <b>{_fmt_amount(len(set(row_users)))}</b> | کارت: <b>{_fmt_amount(len(set(row_cards)))}</b>\n"
        f"🔢 تعداد اعداد خوانده‌شده: <b>{_fmt_amount(len(called))}</b>\n"
        f"📍 آخرین عدد: <b>{last_number if last_number is not None else '—'}</b>\n\n"
        f"🧾 اعداد خوانده‌شده به ترتیب نوبت:\n<code>{_fmt_int_list(called, max_items=200)}</code>",
    )
    return await _send_game_report_topic(bot, game_id=game_id, text=text)

def _fmt_amount(value: Any) -> str:
    try:
        return f"{int(value or 0):,}"
    except Exception:
        return str(value or 0)


def _parse_dt(value: Any) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except Exception:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _oldest_pending_info(items: list[dict]) -> tuple[int, int]:
    oldest_dt: datetime | None = None
    oldest_id = 0
    for it in items:
        dt = _parse_dt(it.get("created_at"))
        if dt is None:
            continue
        if oldest_dt is None or dt < oldest_dt:
            oldest_dt = dt
            oldest_id = _to_int(it.get("id"), 0)
    if oldest_dt is None:
        return 0, 0
    minutes = int((datetime.now(timezone.utc) - oldest_dt).total_seconds() // 60)
    return oldest_id, max(0, minutes)


async def _send_admin_sla_alert(
    bot: Bot,
    *,
    kind: str,
    count: int,
    oldest_id: int,
    oldest_minutes: int,
    threshold_minutes: int,
) -> None:
    if not forum_enabled():
        return

    kind_title = "واریز" if kind == "deposit" else "برداشت"
    tag = "#واریز" if kind == "deposit" else "#برداشت"
    text = panel(
        "هشدار تاخیر بررسی",
        "#فوری #تاخیر_بررسی " + tag + "\n"
        f"🕒 زمان: <code>{now_stamp()}</code>\n"
        f"نوع درخواست: <b>{kind_title}</b>\n"
        f"تعداد در انتظار: <b>{count}</b>\n"
        f"قدیمی‌ترین شناسه: <b>{oldest_id if oldest_id > 0 else '—'}</b>\n"
        f"زمان انتظار قدیمی‌ترین: <b>{oldest_minutes}</b> دقیقه\n"
        f"حد مجاز تنظیم‌شده: <b>{threshold_minutes}</b> دقیقه\n\n"
        "لطفا بررسی را در اولویت قرار دهید.",
    )
    await send_to_topic(bot, name="alerts", text=text, parse_mode="HTML", disable_notification=False)


async def _send_admin_summary(
    bot: Bot,
    *,
    title: str,
    tag: str,
    pending_deposits: list[dict],
    pending_withdraws: list[dict],
    active_games_count: int,
    lobby_games_count: int,
) -> None:
    if not forum_enabled():
        return

    dep_total = sum(max(0, _to_int(it.get("amount"), 0)) for it in pending_deposits)
    wdr_total = sum(max(0, _to_int(it.get("amount"), 0)) for it in pending_withdraws)
    dep_old_id, dep_old_min = _oldest_pending_info(pending_deposits)
    wdr_old_id, wdr_old_min = _oldest_pending_info(pending_withdraws)

    text = panel(
        title,
        f"{tag} #ادمین\n"
        f"🕒 زمان: <code>{now_stamp()}</code>\n\n"
        f"📥 واریزهای در انتظار: <b>{len(pending_deposits)}</b>\n"
        f"💵 مجموع مبلغ واریزهای در انتظار: <b>{_fmt_amount(dep_total)}</b>\n"
        f"قدیمی‌ترین واریز: <b>{dep_old_id if dep_old_id > 0 else '—'}</b> | <b>{dep_old_min}</b> دقیقه\n\n"
        f"📤 برداشت‌های در انتظار: <b>{len(pending_withdraws)}</b>\n"
        f"💵 مجموع مبلغ برداشت‌های در انتظار: <b>{_fmt_amount(wdr_total)}</b>\n"
        f"قدیمی‌ترین برداشت: <b>{wdr_old_id if wdr_old_id > 0 else '—'}</b> | <b>{wdr_old_min}</b> دقیقه\n\n"
        f"🎮 بازی‌های در حال اجرا: <b>{active_games_count}</b>\n"
        f"🕹 بازی‌های در انتظار شروع: <b>{lobby_games_count}</b>",
    )
    await send_to_topic(bot, name="general", text=text, parse_mode="HTML")


def _admin_local_now() -> datetime:
    tz_name = str(settings.ADMIN_TOPIC_TIMEZONE or "Asia/Tehran").strip() or "Asia/Tehran"
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = timezone.utc
    return datetime.now(tz)


def _daily_revenue_window(now_local: datetime) -> tuple[datetime, datetime]:
    trigger_hour = max(0, min(23, int(settings.ADMIN_TOPIC_DAILY_REVENUE_HOUR_LOCAL or 15)))
    end_local = now_local.replace(hour=trigger_hour, minute=0, second=0, microsecond=0)
    if now_local < end_local:
        end_local -= timedelta(days=1)
    start_local = end_local - timedelta(days=1)
    return start_local, end_local


async def _send_income_daily_summary(bot: Bot, api: ApiClient, *, now_local: datetime) -> None:
    if not forum_enabled():
        return

    start_local, end_local = _daily_revenue_window(now_local)
    range_to = end_local - timedelta(seconds=1)
    from_at = start_local.strftime("%Y-%m-%d %H:%M:%S")
    to_at = range_to.strftime("%Y-%m-%d %H:%M:%S")

    try:
        summary = await api.admin_get_games_sales_summary(from_at=from_at, to_at=to_at)
    except Exception:
        return

    games_count = _to_int(summary.get("games_count"), 0)
    purchases_count = _to_int(summary.get("purchases_count"), 0)
    cards_sold = _to_int(summary.get("cards_sold"), 0)
    sales_total = _to_int(summary.get("sales_total"), 0)
    commission_total = _to_int(summary.get("commission_total"), 0)
    prize_pool_total = _to_int(summary.get("prize_pool_total"), 0)
    row_users = _to_int(summary.get("row_winner_users_count"), 0)
    row_cards = _to_int(summary.get("row_winner_cards_count"), 0)
    col_users = _to_int(summary.get("col_winner_users_count"), 0)
    col_cards = _to_int(summary.get("col_winner_cards_count"), 0)
    crypto_count = _to_int(summary.get("crypto_deposits_count"), 0)
    crypto_total = _to_int(summary.get("crypto_deposits_total"), 0)
    crypto_tron_count = _to_int(summary.get("crypto_tron_deposits_count"), 0)
    crypto_tron_total = _to_int(summary.get("crypto_tron_deposits_total"), 0)
    crypto_ton_count = _to_int(summary.get("crypto_ton_deposits_count"), 0)
    crypto_ton_total = _to_int(summary.get("crypto_ton_deposits_total"), 0)

    text = panel(
        "گزارش درآمد روزانه",
        "#درآمد #گزارش_روزانه\n"
        f"🕒 زمان ارسال: <code>{format_jalali_datetime(now_local, seconds=True)}</code>\n"
        f"🗓 از: <code>{format_jalali_datetime(from_at, seconds=True)}</code>\n"
        f"🗓 تا: <code>{format_jalali_datetime(to_at, seconds=True)}</code>\n\n"
        f"🎮 تعداد بازی‌های بازه: <b>{_fmt_amount(games_count)}</b>\n"
        f"🧾 تعداد خرید کارت: <b>{_fmt_amount(purchases_count)}</b>\n"
        f"🎫 تعداد کارت فروخته‌شده: <b>{_fmt_amount(cards_sold)}</b>\n"
        f"💰 فروش کارت: <b>{_fmt_amount(sales_total)}</b>\n"
        f"🤖 کمیسیون ربات: <b>{_fmt_amount(commission_total)}</b>\n"
        f"🎁 مجموع جایزه (بعد از کمیسیون): <b>{_fmt_amount(prize_pool_total)}</b>\n\n"
        f"💎 واریزی موفق ارز دیجیتال: <b>{_fmt_amount(crypto_count)}</b> مورد | "
        f"<b>{_fmt_amount(crypto_total)}</b> تومان\n"
        f"🟢 TRON / USDT: <b>{_fmt_amount(crypto_tron_count)}</b> مورد | "
        f"<b>{_fmt_amount(crypto_tron_total)}</b> تومان\n"
        f"🔵 TON: <b>{_fmt_amount(crypto_ton_count)}</b> مورد | "
        f"<b>{_fmt_amount(crypto_ton_total)}</b> تومان\n\n"
        f"🏁 برد نهایی (تمام/خطی/پرکردنی): <b>{_fmt_amount(row_users)}</b> کاربر | <b>{_fmt_amount(row_cards)}</b> کارت\n"
        f"🏆 برد میانی (تورنا): <b>{_fmt_amount(col_users)}</b> کاربر | <b>{_fmt_amount(col_cards)}</b> کارت",
    )
    await send_to_topic(bot, name="income", text=text, parse_mode="HTML")


async def _process_crypto_health(bot: Bot, api: ApiClient) -> None:
    health = await api.admin_crypto_health()
    if not bool(health.get("configured")):
        return
    failed_rates = [
        f"{item.get('provider')}/{item.get('asset')}"
        for item in health.get("rate_checks") or []
        if not bool(item.get("ok"))
    ]
    failed_chains = [
        str(item.get("network") or "")
        for item in health.get("chain_checks") or []
        if not bool(item.get("ok"))
    ]
    fingerprint = json.dumps(
        {
            "ok": bool(health.get("ok")),
            "degraded": bool(health.get("degraded")),
            "rates": sorted(failed_rates),
            "chains": sorted(failed_chains),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    previous = get_meta_marker("crypto_health_fingerprint", "")
    if fingerprint == previous:
        return
    set_meta_marker("crypto_health_fingerprint", fingerprint)

    if bool(health.get("ok")) and not bool(health.get("degraded")):
        if previous:
            await send_to_topic(
                bot,
                name="alerts",
                text=panel(
                    "بازیابی سلامت سرویس‌های رمزارز",
                    "#سلامت #رمزارز #بازیابی\n"
                    "✅ سرویس‌های نرخ و شبکه دوباره در وضعیت سالم قرار گرفتند.",
                ),
                parse_mode="HTML",
            )
        return

    rate_lines = "\n".join(f"• نرخ: <code>{html_escape(item)}</code>" for item in failed_rates) or "• نرخ: سالم"
    chain_lines = "\n".join(f"• شبکه: <code>{html_escape(item)}</code>" for item in failed_chains) or "• شبکه: سالم"
    available_with_fallback = bool(health.get("ok"))
    await send_to_topic(
        bot,
        name="alerts",
        text=panel(
            "کاهش افزونگی سرویس‌های رمزارز" if available_with_fallback else "اختلال سرویس‌های رمزارز",
            "#هشدار #سلامت #رمزارز\n"
            f"{rate_lines}\n"
            f"{chain_lines}\n\n"
            + (
                "سرویس فعال است اما بخشی از providerها در دسترس نیستند."
                if available_with_fallback
                else "تا رفع اختلال، صدور یا تایید خودکار فاکتور ممکن است با تاخیر انجام شود."
            ),
        ),
        parse_mode="HTML",
    )


async def _send_crypto_reconciliation_summary(
    bot: Bot,
    api: ApiClient,
    *,
    now_local: datetime,
) -> None:
    start_local, end_local = _daily_revenue_window(now_local)
    range_to = end_local - timedelta(seconds=1)
    report = await api.admin_crypto_reconciliation(
        from_at=start_local.strftime("%Y-%m-%d %H:%M:%S"),
        to_at=range_to.strftime("%Y-%m-%d %H:%M:%S"),
    )
    unmatched = _to_int(report.get("unmatched_onchain_count"), 0)
    missing = _to_int(report.get("missing_onchain_count"), 0)
    ledger = _to_int(report.get("ledger_mismatch_count"), 0)
    credited_count = _to_int(report.get("credited_invoices_count"), 0)
    credited_total = _to_int(report.get("credited_toman_total"), 0)
    ok = bool(report.get("ok"))
    body = (
        "#رمزارز #تطبیق_روزانه\n"
        f"🗓 از: <code>{format_jalali_datetime(start_local, seconds=True)}</code>\n"
        f"🗓 تا: <code>{format_jalali_datetime(range_to, seconds=True)}</code>\n\n"
        f"✅ فاکتورهای شارژشده: <b>{_fmt_amount(credited_count)}</b> مورد | "
        f"<b>{_fmt_amount(credited_total)}</b> تومان\n"
        f"🔎 تراکنش زنجیره بدون فاکتور: <b>{_fmt_amount(unmatched)}</b>\n"
        f"⛓ فاکتور بدون مشاهده در اسکن زنجیره: <b>{_fmt_amount(missing)}</b>\n"
        f"📒 مغایرت دفتر کیف پول: <b>{_fmt_amount(ledger)}</b>\n\n"
        f"وضعیت نهایی: <b>{'سالم' if ok else 'نیازمند بررسی'}</b>"
    )
    await send_to_topic(
        bot,
        name="income",
        text=panel("گزارش تطبیق روزانه رمزارز", body),
        parse_mode="HTML",
    )
    if not ok:
        await send_to_topic(
            bot,
            name="alerts",
            text=panel("هشدار مغایرت رمزارز", body),
            parse_mode="HTML",
        )



_AUDIT_ACTION_LABELS = {
    "wallet.adjust": "اصلاح کیف پول",
    "deposit.approve": "تایید واریز",
    "deposit.reject": "رد واریز",
    "withdraw.approve": "تایید برداشت",
    "withdraw.reject": "رد برداشت",
    "withdraw.paid": "پرداخت برداشت",
    "crypto.deposit.approve": "تایید واریز رمزارز",
    "crypto.deposit.reject": "رد واریز رمزارز",
    "admin.grant": "اعطای نقش ادمین",
    "admin.revoke": "حذف نقش ادمین",
    "user.restrict": "محدودسازی کاربر",
    "user.unrestrict": "رفع محدودیت کاربر",
    "user.notify": "ارسال پیام به کاربر",
    "settings.update": "تغییر تنظیمات",
    "game.create": "ایجاد بازی",
    "game.start": "شروع بازی",
    "game.call": "اعلام عدد",
    "game.undo": "حذف آخرین عدد",
    "game.close_lobby": "بستن/لغو لابی",
}

_AUDIT_NOTIFY_ACTIONS = set(_AUDIT_ACTION_LABELS.keys())


def _audit_action_label(action: str) -> str:
    return _AUDIT_ACTION_LABELS.get(str(action or ""), str(action or "نامشخص"))


def _audit_amount_line(details: dict[str, Any]) -> str:
    amount = details.get("amount")
    before = details.get("before_balance")
    after = details.get("after_balance")
    parts = []
    if amount is not None:
        parts.append(f"مبلغ/تغییر: <b>{_fmt_toman(amount)}</b>")
    if before is not None or after is not None:
        parts.append(f"قبل/بعد: <code>{html_escape(str(before or '—'))}</code> → <code>{html_escape(str(after or '—'))}</code>")
    return "\n".join(parts)


async def _process_admin_audit_log_notifications(bot: Bot, api: ApiClient) -> None:
    if not forum_enabled():
        return

    payload = await api.admin_audit_logs(limit=80)
    if isinstance(payload, dict):
        logs = payload.get("items") or payload.get("logs") or payload.get("results") or []
    elif isinstance(payload, list):
        logs = payload
    else:
        logs = []
    logs = [item for item in logs if isinstance(item, dict)]
    if not logs:
        return

    logs = sorted(logs, key=lambda item: _to_int((item or {}).get("id"), 0))
    max_id = max(_to_int((item or {}).get("id"), 0) for item in logs)

    marker_key = "admin_audit_last_topic_log_id"
    raw_last = get_meta_marker(marker_key, "0")
    try:
        last_id = int(raw_last or "0")
    except Exception:
        last_id = 0

    # First run after deploy: align cursor only; do not flood old audit logs.
    if last_id <= 0:
        set_meta_marker(marker_key, str(max_id))
        return

    sent_any = False
    for item in logs:
        log_id = _to_int((item or {}).get("id"), 0)
        if log_id <= last_id:
            continue

        action = str((item or {}).get("action") or "")
        if action not in _AUDIT_NOTIFY_ACTIONS:
            continue

        details = (item or {}).get("details_json") or (item or {}).get("details")
        if not isinstance(details, dict):
            details = {}

        actor = (
            details.get("actor_tg_user_id")
            or details.get("actor_user_id")
            or (item or {}).get("actor_user_id")
            or "—"
        )
        target = (
            details.get("target_tg_user_id")
            or details.get("tg_user_id")
            or details.get("target_user_id")
            or details.get("user_id")
            or (item or {}).get("target_id")
            or "—"
        )
        reason = details.get("reason") or details.get("failure_reason") or details.get("status") or ""
        amount_line = _audit_amount_line(details)

        body = (
            "#لاگ_عملیات #ادمین\n"
            f"🧾 شناسه لاگ: <b>{log_id}</b>\n"
            f"🔧 عملیات: <b>{html_escape(_audit_action_label(action))}</b>\n"
            f"کد عملیات: <code>{html_escape(action)}</code>\n"
            f"👮 ادمین: <code>{html_escape(str(actor))}</code>\n"
            f"🎯 هدف: <code>{html_escape(str(target))}</code>\n"
            f"نوع هدف: <code>{html_escape(str((item or {}).get('target_type') or '—'))}</code>\n"
            f"شناسه هدف: <code>{html_escape(str((item or {}).get('target_id') or '—'))}</code>\n"
            f"🕒 زمان: <code>{html_escape(str((item or {}).get('created_at') or '—'))}</code>"
        )
        if amount_line:
            body += "\n" + amount_line
        if reason:
            body += f"\nعلت/وضعیت: <b>{html_escape(str(reason))}</b>"

        sent = await send_to_topic(
            bot,
            name="audit",
            text=panel("لاگ عملیات حساس", body),
            parse_mode="HTML",
            disable_notification=not action.startswith(("wallet.", "deposit.", "withdraw.", "crypto.", "admin.")),
        )
        if sent:
            sent_any = True

    set_meta_marker(marker_key, str(max_id))
    if sent_any:
        logger.info("admin audit topic logs delivered up to id=%s", max_id)



async def _admin_forum_audit(bot: Bot, api: ApiClient) -> None:
    if not forum_enabled():
        return

    try:
        dep = await api.admin_list_deposits(status="PENDING_REVIEW", limit=200, offset=0)
        pending_deposits = dep.get("items") or []
    except Exception:
        pending_deposits = []

    try:
        wdr = await api.admin_list_withdraws(status="PENDING", limit=200, offset=0)
        pending_withdraws = wdr.get("items") or []
    except Exception:
        pending_withdraws = []

    active_games_count = 0
    lobby_games_count = 0
    try:
        active = await api.admin_list_games(status="RUNNING", limit=200, offset=0)
        active_games_count = len(active.get("items") or active.get("games") or [])
    except Exception:
        active_games_count = 0
    try:
        lobby = await api.admin_list_games(status="LOBBY", limit=200, offset=0)
        lobby_games_count = len(lobby.get("items") or lobby.get("games") or [])
    except Exception:
        lobby_games_count = 0

    threshold_minutes = max(1, int(settings.ADMIN_TOPIC_SLA_MINUTES or 30))
    dep_old_id, dep_old_min = _oldest_pending_info(pending_deposits)
    wdr_old_id, wdr_old_min = _oldest_pending_info(pending_withdraws)

    if pending_deposits and dep_old_min >= threshold_minutes:
        marker = f"{dep_old_id}:{dep_old_min // threshold_minutes}"
        prev = get_meta_marker("admin_sla_deposit_marker", "")
        if marker != prev:
            await _send_admin_sla_alert(
                bot,
                kind="deposit",
                count=len(pending_deposits),
                oldest_id=dep_old_id,
                oldest_minutes=dep_old_min,
                threshold_minutes=threshold_minutes,
            )
            set_meta_marker("admin_sla_deposit_marker", marker)
    else:
        set_meta_marker("admin_sla_deposit_marker", "")

    if pending_withdraws and wdr_old_min >= threshold_minutes:
        marker = f"{wdr_old_id}:{wdr_old_min // threshold_minutes}"
        prev = get_meta_marker("admin_sla_withdraw_marker", "")
        if marker != prev:
            await _send_admin_sla_alert(
                bot,
                kind="withdraw",
                count=len(pending_withdraws),
                oldest_id=wdr_old_id,
                oldest_minutes=wdr_old_min,
                threshold_minutes=threshold_minutes,
            )
            set_meta_marker("admin_sla_withdraw_marker", marker)
    else:
        set_meta_marker("admin_sla_withdraw_marker", "")

    now_utc = datetime.now(timezone.utc)
    hour_key = now_utc.strftime("%Y%m%d%H")
    if get_meta_marker("admin_hourly_summary_key", "") != hour_key:
        await _send_admin_summary(
            bot,
            title="گزارش ساعتی مدیریت",
            tag="#گزارش_ساعتی",
            pending_deposits=pending_deposits,
            pending_withdraws=pending_withdraws,
            active_games_count=active_games_count,
            lobby_games_count=lobby_games_count,
        )
        set_meta_marker("admin_hourly_summary_key", hour_key)

    daily_hour = max(0, min(23, int(settings.ADMIN_TOPIC_DAILY_SUMMARY_HOUR_UTC or 18)))
    day_key = now_utc.strftime("%Y%m%d")
    if now_utc.hour >= daily_hour and get_meta_marker("admin_daily_summary_key", "") != day_key:
        await _send_admin_summary(
            bot,
            title="گزارش روزانه مدیریت",
            tag="#گزارش_روزانه",
            pending_deposits=pending_deposits,
            pending_withdraws=pending_withdraws,
            active_games_count=active_games_count,
            lobby_games_count=lobby_games_count,
        )
        set_meta_marker("admin_daily_summary_key", day_key)
    now_local = _admin_local_now()
    income_hour = max(0, min(23, int(settings.ADMIN_TOPIC_DAILY_REVENUE_HOUR_LOCAL or 15)))
    income_day_key = now_local.strftime("%Y%m%d")
    if now_local.hour >= income_hour and get_meta_marker("admin_income_daily_summary_key", "") != income_day_key:
        await _send_income_daily_summary(bot, api, now_local=now_local)
        set_meta_marker("admin_income_daily_summary_key", income_day_key)

    reconcile_hour = max(
        0,
        min(23, int(settings.ADMIN_CRYPTO_RECONCILIATION_HOUR_LOCAL or 16)),
    )
    if (
        now_local.hour >= reconcile_hour
        and get_meta_marker("admin_crypto_reconciliation_key", "") != income_day_key
    ):
        await _send_crypto_reconciliation_summary(bot, api, now_local=now_local)
        set_meta_marker("admin_crypto_reconciliation_key", income_day_key)


async def _send_public_prize_notice(bot: Bot, *, game_id: int, report: dict, kind: str, event: dict) -> bool:
    game = report.get("game") or {}
    payload = _event_payload(event)
    call_number = _to_int(payload.get("call_number"), 0)
    amount_total = _prize_amount(payload.get("amount_total"))
    game_topic_id = _to_int(game.get("tg_topic_id"), 0)
    rule = rule_kind(game)
    if rule == "UNKNOWN" or (kind == "PRIZE_COL" and rule == "FULL_CARD"):
        logger.warning("Inconsistent prize rule/layout: game=%s kind=%s", game_id, kind)
        return True
    bucket = {"PRIZE_COL": "col", "PRIZE_ROW": "row"}[kind]
    if bucket == "col" and (game.get("payout_state_json") or {}).get("col", {}).get("absorbed_into_row"):
        return True
    kind_title = "تورنا" if bucket == "col" else {"FULL_CARD": "پرکردنی", "LINE": "خطی", "LEGACY": "ردیفی"}[rule]
    grouped = _winner_shares(game, payload, bucket)
    labels = {row["card_id"]: row["display_serial"] for row in report.get("winner_cards", [])
              if row.get("card_id") and row.get("display_serial")}
    winner_card_ids = [cid for cards in grouped.values() for cid, _ in cards]
    if _is_user_forum_game(report):
        public_text = panel(
            "اعلان برنده",
            "#نتایج #برنده\n"
            f"🎮 بازی: <b>#{game.get('display_code') or game_id}</b>\n"
            f"🧵 دسته بازی: <b>{user_game_topic_title(game_topic_id if game_topic_id > 0 else None)}</b>\n"
            f"🏆 نوع برد: <b>{kind_title}</b>\n"
            f"👥 تعداد برنده‌ها: <b>{len(grouped)}</b>\n"
            f"🪪 کارت‌های برنده: <code>{', '.join(str(labels.get(x, x)) for x in winner_card_ids) if winner_card_ids else '—'}</code>\n"
            f"💰 مجموع جایزه ثبت‌شده: <b>{_amount_text(amount_total)}</b>\n"
            f"{f'🔢 عدد برنده: <b>{call_number}</b>' if call_number > 0 else ''}\n\n"
            "سهم هر برنده در ربات خصوصی نمایش داده می‌شود.",
        )
        return await send_to_user_topic(
            bot,
            name="results",
            text=public_text,
            parse_mode="HTML",
            reply_markup=navigation_keyboard(game_topic_id=game_topic_id or None, game_id=game_id),
            disable_notification=False, delivery_key=f"prize:{game_id}:{kind}:{event['id']}",
        )

    return True


async def _process_public_prize_reports(bot: Bot, *, game_id: int, report: dict, is_first_seen: bool) -> None:
    for kind in ("PRIZE_COL", "PRIZE_ROW"):
        event = _latest_event(report.get("events") or [], kind)
        if not event:
            continue
        await deliver_lifecycle_event(
            game_id=game_id, event_key=kind + "_NOTICE_RESULTS", event=event,
            is_first_seen=is_first_seen,
            legacy_event_key=kind if is_first_seen else None,
            send=lambda kind=kind, event=event: _send_public_prize_notice(
                bot, game_id=game_id, report=report, kind=kind, event=event),
        )


async def _queue_prize_notifications(
    queue: asyncio.Queue[_SendJob],
    bot: Bot,
    *,
    game_id: int,
    report: dict,
    kind: str,
    event: dict,
) -> None:
    game = report.get("game") or {}
    payload = _event_payload(event)
    call_number = _to_int(payload.get("call_number"), 0)
    amount_total = _prize_amount(payload.get("amount_total"))
    admin_tg_user_id = _to_int(game.get("admin_tg_user_id"), 0)
    game_topic_id = _to_int(game.get("tg_topic_id"), 0)
    rule = rule_kind(game)
    if rule == "UNKNOWN" or (kind == "PRIZE_COL" and rule == "FULL_CARD"):
        logger.warning("Inconsistent prize rule/layout: game=%s kind=%s", game_id, kind)
        return
    bucket = {"PRIZE_COL": "col", "PRIZE_ROW": "row"}[kind]
    if bucket == "col" and (game.get("payout_state_json") or {}).get("col", {}).get("absorbed_into_row"):
        return
    kind_title = "تورنا" if bucket == "col" else {"FULL_CARD": "پرکردنی", "LINE": "خطی", "LEGACY": "ردیفی"}[rule]
    grouped = _winner_shares(game, payload, bucket)
    labels = {row["card_id"]: row["display_serial"] for row in report.get("winner_cards", [])
              if row.get("card_id") and row.get("display_serial")}
    winner_card_ids = [cid for cards in grouped.values() for cid, _ in cards]

    for tg_uid, cards in grouped.items():
        text = (
            f"🏆 <b>تبریک!</b>\n"
            f"تو در بازی <b>#{game.get('display_code') or game_id}</b> برنده {kind_title} شدی.\n"
            f"🪪 کارت(ها): <code>{_fmt_cards([(labels.get(cid, cid), share) for cid, share in cards])}</code>\n"
            f"💰 مبلغ: <b>{_personal_amount(cards)}</b>\n"
            f"{f'🔢 عدد برنده: <b>{call_number}</b>' if call_number > 0 else ''}"
        ).strip()
        await queue.put(_SendJob(game_id=game_id, user_id=int(tg_uid), text=text))

    admin_receivers: set[int] = set()
    if admin_tg_user_id > 0:
        admin_receivers.add(int(admin_tg_user_id))
    elif settings.admin_ids:
        admin_receivers.update(int(uid) for uid in settings.admin_ids if int(uid) > 0)

    if admin_receivers:
        winners_rows = await _fmt_winner_rows(bot, grouped)
        cards_txt = ", ".join(str(x) for x in winner_card_ids) if winner_card_ids else "—"
        winners_count = len(grouped)
        admin_text = panel(
            "گزارش برنده حین بازی",
            "#برنده #حین_بازی\n"
            f"🕒 زمان: <code>{now_stamp()}</code>\n"
            f"🎮 بازی: <b>#{game_id}</b>\n"
            f"نوع برد: <b>{kind_title}</b>\n"
            f"👥 تعداد برنده‌ها: <b>{winners_count}</b>\n"
            f"🪪 کارت(های) برنده: <code>{cards_txt}</code>\n"
            f"💰 مجموع پرداخت: <b>{_amount_text(amount_total)}</b>\n"
            f"{f'🔢 عدد برنده: <b>{call_number}</b>' if call_number > 0 else ''}\n\n"
            f"جزئیات برنده‌ها:\n{winners_rows}",
        )

        sent_to_topic = await send_to_topic(
            bot,
            name="winners",
            text=admin_text,
            reply_markup=_winners_topic_kb(game_id),
            parse_mode="HTML",
        )
        if sent_to_topic:
            return

        if not bool(settings.ADMIN_TOPIC_ENABLE_DM_FALLBACK):
            return

        for admin_uid in sorted(admin_receivers):
            await queue.put(_SendJob(game_id=game_id, user_id=int(admin_uid), text=admin_text))


async def _process_public_cancellation(bot: Bot, *, game_id: int, report: dict, event: dict, activation_ts: float) -> None:
    game = report.get("game") or {}
    if not _is_user_forum_game(report) or str(game.get("status") or "").upper() != "ENDED":
        return
    created_ts = _event_created_ts(event)
    # Never publish historical free-text reasons written before this feature.
    if created_ts is None or created_ts < activation_ts:
        return
    payload = _event_payload(event)
    if payload.get("status_before") != "LOBBY" or payload.get("status_after") != "ENDED":
        return
    topic = _to_int(game.get("tg_topic_id"), 0)
    if topic <= 0 or game_topic_name_for_id(topic) is None:
        logger.warning("cancel notice: unconfigured game topic game=%s", game_id)
        return
    text = cancellation_notice_text(game.get("display_code") or game_id, user_game_topic_title(topic), payload)
    markup = navigation_keyboard(game_topic_id=topic, game_id=game_id, show_rules=True)
    await deliver_lifecycle_event(
        game_id=game_id, event_key="GAME_CANCEL_NOTICE_LANE", legacy_event_key=None,
        event=event, is_first_seen=False,
        send=lambda: send_to_game_topic(bot, game_topic_id=topic, text=text,
                                      parse_mode="HTML", reply_markup=markup, disable_notification=False,
                                      delivery_key=f"cancel-lane:{game_id}:{event['id']}"),
    )
    results_topic = user_topic_id("results")
    if results_topic and results_topic != topic:
        await deliver_lifecycle_event(
            game_id=game_id, event_key="GAME_CANCEL_NOTICE_RESULTS", legacy_event_key=None,
            event=event, is_first_seen=False,
            send=lambda: send_to_user_topic(bot, name="results", text=text,
                                           parse_mode="HTML", reply_markup=markup, disable_notification=True,
                                           delivery_key=f"cancel-results:{game_id}:{event['id']}"),
        )


def _forum_payload(text, markup=None, *, quiet=True):
    payload = {"text":text,"parse_mode":"HTML","disable_notification":quiet}
    if markup is not None:
        payload["reply_markup"] = markup.model_dump(mode="json",exclude_none=True)
    return payload


def _sync_editable_announcement(game_id: int, report: dict, activation: float):
    game = report.get("game") or {}
    events = report.get("events") or []
    created = _latest_event(events,"GAME_CREATED")
    topic = _to_int(game.get("tg_topic_id"),0)
    if topic <= 0 or game_topic_name_for_id(topic) is None:
        logger.warning("forum announcement missing configured lane game=%s", game_id)
        return
    chat = int(settings.USER_FORUM_CHAT_ID or 0)
    thread = user_topic_id("announce") or topic
    if chat >= 0 or not thread:
        return
    known = forum_outbox.has_announcement(game_id)
    created_ts = _event_created_ts(created)
    allow_create = bool(created_ts is not None and created_ts >= activation
        and not _event_payload(created).get("mini_created_notice_sent")
        and not get_event_marker(game_id,"GAME_CREATED_NOTICE_USER")
        and not get_event_marker(game_id,"GAME_CREATED_NOTICE"))
    if not known and not allow_create:
        return
    status = str(game.get("status") or "").upper()
    label = {"LOBBY":"خرید کارت باز است","RUNNING":"بازی شروع شد؛ خرید بسته است","ENDED":"بازی پایان یافت؛ خرید بسته است"}.get(status)
    if not label:
        return
    cancelled = _latest_event(events,"GAME_LOBBY_CLOSED")
    ended = _latest_event(events,"GAME_ENDED")
    if status == "ENDED" and cancelled:
        label = "لغو شد؛ خرید بسته است"
    # If terminal event is absent from the bounded report, do not overwrite
    # a previously reconciled cancellation/result with a generic state.
    if status == "ENDED" and known and not cancelled and not ended:
        return
    code = html_escape(str(game.get("display_code") or game_id))
    text = (f"🎮 <b>بازی #{code} | {label}</b>\n"
            f"🎯 {html_escape(user_game_topic_title(topic))}\n"
            f"💳 قیمت هر کارت: <b>{_fmt_amount(_to_int(game.get('card_price'),0))} تومان</b>\n"
            f"{_game_rule_notice_line(game)}")
    if status == "LOBBY":
        text += "⏳ شروع پس از احراز شرایط همان بازی تأیید می‌شود."
    elif status == "ENDED" and cancelled:
        # Same sanitized, committed refund payload as the cancellation notice.
        text += cancellation_notice_text(game.get("display_code") or game_id,user_game_topic_title(topic),_event_payload(cancelled))
    elif status == "ENDED" and ended:
        text += "🏁 نتیجه: " + html_escape(_end_reason_fa(str(_event_payload(ended).get("end_reason") or "")))
    markup = navigation_keyboard(game_topic_id=topic,game_id=game_id,show_rules=True,show_results=status=="ENDED",show_live=status=="RUNNING")
    return forum_outbox.sync_announcement(game_id,chat,int(thread),_forum_payload(text,markup,quiet=False),allow_create=allow_create,terminal=status=="ENDED")


def _sync_forum_live(game_id: int, report: dict, activation: float):
    game = report.get("game") or {}
    thread = user_topic_id("live")
    chat = int(settings.USER_FORUM_CHAT_ID or 0)
    if chat >= 0 or not thread:
        return
    code = html_escape(str(game.get("display_code") or game_id))
    numbers = _called_numbers_from_report(report)
    events = report.get("events") or []
    correction_jobs = []
    for event in sorted(events,key=lambda e:_to_int(e.get("id"),0)):
        stamp = _event_created_ts(event)
        if str(event.get("kind") or "").upper() != "NUMBER_UNDONE" or stamp is None or stamp < activation:
            continue
        event_id = _to_int(event.get("id"),0)
        n = _to_int(_event_payload(event).get("number"),0)
        if event_id <= 0 or not 1 <= n <= 90:
            continue
        text = (f"⚠️ <b>اصلاح اعداد بازی #{code}</b>\n"
                f"عدد {n} در یک رویداد حذف شد.\n"
                f"تعداد اعداد معتبر هنگام همگام‌سازی: {len(numbers)}\n"
                f"۱۰ عدد اخیر معتبر: {_fmt_last(numbers,10) or '—'}\n"
                "فهرست زنده مینی‌اپ ملاک است.")
        correction_jobs.append((event_id,_forum_payload(text,navigation_keyboard(game_topic_id=game.get("tg_topic_id"),game_id=game_id))))
    def payload(number, current):
        if number is None:
            text = (f"⚠️ <b>اصلاح فهرست اعداد بازی #{code}</b>\n"
                    f"تعداد اعداد معتبر: {len(current)}\n۱۰ عدد اخیر: {_fmt_last(current,10) or '—'}")
        else:
            text = f"🔢 <b>بازی #{code} | عدد {number}</b>\n۱۰ عدد آخر: {_fmt_last(current,10)}"
        return _forum_payload(text)
    created_ts = _event_created_ts(_latest_event(events,"GAME_CREATED"))
    replay = bool(created_ts is not None and created_ts >= activation)
    forum_outbox.sync_live(game_id,chat,int(thread),numbers,correction_jobs,payload,replay_initial=replay)


async def _drain_public_outbox(bot, ready_announcements):
    threads = {int(t) for name in ("announce","game_start","game_low","game_medium","game_high","live","results","rules","chat")
               if (t := user_topic_id(name)) is not None and int(t)>0}
    chat = int(settings.USER_FORUM_CHAT_ID or 0)
    # A bounded burst, so queued live messages can catch up faster than draw speed.
    for _ in range(8):
        if not await forum_outbox.drain(bot,allowed_chat=chat,allowed_threads=threads,ready_announcements=ready_announcements,limit=30):
            break
    stats = forum_outbox.stats()
    if stats["failed"] or (stats["pending"] and time.time()-stats["oldest"]>120):
        await _send_operational_alert(bot,title="صف اعلان‌های گروه",
            detail=f"pending={stats['pending']} failed={stats['failed']}; بررسی مجوزها و تاپیک‌ها",
            throttle_key="alerts:forum_outbox",)


async def _process_game_lifecycle_reports(
    bot: Bot, *, game_id: int, report: dict,
    runtime_started_ts: float, is_first_seen: bool,
) -> None:
    """Reconcile each event against independently acknowledged destinations.

    Deliveries are retried when Telegram says False, and a pending anchor
    survives restart. The persisted legacy marker avoids historical replay
    during migration from the previous all-or-nothing notifier.
    """
    events = report.get("events") or []
    cancelled = _latest_event(events, "GAME_LOBBY_CLOSED")
    if cancelled:
        activation_key = "public_cancel_notice_activation_ts_v1"
        stored = get_meta_marker(activation_key, "")
        if not stored:
            stored = str(runtime_started_ts)
            set_meta_marker(activation_key, stored)
        await _process_public_cancellation(
            bot, game_id=game_id, report=report, event=cancelled,
            activation_ts=float(stored),
        )
        return  # A closed lobby is not a normal game completion.

    # Creation is reconciled by the editable durable announcement owner.

    started = _latest_event(events, "GAME_STARTED")
    if started:
        await deliver_lifecycle_event(
            game_id=game_id, event_key="GAME_STARTED_NOTICE_ADMIN",
            legacy_event_key="GAME_STARTED_NOTICE",
            event=started, is_first_seen=is_first_seen,
            send=lambda: _send_game_started_report(
                bot, game_id=game_id, report=report, event=started,
            ),
        )
        await deliver_lifecycle_event(
            game_id=game_id, event_key="GAME_STARTED_NOTICE_USER",
            legacy_event_key="GAME_STARTED_NOTICE",
            event=started, is_first_seen=is_first_seen,
            send=lambda: _send_user_game_started_notice(
                bot, game_id=game_id, report=report, event=started,
            ),
        )
        await deliver_lifecycle_event(
            game_id=game_id, event_key="GAME_STARTED_NOTICE_LANE",
            legacy_event_key=None,
            event=started, is_first_seen=is_first_seen,
            send=lambda: _send_game_started_to_lane(
                bot, game_id=game_id, report=report, event=started,
            ),
        )

    ended = _latest_event(events, "GAME_ENDED")
    if ended:
        await deliver_lifecycle_event(
            game_id=game_id, event_key="GAME_ENDED_NOTICE_ADMIN",
            legacy_event_key="GAME_ENDED_NOTICE",
            event=ended, is_first_seen=is_first_seen,
            send=lambda: _send_game_ended_report(
                bot, game_id=game_id, report=report, event=ended,
            ),
        )
        await deliver_lifecycle_event(
            game_id=game_id, event_key="GAME_ENDED_NOTICE_USER",
            legacy_event_key="GAME_ENDED_NOTICE",
            event=ended, is_first_seen=is_first_seen,
            send=lambda: _send_user_game_ended_notice(
                bot, game_id=game_id, report=report,
                end_reason=str(_event_payload(ended).get("end_reason") or ""), event_id=int(ended["id"]),
            ),
        )


async def _send_with_retry(bot: Bot, user_id: int, text: str) -> tuple[bool, bool, int]:
    """
    Returns:
      - success
      - dead_subscriber (should be removed)
      - retry_after_hits (429/RetryAfter count in this send attempt)
    """
    retry_after_hits = 0
    try:
        await bot.send_message(user_id, text, parse_mode="HTML")
        return True, False, retry_after_hits
    except TelegramRetryAfter as e:
        retry_after_hits += 1
        retry_after = float(getattr(e, "retry_after", 1.0) or 1.0)
        if retry_after >= 2.0:
            with suppress(Exception):
                await _send_operational_alert(
                    bot,
                    title="RetryAfter بالا",
                    detail=f"retry_after={retry_after:.2f}s در ارسال پیام",
                    throttle_key="alerts:retry_after_high",
                )
        await asyncio.sleep(float(getattr(e, "retry_after", 1.0)) + 0.1)
        try:
            await bot.send_message(user_id, text, parse_mode="HTML")
            return True, False, retry_after_hits
        except TelegramRetryAfter:
            retry_after_hits += 1
            return False, False, retry_after_hits
        except (TelegramForbiddenError, TelegramBadRequest):
            return False, True, retry_after_hits
        except TelegramNetworkError:
            with suppress(Exception):
                await _send_operational_alert(
                    bot,
                    title="اختلال شبکه تلگرام",
                    detail="ارسال پیام پس از RetryAfter نیز با خطای شبکه مواجه شد.",
                    throttle_key="alerts:telegram_network_after_retry",
                )
            return False, False, retry_after_hits
        except Exception:
            return False, False, retry_after_hits
    except (TelegramForbiddenError, TelegramBadRequest):
        return False, True, retry_after_hits
    except TelegramNetworkError:
        with suppress(Exception):
            await _send_operational_alert(
                bot,
                title="اختلال شبکه تلگرام",
                detail="ارسال پیام نوتیفایر با خطای شبکه مواجه شد.",
                throttle_key="alerts:telegram_network_send",
            )
        return False, False, retry_after_hits
    except Exception:
        return False, False, retry_after_hits


async def _sender_worker(
    bot: Bot,
    queue: asyncio.Queue[_SendJob],
    fail_counts: dict[tuple[int, int], int],
    stats_window: _SendStats,
    stats_total: _SendStats,
    stats_lock: asyncio.Lock,
    *,
    dead_fail_threshold: int,
    send_delay_sec: float,
) -> None:
    while True:
        job = await queue.get()
        try:
            success, dead, retry_after_hits = await _send_with_retry(bot, job.user_id, job.text)
            key = (job.game_id, job.user_id)

            async with stats_lock:
                stats_window.processed += 1
                stats_window.retry_after_hits += int(retry_after_hits)
                stats_total.processed += 1
                stats_total.retry_after_hits += int(retry_after_hits)
                if success:
                    stats_window.ok += 1
                    stats_total.ok += 1
                elif dead:
                    stats_window.dead_fail += 1
                    stats_total.dead_fail += 1
                else:
                    stats_window.transient_fail += 1
                    stats_total.transient_fail += 1

            if success:
                fail_counts.pop(key, None)
            else:
                if dead:
                    cnt = fail_counts.get(key, 0) + 1
                    if cnt >= dead_fail_threshold:
                        unsubscribe(job.user_id, job.game_id)
                        fail_counts.pop(key, None)
                    else:
                        fail_counts[key] = cnt
                else:
                    # transient failure
                    cnt = fail_counts.get(key, 0) + 1
                    fail_counts[key] = cnt
        finally:
            queue.task_done()
            if send_delay_sec > 0:
                await asyncio.sleep(send_delay_sec)


async def notifier_loop(
    bot: Bot,
    api: ApiClient,
    *,
    interval_sec: float = 2.0,
    last_n: int = 200,
    send_workers: int = 2,
    adaptive_max_workers: int = 3,
    send_delay_sec: float = 0.025,
    queue_maxsize: int = 5000,
    dead_fail_threshold: int = 3,
    fast_events_limit: int = 100,
    fast_games_limit: int = 120,
    slow_interval_sec: float = 30.0,
    slow_events_limit: int = 150,
    slow_games_limit: int = 80,
    hot_game_ttl_sec: float = 120.0,
    adaptive_check_sec: float = 180.0,
    adaptive_min_jobs: int = 120,
    metrics_report_sec: float = 60.0,
    mini_deposit_alert_interval_sec: float = 4.0,
):
    interval_sec = max(0.5, float(interval_sec))
    last_n = max(20, int(last_n))
    send_workers = max(1, int(send_workers))
    adaptive_max_workers = max(send_workers, int(adaptive_max_workers))
    send_delay_sec = max(0.0, float(send_delay_sec))
    queue_maxsize = max(500, int(queue_maxsize))
    dead_fail_threshold = max(1, int(dead_fail_threshold))
    fast_events_limit = max(20, int(fast_events_limit))
    fast_games_limit = max(20, int(fast_games_limit))
    slow_interval_sec = max(5.0, float(slow_interval_sec))
    slow_events_limit = max(20, int(slow_events_limit))
    slow_games_limit = max(10, int(slow_games_limit))
    hot_game_ttl_sec = max(15.0, float(hot_game_ttl_sec))
    adaptive_check_sec = max(30.0, float(adaptive_check_sec))
    adaptive_min_jobs = max(20, int(adaptive_min_jobs))
    metrics_report_sec = max(15.0, float(metrics_report_sec))
    mini_deposit_alert_interval_sec = max(2.0, float(mini_deposit_alert_interval_sec))

    def _ids_from_admin_games_payload(payload: dict | None) -> set[int]:
        out: set[int] = set()
        if not isinstance(payload, dict):
            return out
        items = payload.get("items") or payload.get("games") or []
        for item in items:
            gid = _to_int((item or {}).get("id"), 0)
            if gid > 0:
                out.add(int(gid))
        return out

    async def _fetch_game_ids_by_status(status: str, limit: int) -> set[int]:
        try:
            data = await api.admin_list_games(status=status, limit=int(limit), offset=0)
            return _ids_from_admin_games_payload(data if isinstance(data, dict) else {})
        except Exception:
            return set()

    async def _process_game_report_candidate(gid: int, *, events_limit: int) -> None:
        try:
            rep = await api.admin_get_game_report(gid, events_limit=events_limit)
        except Exception:
            return

        game = rep.get("game") or {}
        # At most one countdown notice per game/deadline. Retry on failed
        # Telegram delivery; never send after the scheduled start instant.
        try:
            await _notify_autopilot_start_countdown(bot, game_id=gid, report=rep)
        except Exception:
            logger.exception("Autopilot countdown forum notice failed: game_id=%s", gid)
        if _is_user_forum_game(rep):
            activation = float(get_meta_marker("public_cancel_notice_activation_ts_v1", str(runtime_started_ts)))
            if _sync_editable_announcement(gid, rep, activation):
                fresh_announcements.add(gid)
            _sync_forum_live(gid, rep, activation)

        events = rep.get("events") or []
        col_event = _latest_event(events, "PRIZE_COL")
        row_event = _latest_event(events, "PRIZE_ROW")
        col_event_id = _to_int((col_event or {}).get("id"), 0)
        row_event_id = _to_int((row_event or {}).get("id"), 0)
        is_first_lifecycle_seen = gid not in warmed_lifecycle_games

        await _process_public_prize_reports(bot, game_id=gid, report=rep, is_first_seen=gid not in warmed_prize_games)

        if gid not in warmed_prize_games:
            prev_col = get_event_marker(gid, "PRIZE_COL")
            if col_event and col_event_id > prev_col:
                if prev_col > 0 or _is_recent_event_for_runtime(col_event, runtime_started_ts):
                    await _queue_prize_notifications(
                        queue,
                        bot,
                        game_id=gid,
                        report=rep,
                        kind="PRIZE_COL",
                        event=col_event,
                    )
                set_event_marker(gid, "PRIZE_COL", col_event_id)

            prev_row = get_event_marker(gid, "PRIZE_ROW")
            if row_event and row_event_id > prev_row:
                if prev_row > 0 or _is_recent_event_for_runtime(row_event, runtime_started_ts):
                    await _queue_prize_notifications(
                        queue,
                        bot,
                        game_id=gid,
                        report=rep,
                        kind="PRIZE_ROW",
                        event=row_event,
                    )
                set_event_marker(gid, "PRIZE_ROW", row_event_id)

            warmed_prize_games.add(gid)
        else:
            prev_col = get_event_marker(gid, "PRIZE_COL")
            if col_event and col_event_id > prev_col:
                await _queue_prize_notifications(
                    queue,
                    bot,
                    game_id=gid,
                    report=rep,
                    kind="PRIZE_COL",
                    event=col_event,
                )
                set_event_marker(gid, "PRIZE_COL", col_event_id)

            prev_row = get_event_marker(gid, "PRIZE_ROW")
            if row_event and row_event_id > prev_row:
                await _queue_prize_notifications(
                    queue,
                    bot,
                    game_id=gid,
                    report=rep,
                    kind="PRIZE_ROW",
                    event=row_event,
                )
                set_event_marker(gid, "PRIZE_ROW", row_event_id)

        await _process_game_lifecycle_reports(
            bot,
            game_id=gid,
            report=rep,
            runtime_started_ts=runtime_started_ts,
            is_first_seen=is_first_lifecycle_seen,
        )
        warmed_lifecycle_games.add(gid)

    # Warm-up per process start: first time we see a game with last_seen_count<=0,
    # only align cursor and do not send historical numbers.
    fresh_announcements: set[int] = set()
    warmed_games: set[int] = set()
    warmed_prize_games: set[int] = set()
    warmed_lifecycle_games: set[int] = set()
    hot_games_until_ts: dict[int, float] = {}
    runtime_started_ts = float(time.time())
    # Persist the first activation before scanning; subsequent restarts keep it.
    activation_key = "public_cancel_notice_activation_ts_v1"
    if not get_meta_marker(activation_key, ""):
        set_meta_marker(activation_key, str(runtime_started_ts))
    fail_counts: dict[tuple[int, int], int] = {}
    queue: asyncio.Queue[_SendJob] = asyncio.Queue(maxsize=queue_maxsize)
    stats_window = _SendStats()
    stats_total = _SendStats()
    stats_lock = asyncio.Lock()

    workers: list[asyncio.Task[Any]] = []

    def _spawn_worker() -> None:
        workers.append(
            asyncio.create_task(
                _sender_worker(
                    bot,
                    queue,
                    fail_counts,
                    stats_window,
                    stats_total,
                    stats_lock,
                    dead_fail_threshold=dead_fail_threshold,
                    send_delay_sec=send_delay_sec,
                )
            )
        )

    for _ in range(int(send_workers)):
        _spawn_worker()
    next_admin_audit_ts = 0.0
    next_crypto_alert_ts = 0.0
    next_crypto_health_ts = 0.0
    next_slow_scan_ts = 0.0
    next_adaptive_check_ts = float(time.time()) + adaptive_check_sec
    next_metrics_report_ts = float(time.time()) + metrics_report_sec

    with suppress(Exception):
        await ensure_topic_rules(bot)

    logger.info(
        (
            "notifier: started interval=%.2fs workers=%d..%d send_delay=%.3fs "
            "fast_events=%d slow_events=%d adaptive_check=%.0fs metrics=%.0fs"
        ),
        interval_sec,
        send_workers,
        adaptive_max_workers,
        send_delay_sec,
        fast_events_limit,
        slow_events_limit,
        adaptive_check_sec,
        metrics_report_sec,
    )

    try:
        while True:
            try:
                now_ts = float(time.time())
                fresh_announcements.clear()

                if now_ts >= next_metrics_report_ts:
                    next_metrics_report_ts = now_ts + metrics_report_sec
                    async with stats_lock:
                        window_processed = stats_window.processed
                        window_ok = stats_window.ok
                        window_dead = stats_window.dead_fail
                        window_transient = stats_window.transient_fail
                        window_retry_after = stats_window.retry_after_hits
                        total_processed = stats_total.processed
                        total_ok = stats_total.ok
                        total_dead = stats_total.dead_fail
                        total_transient = stats_total.transient_fail
                        total_retry_after = stats_total.retry_after_hits
                    logger.info(
                        (
                            "notifier: metrics workers=%d queue=%d "
                            "window[p=%d ok=%d dead=%d transient=%d retry_after=%d] "
                            "total[p=%d ok=%d dead=%d transient=%d retry_after=%d]"
                        ),
                        len(workers),
                        queue.qsize(),
                        window_processed,
                        window_ok,
                        window_dead,
                        window_transient,
                        window_retry_after,
                        total_processed,
                        total_ok,
                        total_dead,
                        total_transient,
                        total_retry_after,
                    )

                if now_ts >= next_adaptive_check_ts:
                    next_adaptive_check_ts = now_ts + adaptive_check_sec
                    async with stats_lock:
                        window_processed = stats_window.processed
                        window_retry_after = stats_window.retry_after_hits
                        stats_window.processed = 0
                        stats_window.ok = 0
                        stats_window.dead_fail = 0
                        stats_window.transient_fail = 0
                        stats_window.retry_after_hits = 0

                    if (
                        window_retry_after <= 0
                        and window_processed >= adaptive_min_jobs
                        and len(workers) < adaptive_max_workers
                    ):
                        _spawn_worker()
                        logger.info(
                            (
                                "notifier: adaptive scale up workers=%d "
                                "(processed=%d retry_after=%d threshold=%d)"
                            ),
                            len(workers),
                            window_processed,
                            window_retry_after,
                            adaptive_min_jobs,
                        )
                    elif window_retry_after > 0 and len(workers) > send_workers:
                        w = workers.pop()
                        w.cancel()
                        with suppress(asyncio.CancelledError):
                            await w
                        logger.warning(
                            (
                                "notifier: adaptive scale down workers=%d "
                                "(processed=%d retry_after=%d)"
                            ),
                            len(workers),
                            window_processed,
                            window_retry_after,
                        )

                game_ids = list_tracked_game_ids()
                for gid in game_ids:
                    subs = get_subscribers(gid)
                    if not subs:
                        continue

                    try:
                        st = await api.get_game_state(gid, last_n=last_n)
                    except Exception as exc:
                        status = getattr(exc, "status", None)
                        if status == 404:
                            # The tracked game no longer exists; prune stale subscriptions.
                            for uid in list(subs):
                                with suppress(Exception):
                                    unsubscribe(int(uid), int(gid))
                            with suppress(Exception):
                                set_last_seen_count(gid, 0)
                            logger.info("notifier: pruned stale game tracking for game_id=%s", gid)
                        else:
                            logger.warning("notifier: get_game_state failed for game_id=%s: %s", gid, exc)
                        continue

                    called = st.get("called_numbers") or []
                    called = [int(x) for x in called]
                    if not called:
                        continue

                    prev_count = get_last_seen_count(gid)
                    cur_count = len(called)

                    # Handle resets (e.g., game state reset): realign cursor.
                    if cur_count < prev_count:
                        set_last_seen_count(gid, cur_count)
                        prev_count = cur_count

                    # Warm-up on first poll of this process for games with empty cursor.
                    if gid not in warmed_games:
                        warmed_games.add(gid)
                        if prev_count <= 0:
                            set_last_seen_count(gid, cur_count)
                            continue

                    if cur_count <= prev_count:
                        continue

                    new_numbers = called[prev_count:cur_count]
                    set_last_seen_count(gid, cur_count)
                    hot_games_until_ts[int(gid)] = now_ts + hot_game_ttl_sec

                    for n in new_numbers:
                        text = (
                            f"📣 <b>عدد جدید</b>: <b>{n}</b>\n"
                            f"🎮 بازی: <b>{gid}</b>\n"
                            f"آخرین اعداد: {_fmt_last(called, 12)}"
                        )
                        for uid in subs:
                            await queue.put(_SendJob(game_id=gid, user_id=int(uid), text=text))

                # Fast path: only LOBBY/RUNNING + hot games.
                active_game_ids = await _fetch_game_ids_by_status("LOBBY|RUNNING", fast_games_limit)
                for gid in active_game_ids:
                    hot_games_until_ts[int(gid)] = now_ts + hot_game_ttl_sec
                for gid in game_ids:
                    hot_games_until_ts[int(gid)] = now_ts + hot_game_ttl_sec

                for gid, expire_ts in list(hot_games_until_ts.items()):
                    if expire_ts < now_ts:
                        hot_games_until_ts.pop(gid, None)

                hot_ids = {int(gid) for gid, expire_ts in hot_games_until_ts.items() if expire_ts >= now_ts}
                candidate_fast_ids = set(int(x) for x in game_ids) | set(active_game_ids) | hot_ids
                for gid in sorted(candidate_fast_ids):
                    await _process_game_report_candidate(gid, events_limit=fast_events_limit)

                # Slow path: scan ENDED separately with lower cadence.
                if now_ts >= next_slow_scan_ts:
                    next_slow_scan_ts = now_ts + max(slow_interval_sec, interval_sec)
                    ended_game_ids = await _fetch_game_ids_by_status("ENDED", slow_games_limit)
                    for gid in sorted(int(x) for x in ended_game_ids if int(x) not in candidate_fast_ids):
                        await _process_game_report_candidate(gid, events_limit=slow_events_limit)

                # Recover pending announcements even if their game has aged out
                # of the ordinary active/ended report scans. Do not send if the
                # authoritative game status cannot be fetched on this pass.
                for gid in sorted(forum_outbox.pending_announcement_games() - fresh_announcements)[:30]:
                    await _process_game_report_candidate(gid, events_limit=500)
                await _drain_public_outbox(bot, fresh_announcements)

                if now_ts >= next_admin_audit_ts:
                    next_admin_audit_ts = now_ts + max(30, int(settings.ADMIN_TOPIC_AUDIT_INTERVAL_SEC or 120))
                    with suppress(Exception):
                        await _process_admin_audit_log_notifications(bot, api)
                    with suppress(Exception):
                        await _admin_forum_audit(bot, api)

                if now_ts >= next_crypto_alert_ts:
                    next_crypto_alert_ts = now_ts + mini_deposit_alert_interval_sec
                    with suppress(Exception):
                        await _process_crypto_notifications(bot, api)

                if now_ts >= next_crypto_health_ts:
                    next_crypto_health_ts = now_ts + max(
                        60,
                        int(settings.ADMIN_CRYPTO_HEALTH_INTERVAL_SEC or 300),
                    )
                    try:
                        await _process_crypto_health(bot, api)
                    except Exception:
                        logger.exception("notifier: crypto health check failed")

            except Exception:
                # Keep loop alive but do not swallow diagnostics.
                logger.exception("notifier: loop iteration failed")

            await asyncio.sleep(interval_sec)
    finally:
        for w in workers:
            w.cancel()
        for w in workers:
            with suppress(asyncio.CancelledError):
                await w
