import asyncio
from datetime import datetime, timedelta, timezone
from html import escape
import re
from urllib.parse import urlparse

from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, InlineKeyboardMarkup, InlineKeyboardButton
from sqlalchemy import select, update

from bot.config import settings
from bot.database.models import WelcomeSponsorAd, GlobalWelcomeConfig
from aiogram.utils.keyboard import InlineKeyboardBuilder

router = Router()


class WelcomeSponsorStates(StatesGroup):
    waiting_owner_set = State()
    waiting_paid_submission = State()


def _is_owner(user_id: int) -> bool:
    return bool(user_id) and user_id in {
        int(value) for value in (
            getattr(settings, "BOT_OWNER_ID", 0),
            getattr(settings, "OWNER_ID", 0),
        ) if value
    }


def _valid_url(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme == "https" and bool(parsed.netloc) and len(value) <= 512


async def active_welcome_sponsor(session):
    """Fetch only the two fields needed by the welcome markup."""
    now = datetime.now(timezone.utc)
    row = (await session.execute(
        select(WelcomeSponsorAd.title, WelcomeSponsorAd.url)
        .where(
            WelcomeSponsorAd.status == "active",
            WelcomeSponsorAd.expiry.is_not(None),
            WelcomeSponsorAd.expiry > now,
        )
        .order_by(WelcomeSponsorAd.id.desc())
        .limit(1)
    )).first()
    return row


async def build_welcome_markup(bot, session):
    """Build just the inline keyboard for an existing welcome message."""
    sponsor = await active_welcome_sponsor(session)
    global_config = await session.get(GlobalWelcomeConfig, 1)
    bot_identity = await bot.get_me()
    rows = []
    if sponsor and sponsor.title and sponsor.url:
        rows.append([InlineKeyboardButton(text=sponsor.title[:64], url=sponsor.url)])
    if global_config and global_config.button_text and global_config.button_url:
        rows.append([InlineKeyboardButton(
            text=global_config.button_text[:64], url=global_config.button_url
        )])
    rows.append([InlineKeyboardButton(
        text="➕ Add Alexa to Your Group",
        url=f"https://t.me/{bot_identity.username}?startgroup=true",
    )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _owner_menu():
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ Set Welcome Sponsor Ad", callback_data="owner:welcome_sponsor:set")
    builder.button(text="📊 Status", callback_data="owner:welcome_sponsor:status")
    builder.button(text="🗑️ Remove", callback_data="owner:welcome_sponsor:remove")
    builder.button(text="◀️ Owner Panel", callback_data="owner:menu")
    builder.adjust(1)
    return builder.as_markup()


@router.callback_query(F.data == "owner:welcome_sponsor")
async def welcome_sponsor_menu(callback: CallbackQuery):
    if not _is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    await callback.message.edit_text(
        "📣 <b>WELCOME SPONSOR AD</b>\n\n"
        "Set a sponsor URL button shown above the permanent Add Alexa button on each new-member welcome.\n"
        "The ad automatically expires and the owner receives one expiry alert.",
        parse_mode="HTML", reply_markup=_owner_menu(),
    )
    await callback.answer()


@router.callback_query(F.data == "owner:welcome_sponsor:set")
async def welcome_sponsor_set_start(callback: CallbackQuery, state: FSMContext):
    if not _is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    await state.set_state(WelcomeSponsorStates.waiting_owner_set)
    await callback.message.answer(
        "Send: <code>Button Title | https://example.com/link | Days | @ClientUsername</code>\n"
        "Days must be 1–365. Send /cancel to stop.",
        parse_mode="HTML",
    )
    await callback.answer()


async def _activate_ad(session, *, title, url, days, username, advertiser_user_id=None, payment_charge_id=None):
    now = datetime.now(timezone.utc)
    await session.execute(
        update(WelcomeSponsorAd)
        .where(WelcomeSponsorAd.status == "active")
        .values(status="replaced")
    )
    row = WelcomeSponsorAd(
        title=title, url=url, client_username=username,
        advertiser_user_id=advertiser_user_id, status="active",
        expiry=now + timedelta(days=days),
        expiry_notified=False, payment_charge_id=payment_charge_id,
    )
    session.add(row)
    await session.commit()
    return row


def _parse_ad_submission(raw):
    parts = [part.strip() for part in (raw or "").split("|")]
    if len(parts) != 4:
        return None
    title, url, days_text, username = parts
    if not title or len(title) > 64 or not _valid_url(url):
        return None
    try:
        days = int(days_text)
    except ValueError:
        return None
    if not 1 <= days <= 365:
        return None
    if username and not re.fullmatch(r"@[A-Za-z0-9_]{5,32}", username):
        return None
    return title, url, days, username or None


@router.message(WelcomeSponsorStates.waiting_owner_set)
async def welcome_sponsor_set_input(message: Message, state: FSMContext, db_session):
    if not message.from_user or not _is_owner(message.from_user.id) or message.chat.type != "private":
        await state.clear()
        return
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        await message.answer("Welcome sponsor setup cancelled.")
        return
    parsed = _parse_ad_submission(raw)
    if not parsed:
        await message.answer(
            "Invalid format. Use: <code>Button Title | https://example.com/link | Days | @ClientUsername</code>",
            parse_mode="HTML",
        )
        return
    title, url, days, username = parsed
    row = await _activate_ad(
        db_session, title=title, url=url, days=days, username=username,
        advertiser_user_id=message.from_user.id,
    )
    await state.clear()
    await message.answer(f"✅ Welcome sponsor button <b>{escape(title)}</b> is active for {days} day(s).", parse_mode="HTML")


@router.message(WelcomeSponsorStates.waiting_paid_submission)
async def welcome_sponsor_paid_input(message: Message, state: FSMContext, db_session):
    if message.chat.type != "private" or not message.from_user:
        return
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        await message.answer("Welcome ad submission cancelled. Contact the owner if you already paid.")
        return
    parsed = _parse_ad_submission(raw)
    if not parsed:
        await message.answer(
            "Send: <code>Button Title | https://example.com/link | 7 | @ClientUsername</code>",
            parse_mode="HTML",
        )
        return
    title, url, days, username = parsed
    if days != 7:
        await message.answer("The paid Welcome Sponsor package is fixed at 7 days.")
        return
    data = await state.get_data()
    charge_id = data.get("welcome_ad_charge_id")
    if charge_id:
        duplicate = await db_session.scalar(
            select(WelcomeSponsorAd.id).where(WelcomeSponsorAd.payment_charge_id == charge_id)
        )
        if duplicate:
            await state.clear()
            await message.answer("This payment has already been submitted.")
            return
    row = WelcomeSponsorAd(
        title=title, url=url, client_username=username,
        advertiser_user_id=message.from_user.id, status="pending",
        expiry=None, expiry_notified=False, payment_charge_id=charge_id,
    )
    db_session.add(row)
    await db_session.commit()
    owner_ids = {
        int(value) for value in (
            getattr(settings, "BOT_OWNER_ID", 0),
            getattr(settings, "OWNER_ID", 0),
        ) if value
    }
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Approve & Activate", callback_data=f"welcome_ad:approve:{row.id}"),
        InlineKeyboardButton(text="❌ Reject", callback_data=f"welcome_ad:reject:{row.id}"),
    ]])
    for owner_id in owner_ids:
        await message.bot.send_message(
            owner_id,
            f"📣 <b>Welcome Sponsor Ad awaiting approval</b>\n"
            f"Ad: <code>#{row.id}</code>\nClient: {escape(username or 'Not supplied')}\n"
            f"Title: <b>{escape(title)}</b>\nURL: {escape(url)}\nDuration: {days} days\n"
            f"Advertiser ID: <code>{message.from_user.id}</code>",
            parse_mode="HTML", reply_markup=markup,
        )
    await state.clear()
    await message.answer("✅ Welcome ad submitted. It will go live after owner approval.")


@router.callback_query(F.data.startswith("welcome_ad:"))
async def welcome_sponsor_paid_review(callback: CallbackQuery, db_session):
    if not _is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        action, _kind, row_id_text = callback.data.split(":")
        row_id = int(row_id_text)
    except (ValueError, TypeError):
        await callback.answer("Invalid submission.", show_alert=True)
        return
    row = await db_session.get(WelcomeSponsorAd, row_id)
    if not row or row.status != "pending":
        await callback.answer("This submission was already processed.", show_alert=True)
        return
    if action == "welcome_ad" and _kind == "approve":
        now = datetime.now(timezone.utc)
        await db_session.execute(
            update(WelcomeSponsorAd)
            .where(WelcomeSponsorAd.status == "active")
            .values(status="replaced")
        )
        row.status = "active"
        row.expiry = now + timedelta(days=7)
        row.expiry_notified = False
        await db_session.commit()
        try:
            await callback.bot.send_message(row.advertiser_user_id, "✅ Your 7-day Welcome Sponsor Ad is approved and active.")
        except Exception:
            pass
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.answer("Welcome ad activated.")
    else:
        row.status = "rejected"
        await db_session.commit()
        try:
            await callback.bot.send_message(row.advertiser_user_id, "Your Welcome Sponsor Ad submission was rejected. Contact the owner.")
        except Exception:
            pass
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.answer("Submission rejected.")


@router.callback_query(F.data == "owner:welcome_sponsor:status")
async def welcome_sponsor_status(callback: CallbackQuery, db_session):
    if not _is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    now = datetime.now(timezone.utc)
    row = await db_session.scalar(
        select(WelcomeSponsorAd).where(
            WelcomeSponsorAd.status == "active",
            WelcomeSponsorAd.expiry > now,
        ).order_by(WelcomeSponsorAd.id.desc()).limit(1)
    )
    if row:
        expiry = row.expiry if row.expiry.tzinfo else row.expiry.replace(tzinfo=timezone.utc)
        remaining = expiry - now
        total_seconds = max(0, int(remaining.total_seconds()))
        days, rem = divmod(total_seconds, 86400)
        hours, seconds = divmod(rem, 3600)
        minutes = seconds // 60
        status = (
            f"🟢 <b>ACTIVE</b>\nTitle: <b>{escape(row.title)}</b>\n"
            f"Client: {escape(row.client_username or 'Not supplied')}\n"
            f"Remaining: <b>{days}d {hours}h {minutes}m</b>\n"
            f"Expires: <code>{expiry:%Y-%m-%d %H:%M UTC}</code>"
        )
    else:
        status = "⚪ No active Welcome Sponsor Ad."
    await callback.message.edit_text("📣 <b>WELCOME SPONSOR STATUS</b>\n\n" + status, parse_mode="HTML", reply_markup=_owner_menu())
    await callback.answer()


@router.callback_query(F.data == "owner:welcome_sponsor:remove")
async def welcome_sponsor_remove(callback: CallbackQuery, db_session):
    if not _is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    result = await db_session.execute(
        update(WelcomeSponsorAd)
        .where(WelcomeSponsorAd.status == "active")
        .values(status="removed")
    )
    await db_session.commit()
    await callback.message.edit_text(
        f"🗑️ Removed {result.rowcount or 0} active Welcome Sponsor Ad(s).",
        reply_markup=_owner_menu(),
    )
    await callback.answer("Welcome sponsor removed.")


async def welcome_sponsor_expiry_loop(bot):
    """Poll expired rows with short-lived sessions; no in-memory ad cache."""
    from bot.database.connection import async_session_maker
    while True:
        try:
            async with async_session_maker() as session:
                now = datetime.now(timezone.utc)
                expired = (await session.scalars(
                    select(WelcomeSponsorAd).where(
                        WelcomeSponsorAd.status == "active",
                        WelcomeSponsorAd.expiry <= now,
                        WelcomeSponsorAd.expiry_notified.is_(False),
                    ).order_by(WelcomeSponsorAd.id.asc()).limit(20)
                )).all()
                notifications = [
                    (row.id, row.title, row.client_username)
                    for row in expired
                ]
                for row in expired:
                    row.status = "expired"
                    row.expiry_notified = True
                await session.commit()
            owner_ids = {
                int(value) for value in (
                    getattr(settings, "BOT_OWNER_ID", 0),
                    getattr(settings, "OWNER_ID", 0),
                ) if value
            }
            for ad_id, title, username in notifications:
                for owner_id in owner_ids:
                    try:
                        await bot.send_message(
                            owner_id,
                            f"⏰ Welcome Sponsor Ad expired.\nAd: <code>#{ad_id}</code>\n"
                            f"Title: <b>{escape(title)}</b>\nClient: {escape(username or 'Not supplied')}",
                            parse_mode="HTML",
                        )
                    except Exception:
                        pass
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await asyncio.sleep(60)


def start_welcome_sponsor_expiry_monitor(bot):
    task = getattr(bot, "_welcome_sponsor_expiry_task", None)
    if task is None or task.done():
        task = asyncio.create_task(welcome_sponsor_expiry_loop(bot), name="welcome-sponsor-expiry")
        object.__setattr__(bot, "_welcome_sponsor_expiry_task", task)
    return task
