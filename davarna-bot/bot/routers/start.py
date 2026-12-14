from aiogram import F, Router
from aiogram.filters import CommandStart, CommandObject
from aiogram.types import WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder
import re
from aiogram.types import Message

from bot.keyboards.join_gate import join_gate_action_kb
from bot.keyboards.main_menu import main_menu_kb
from bot.services.html import h
from bot.services.join_gate import configured_join_group_id, join_gate_body, resolve_join_gate_target
from bot.services.tg_membership import is_member
from bot.services.ui import panel

router = Router()


@router.message(CommandStart(), F.chat.type == "private")
async def start(
    m: Message,
    tg_user_id: int,
    command: CommandObject,
    is_admin: bool = False,
    is_super_admin: bool = False,
    is_game_admin: bool = False,
    is_finance_admin: bool = False,
    is_user_admin: bool = False,
):
    name = m.from_user.full_name if m.from_user else "رفیق"

    if not (is_admin or is_super_admin):
        required_group_id = configured_join_group_id()
        if required_group_id is not None:
            member_ok = await is_member(m.bot, required_group_id, tg_user_id)
            if not member_ok:
                join_target = await resolve_join_gate_target(m.bot, required_group_id)
                await m.answer(
                    panel(
                        "عضویت اجباری",
                        join_gate_body(
                            "برای ورود به ربات و شروع بازی، ابتدا باید عضو گروه بازی باشید.",
                            join_target,
                        ),
                    ),
                    reply_markup=join_gate_action_kb(
                        "start",
                        required_group_id,
                        invite_link=join_target.invite_link,
                    ),
                    parse_mode="HTML",
                )
                return

    # Telegram web_app buttons are private-chat only. Keep the existing join
    # gate above this branch; the Mini App independently authenticates the user.
    match = re.fullmatch(r"game_([1-9][0-9]{0,15})", command.args or "")
    if match and int(match.group(1)) <= 9007199254740991:
        gid = int(match.group(1))
        kb = InlineKeyboardBuilder()
        kb.button(text="📱 مشاهده جزئیات بازی", web_app=WebAppInfo(url=f"https://davarna.peymoonnet.de/mini/?game_id={gid}"))
        kb.button(text="⬅️ منوی اصلی", callback_data="nav:menu")
        kb.adjust(1)
        await m.answer(panel("جزئیات بازی", "برای مشاهده وضعیت ثبت‌شده بازی، مینی‌اپ را باز کنید."),
                       reply_markup=kb.as_markup(), parse_mode="HTML")
        return

    text = panel(
        "به دبرنای طوفان خوش اومدی",
        f"سلام <b>{h(name)}</b> 👋\n\n"
        "🛒 برای شرکت، از «خرید کارت» شروع کن و قانون همان بازی را بخوان.\n"
        "🃏 کارت‌ها و موجودی‌ات در همین ربات است.\n"
        "🔢 اعداد زنده و 🏁 نتایج را در تاپیک‌های مشخص گروه ببین.\n\n"
        "گزینه موردنظر را انتخاب کن 👇",
    )
    await m.answer(
        text,
        reply_markup=main_menu_kb(
            is_admin=is_admin,
            is_super_admin=is_super_admin,
            is_game_admin=is_game_admin,
            is_finance_admin=is_finance_admin,
            is_user_admin=is_user_admin,
        ),
        parse_mode="HTML",
    )
