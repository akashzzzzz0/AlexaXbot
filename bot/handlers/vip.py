"""VIP Companion plans and Telegram Stars checkout."""
from datetime import datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import User

router = Router(name="vip_companion")

PLANS = {
    3: {"stars": 50, "label": "3 Days Trial"},
    7: {"stars": 100, "label": "7 Days (Best Value)"},
    30: {"stars": 300, "label": "1 Month VIP"},
}


def vip_plans_keyboard():
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    builder = InlineKeyboardBuilder()
    builder.button(text="✨ 3 Days Trial — 50 Stars", callback_data="vip:buy:3")
    builder.button(text="🔥 7 Days (Best Value) — 100 Stars", callback_data="vip:buy:7")
    builder.button(text="👑 1 Month VIP — 300 Stars", callback_data="vip:buy:30")
    builder.adjust(1)
    return builder.as_markup()


def _plans_text() -> str:
    return (
        "Hey there! Welcome to my private VIP space. 💖✨\n"
        "Standard chat has a daily message limit—inside Private VIP Chat, you get unlimited conversations, priority replies, and a dedicated AI companion experience whenever you want to talk. 🌙💬\n"
        "🌍 I can chat with you in English, Hindi, Urdu, Chinese, Spanish, Arabic, and most other languages—just message me in yours!\n"
        "Pick a plan below to unlock unlimited access right away! 👇"
    )


@router.message(Command("vipcompanion"))
async def vip_companion_command(message: Message):
    if message.chat.type != "private":
        await message.answer("Please open ALEXA in a private chat to purchase Private VIP Chat.")
        return
    await message.answer(_plans_text(), parse_mode="HTML", reply_markup=vip_plans_keyboard())


@router.callback_query(F.data == "vip:open")
async def vip_companion_menu(callback: CallbackQuery):
    if not callback.message or callback.message.chat.type != "private":
        await callback.answer("Open ALEXA in a private chat to view Private VIP Chat.", show_alert=True)
        return
    try:
        await callback.message.edit_text(
            _plans_text(),
            parse_mode="HTML",
            reply_markup=vip_plans_keyboard(),
        )
    except Exception:
        await callback.message.answer(
            _plans_text(),
            parse_mode="HTML",
            reply_markup=vip_plans_keyboard(),
        )
    await callback.answer()


def _is_bot_owner(user_id: int) -> bool:
    """Check both supported owner-ID settings through the canonical alias."""
    from bot.config import settings

    owner_ids = {
        int(owner_id)
        for owner_id in (settings.OWNER_ID, settings.BOT_OWNER_ID)
        if owner_id
    }
    return int(user_id) in owner_ids


def _extend_vip_access(user: User, days: int, now: datetime = None) -> datetime:
    """Extend from the later of now or the user's existing VIP expiry."""
    now = now or datetime.now(timezone.utc)
    current_expiry = user.vip_expiry
    if current_expiry is not None and current_expiry.tzinfo is None:
        current_expiry = current_expiry.replace(tzinfo=timezone.utc)
    base_time = current_expiry if current_expiry and current_expiry > now else now
    user.is_vip = True
    user.vip_expiry = base_time + timedelta(days=days)
    return user.vip_expiry


@router.callback_query(F.data.startswith("vip:buy:"))
async def vip_buy_plan(
    callback: CallbackQuery,
    db_session: AsyncSession = None,
    db_user: User = None,
    **kwargs,
):
    if not callback.message or callback.message.chat.type != "private":
        await callback.answer("Private VIP Chat can only be purchased in a private chat.", show_alert=True)
        return
    try:
        days = int((callback.data or "").rsplit(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Invalid VIP plan.", show_alert=True)
        return
    plan = PLANS.get(days)
    if not plan:
        await callback.answer("This VIP plan is unavailable.", show_alert=True)
        return

    user_id = callback.from_user.id
    if _is_bot_owner(user_id):
        if db_session is None:
            await callback.answer("VIP activation is temporarily unavailable. Please try again.", show_alert=True)
            return
        try:
            user = db_user or await db_session.get(User, user_id)
            if user is None:
                await callback.answer("Your account is not ready for VIP activation. Please send /start first.", show_alert=True)
                return
            _extend_vip_access(user, days)
            await db_session.flush()
            await db_session.commit()
        except Exception:
            await db_session.rollback()
            await callback.answer("VIP activation failed. Please try again.", show_alert=True)
            return

        await callback.message.answer(
            f"✅ Owner Bypass: VIP activated for {days} days (Free Test Mode)!"
        )
        await callback.answer("VIP activated for free.")
        return

    await callback.bot.send_invoice(
        chat_id=callback.message.chat.id,
        title=f"Private VIP Chat — {plan['label']}",
        description=f"Activate ALEXA Private VIP Chat for {plan['label'].lower()}.",
        payload=f"vip_companion:{days}:{user_id}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=plan["label"], amount=plan["stars"])],
    )
    await callback.answer()


@router.pre_checkout_query()
async def vip_pre_checkout(query: PreCheckoutQuery):
    try:
        prefix, raw_days, raw_user_id = query.invoice_payload.split(":")
        days = int(raw_days)
        user_id = int(raw_user_id)
        plan = PLANS.get(days)
        valid = (
            prefix == "vip_companion"
            and plan is not None
            and query.from_user.id == user_id
            and query.currency == "XTR"
            and query.total_amount == plan["stars"]
        )
    except (ValueError, AttributeError):
        valid = False

    if not valid:
        await query.answer(
            ok=False,
            error_message="This VIP invoice is invalid or no longer available. Please open /vip and try again.",
        )
        return
    await query.answer(ok=True)


@router.message(F.successful_payment)
async def vip_payment_success(
    message: Message,
    db_session: AsyncSession = None,
    db_user: User = None,
    **kwargs,
):
    payment = message.successful_payment
    if message.chat.type != "private" or not message.from_user or not db_session:
        await message.answer("Payment received, but VIP activation needs support. Please contact ALEXA support.")
        return

    try:
        prefix, raw_days, raw_user_id = payment.invoice_payload.split(":")
        days = int(raw_days)
        user_id = int(raw_user_id)
        plan = PLANS.get(days)
        if (
            prefix != "vip_companion"
            or plan is None
            or user_id != message.from_user.id
            or payment.currency != "XTR"
            or payment.total_amount != plan["stars"]
        ):
            await message.answer("Payment details could not be verified. Please contact ALEXA support.")
            return

        user = db_user or await db_session.get(User, message.from_user.id)
        if user is None:
            await message.answer("Payment received, but your account could not be found. Please contact ALEXA support.")
            return

        _extend_vip_access(user, days)
        await db_session.flush()
        await db_session.commit()

        expiry_text = user.vip_expiry.strftime("%Y-%m-%d %H:%M UTC")
        await message.answer(
            "Awesome! Your Private VIP Chat is now unlocked. 💖🎉\n"
            "You now have unlimited messages with me in any language you like. How is your day going, and what would you like to talk about? 💬✨",
            parse_mode="HTML",
        )
    except Exception:
        await db_session.rollback()
        await message.answer("Payment was received, but VIP activation could not be completed. Please contact ALEXA support.")
