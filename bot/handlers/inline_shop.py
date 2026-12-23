"""Low-overhead in-chat shop for Baka profile cosmetics and shields."""
import secrets
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice, Message
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import GameProfile, Wallet
from bot.services.economy_service import deduct_coins
from bot.services.user_service import get_or_create_wallet
from bot.utils.helpers import format_money

router = Router()

TITLES = {
    "gangster": ("Gangster", 2000),
    "mafia": ("Mafia Boss", 5000),
    "king": ("King/Queen 👑", 15000),
    "don": ("Don/Billionaire 💎", 50000),
}
BADGES = {
    "fighter": ("Fighter Badge ⚔️", 3000),
    "rich": ("Rich Badge 💰", 10000),
    "legend": ("Legend Badge 🔥", 25000),
}
STAR_SHIELDS = {7: 50, 30: 150}


async def _game_profile(session: AsyncSession, user_id: int) -> GameProfile:
    row = await session.get(GameProfile, user_id)
    if row is not None:
        return row
    candidate = GameProfile(user_id=user_id)
    try:
        async with session.begin_nested():
            session.add(candidate)
            await session.flush()
        return candidate
    except IntegrityError:
        return await session.get(GameProfile, user_id)


def _main_keyboard(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👑 Titles", callback_data=f"is:cat:title:{user_id}"),
         InlineKeyboardButton(text="🎖️ Badges", callback_data=f"is:cat:badge:{user_id}")],
        [InlineKeyboardButton(text="🛡️ Shields", callback_data=f"is:cat:shield:{user_id}")],
        [InlineKeyboardButton(text="❌ Close", callback_data=f"is:close:{user_id}")],
    ])


def _category_keyboard(category: str, user_id: int) -> InlineKeyboardMarkup:
    rows = []
    if category == "title":
        for key, (label, price) in TITLES.items():
            rows.append([InlineKeyboardButton(text=f"{label} — {format_money(price)}", callback_data=f"is:buy:title:{key}:{user_id}")])
    elif category == "badge":
        for key, (label, price) in BADGES.items():
            rows.append([InlineKeyboardButton(text=f"{label} — {format_money(price)}", callback_data=f"is:buy:badge:{key}:{user_id}")])
    else:
        rows.extend([
            [InlineKeyboardButton(text="24h Coin Shield — 500 Coins", callback_data=f"is:buy:shield24:24h:{user_id}")],
            [InlineKeyboardButton(text="7d Shield — 50 ⭐", callback_data=f"is:stars:7:{user_id}")],
            [InlineKeyboardButton(text="30d Shield — 150 ⭐", callback_data=f"is:stars:30:{user_id}")],
        ])
    rows.append([InlineKeyboardButton(text="◀️ Shop", callback_data=f"is:home:{user_id}"),
                 InlineKeyboardButton(text="❌ Close", callback_data=f"is:close:{user_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_shop(message: Message, session: AsyncSession, user_id: int):
    wallet = await get_or_create_wallet(session, user_id)
    profile = await _game_profile(session, user_id)
    title = escape(profile.equipped_title or "None")
    badge = escape(profile.equipped_badge or "None")
    await message.reply(
        "🛍️ <b>BAKA COIN SHOP</b>\n"
        f"💰 Wallet: <b>{format_money(wallet.balance or 0)}</b>\n"
        f"👑 Equipped Title: <b>{title}</b>\n"
        f"🎖️ Equipped Badge: <b>{badge}</b>\n\n"
        "Choose a category below:",
        parse_mode="HTML",
        reply_markup=_main_keyboard(user_id),
    )


@router.message(Command("items"))
async def open_inline_shop(message: Message, db_session: AsyncSession, db_user=None, **kwargs):
    if db_user is None:
        await message.reply("Open Alexa with /start before using the shop.")
        return
    await _show_shop(message, db_session, db_user.id)


def _owner(callback: CallbackQuery, owner_id: int) -> bool:
    return bool(callback.from_user and callback.from_user.id == owner_id)


@router.callback_query(F.data.startswith("is:"))
async def inline_shop_callback(callback: CallbackQuery, db_session: AsyncSession, db_user=None, **kwargs):
    parts = (callback.data or "").split(":")
    try:
        owner_id = int(parts[-1])
    except (ValueError, IndexError):
        await callback.answer("This shop button is invalid.", show_alert=True)
        return
    if not _owner(callback, owner_id):
        await callback.answer("This shop belongs to another player.", show_alert=True)
        return
    if db_user is None or db_user.id != owner_id:
        await callback.answer("User record is unavailable. Send /start first.", show_alert=True)
        return

    action = parts[1] if len(parts) > 1 else ""
    if action == "close":
        if callback.message:
            await callback.message.delete()
        await callback.answer()
        return
    if action == "home":
        wallet = await get_or_create_wallet(db_session, owner_id)
        await callback.message.edit_text(
            f"🛍️ <b>BAKA COIN SHOP</b>\n💰 Wallet: <b>{format_money(wallet.balance or 0)}</b>\n\nChoose a category:",
            parse_mode="HTML", reply_markup=_main_keyboard(owner_id),
        )
        await callback.answer()
        return
    if action == "cat" and len(parts) == 4:
        category = parts[2]
        if category not in {"title", "badge", "shield"}:
            await callback.answer("Unknown shop category.", show_alert=True)
            return
        wallet = await get_or_create_wallet(db_session, owner_id)
        heading = {"title": "👑 TITLES", "badge": "🎖️ BADGES", "shield": "🛡️ SHIELDS"}[category]
        await callback.message.edit_text(
            f"<b>{heading}</b>\n💰 Wallet: <b>{format_money(wallet.balance or 0)}</b>\n\nChoose an item:",
            parse_mode="HTML", reply_markup=_category_keyboard(category, owner_id),
        )
        await callback.answer()
        return
    if action == "buy" and len(parts) == 5:
        kind, key = parts[2], parts[3]
        if kind == "title" and key in TITLES:
            label, price = TITLES[key]
            profile = await _game_profile(db_session, owner_id)
            column = "equipped_title"
        elif kind == "badge" and key in BADGES:
            label, price = BADGES[key]
            profile = await _game_profile(db_session, owner_id)
            column = "equipped_badge"
        elif kind == "shield24":
            label, price = "24h Coin Shield", 500
            profile = await _game_profile(db_session, owner_id)
            current = profile.protection_until
            if current is not None and current.tzinfo is None:
                current = current.replace(tzinfo=timezone.utc)
            now = datetime.now(timezone.utc)
            if current and current > now:
                await callback.answer("Your shield is already active.", show_alert=True)
                return
            column = "protection_until"
        else:
            await callback.answer("This item is unavailable.", show_alert=True)
            return
        if column != "protection_until" and getattr(profile, column, None) == label:
            await callback.answer("That item is already equipped.", show_alert=True)
            return
        ok, balance = await deduct_coins(db_session, owner_id, price, "shop_purchase", f"Purchased {label}")
        if not ok:
            await callback.answer(f"Not enough Coins. Wallet: {format_money(balance)}", show_alert=True)
            return
        if column == "protection_until":
            profile.protection_until = datetime.now(timezone.utc) + timedelta(hours=24)
        else:
            setattr(profile, column, label)
        await callback.answer(f"Purchased {label} for {format_money(price)}!", show_alert=True)
        wallet = await get_or_create_wallet(db_session, owner_id)
        await callback.message.edit_text(
            f"✅ <b>Purchase successful!</b>\n{escape(label)}\n💰 Remaining wallet: <b>{format_money(wallet.balance or 0)}</b>",
            parse_mode="HTML",
            reply_markup=_main_keyboard(owner_id),
        )
        return
    if action == "stars" and len(parts) == 4:
        try:
            days = int(parts[2])
            price = STAR_SHIELDS[days]
        except (ValueError, KeyError):
            await callback.answer("This Stars shield is unavailable.", show_alert=True)
            return
        payload = f"game_protect_{owner_id}_{days}_{price}_{secrets.token_hex(5)}"
        try:
            await callback.bot.send_invoice(
                chat_id=owner_id,
                title=f"{days}-Day Protection Shield",
                description=f"Protect your virtual game profile for {days} days.",
                payload=payload,
                currency="XTR",
                prices=[LabeledPrice(label=f"{days}-Day Shield", amount=price)],
                provider_token="",
            )
            await callback.answer("Stars checkout sent in your private chat.")
        except Exception:
            await callback.answer("Open a private chat with Alexa and press /start first.", show_alert=True)
        return
    await callback.answer("This shop action is not available.", show_alert=True)
