import re
import secrets
from datetime import datetime, timedelta, timezone

from aiogram import Router, F
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, InlineKeyboardMarkup, InlineKeyboardButton, LabeledPrice, PreCheckoutQuery
from sqlalchemy import select, func

from bot.config import settings
from bot.database.models import User, Group, SponsorButton, PaidAdSubmission

router = Router()
_URL_RE = re.compile(r"^https://t\.me/[A-Za-z0-9_+/=-]+/?$")
OWNER_IDS = {int(value) for value in (getattr(settings, "OWNER_ID", 0), getattr(settings, "BOT_OWNER_ID", 0)) if value}


def is_paid_ads_owner(user_id: int) -> bool:
    return user_id in OWNER_IDS


class PaidAdStates(StatesGroup):
    waiting_sponsor_submission = State()
    waiting_owner_sponsor_add = State()


def calculate_prices(total_users: int, total_groups: int) -> dict:
    users_extra = max(0, total_users - 4000) // 1000
    groups_extra = max(0, total_groups - 200) // 100
    return {
        "groups_price": 200 + groups_extra * 50,
        "dm_price": 300 + users_extra * 50,
        "combo_price": 450 + users_extra * 50 + groups_extra * 50,
        "pinned_price": 600 + max(0, total_users - 4000) // 1000 * 100,
    }


async def live_ad_stats(session):
    total_users = await session.scalar(
        select(func.count()).select_from(User).where(User.dm_started.is_(True), User.is_bot.is_(False))
    ) or 0
    total_groups = await session.scalar(
        select(func.count()).select_from(Group).where(Group.is_active.is_(True))
    ) or 0
    return int(total_users), int(total_groups)


def _pricing_markup(total_users: int, total_groups: int):
    prices = calculate_prices(total_users, total_groups)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"👥 Groups Broadcast ({total_groups}+ Groups) — {prices['groups_price']} Stars", callback_data="paid_ads_soon")],
        [InlineKeyboardButton(text=f"📨 DM Broadcast ({total_users}+ Users) — {prices['dm_price']} Stars", callback_data="paid_ads_soon")],
        [InlineKeyboardButton(text=f"🚀 Full Combo (DMs + Groups) — {prices['combo_price']} Stars", callback_data="paid_ads_soon")],
        [InlineKeyboardButton(text=f"📌 7 Days Start Menu Button — {prices['pinned_price']} Stars", callback_data="paid_ads_pinned")],
    ])


@router.callback_query(F.data == "paid_ads_info")
async def paid_ads_info(callback: CallbackQuery, db_session, **kwargs):
    users, groups = await live_ad_stats(db_session)
    await callback.message.answer(
        "📢 <b>PAID ADS / PROMOTE</b>\\n\\n"
        f"👤 Active DM Users: <b>{users}+</b>\\n"
        f"👥 Active Groups: <b>{groups}+</b>\\n\\n"
        "Choose an advertising placement:",
        parse_mode="HTML", reply_markup=_pricing_markup(users, groups),
    )
    await callback.answer()


@router.callback_query(F.data == "paid_ads_soon")
async def paid_ads_coming_soon(callback: CallbackQuery):
    await callback.answer("Coming soon — launching shortly", show_alert=True)


async def _ask_sponsor_submission(message: Message, state: FSMContext, *, owner_free: bool):
    await state.set_state(PaidAdStates.waiting_sponsor_submission)
    await state.update_data(owner_free=owner_free)
    await message.answer(
        "📌 Send your sponsor button in this format:\\n"
        "<code>Button Title | https://t.me/your_channel</code>\\n\\n"
        "The button will be active for 7 days after owner approval. Send /cancel to stop.",
        parse_mode="HTML",
    )


@router.callback_query(F.data == "paid_ads_pinned")
async def paid_ads_pinned(callback: CallbackQuery, state: FSMContext, db_session, **kwargs):
    if is_paid_ads_owner(callback.from_user.id):
        await _ask_sponsor_submission(callback.message, state, owner_free=True)
        await callback.answer("Owner bypass: no payment required.")
        return
    users, groups = await live_ad_stats(db_session)
    price = calculate_prices(users, groups)["pinned_price"]
    payload = f"ad_pinned_{callback.from_user.id}_{price}_{secrets.token_hex(5)}"
    await callback.bot.send_invoice(
        chat_id=callback.from_user.id,
        title="7-Day Start Menu Sponsor Button",
        description="Your approved sponsor link will appear in ALEXA's /start menu for 7 days.",
        payload=payload,
        currency="XTR",
        prices=[LabeledPrice(label="7-Day Sponsor Button", amount=price)],
        provider_token="",
    )
    await callback.answer()


@router.pre_checkout_query()
async def paid_ads_pre_checkout(query: PreCheckoutQuery):
    parts = (query.invoice_payload or "").split("_")
    valid = (
        len(parts) == 5 and parts[0] == "ad" and parts[1] == "pinned"
        and parts[2].isdigit() and int(parts[2]) == query.from_user.id
        and parts[3].isdigit() and query.currency == "XTR"
        and query.total_amount == int(parts[3])
    )
    await query.answer(ok=valid, error_message=None if valid else "This sponsor invoice is invalid or no longer matches its price.")


@router.message(F.successful_payment)
async def paid_ads_payment_success(message: Message, state: FSMContext, **kwargs):
    payment = message.successful_payment
    parts = (payment.invoice_payload or "").split("_")
    if not (
        len(parts) == 5 and parts[0] == "ad" and parts[1] == "pinned"
        and parts[2].isdigit() and int(parts[2]) == message.from_user.id
        and parts[3].isdigit() and payment.currency == "XTR"
        and payment.total_amount == int(parts[3])
    ):
        await message.answer("Payment details could not be verified. Please contact the owner.")
        return
    await state.update_data(payment_charge_id=payment.telegram_payment_charge_id)
    await _ask_sponsor_submission(message, state, owner_free=False)


@router.message(PaidAdStates.waiting_sponsor_submission)
async def paid_ads_submit_sponsor(message: Message, state: FSMContext, db_session, **kwargs):
    if message.chat.type != "private" or not message.from_user:
        return
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        await message.answer("Sponsor submission cancelled.")
        return
    if "|" not in raw:
        await message.answer("Format: Button Title | https://t.me/your_channel")
        return
    title, url = (part.strip() for part in raw.split("|", 1))
    if not title or len(title) > 64 or not _URL_RE.fullmatch(url):
        await message.answer("Please use a title up to 64 characters and a valid https://t.me/ link.")
        return
    data = await state.get_data()
    charge_id = data.get("payment_charge_id")\n    if charge_id:\n        existing = await db_session.scalar(select(PaidAdSubmission).where(PaidAdSubmission.payment_charge_id == charge_id))\n        if existing:\n            await state.clear()\n            await message.answer("This Stars payment has already been submitted.")\n            return\n    submission = PaidAdSubmission(user_id=message.from_user.id, title=title, url=url, status="pending", payment_charge_id=charge_id)
    db_session.add(submission)
    await db_session.flush()
    await db_session.commit()
    owner_id = settings.OWNER_ID or settings.BOT_OWNER_ID
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Approve & Run", callback_data=f"paid_ads_approve:{submission.id}"),
        InlineKeyboardButton(text="❌ Reject", callback_data=f"paid_ads_reject:{submission.id}"),
    ]])
    await message.bot.send_message(
        owner_id,
        f"📢 <b>New sponsor button submission</b>\\n"
        f"User: <code>{message.from_user.id}</code>\\n"
        f"Title: <b>{title}</b>\\nURL: {url}\\n"
        f"Payment: {'Owner free bypass' if data.get('owner_free') else 'Telegram Stars verified'}",
        parse_mode="HTML", reply_markup=markup,
    )
    await state.clear()
    await message.answer("✅ Your sponsor button was submitted to the owner for approval.")


async def _owner_submission_action(callback: CallbackQuery, db_session, approve: bool):
    if not is_paid_ads_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        submission_id = int(callback.data.rsplit(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Invalid submission.", show_alert=True)
        return
    row = await db_session.get(PaidAdSubmission, submission_id)
    if not row or row.status != "pending":
        await callback.answer("This submission was already processed.", show_alert=True)
        return
    if approve:
        db_session.add(SponsorButton(
            title=row.title, url=row.url,
            expiry=datetime.now(timezone.utc) + timedelta(days=7),
        ))
        row.status = "approved"
        row.approved_at = datetime.now(timezone.utc)
        await db_session.commit()
        try:
            await callback.bot.send_message(row.user_id, "✅ Your sponsor button was approved and is now live in ALEXA's /start menu for 7 days.")
        except Exception:
            pass
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.answer("Sponsor button approved and activated.")
    else:
        row.status = "rejected"
        await db_session.commit()
        try:
            await callback.bot.send_message(row.user_id, "Your sponsor button submission was rejected by the owner.")
        except Exception:
            pass
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.answer("Submission rejected.")


@router.callback_query(F.data.startswith("paid_ads_approve:"))
async def paid_ads_approve(callback: CallbackQuery, db_session, **kwargs):
    await _owner_submission_action(callback, db_session, True)


@router.callback_query(F.data.startswith("paid_ads_reject:"))
async def paid_ads_reject(callback: CallbackQuery, db_session, **kwargs):
    await _owner_submission_action(callback, db_session, False)


async def _render_owner_ads(callback: CallbackQuery, db_session):
    now = datetime.now(timezone.utc)
    rows = (await db_session.scalars(
        select(SponsorButton).where(SponsorButton.expiry > now).order_by(SponsorButton.expiry.asc()).limit(30)
    )).all()
    buttons = [[InlineKeyboardButton(text=f"🗑️ {item.title[:40]}", callback_data=f"owner:paid_ads:delete:{item.id}")] for item in rows]
    buttons.append([InlineKeyboardButton(text="➕ Add Start Button", callback_data="owner:paid_ads:add")])
    buttons.append([InlineKeyboardButton(text="◀️ Owner Panel", callback_data="owner:menu")])
    body = ["📢 <b>MANAGE PAID ADS</b>", "", "Active sponsor buttons:"]
    body.extend(f"• <b>{item.title}</b> — expires {item.expiry.strftime('%Y-%m-%d %H:%M UTC')}" for item in rows)
    if not rows:
        body.append("No active sponsor buttons.")
    await callback.message.edit_text("\\n".join(body), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))


@router.callback_query(F.data == "owner:paid_ads")
async def owner_paid_ads(callback: CallbackQuery, db_session, **kwargs):
    if not is_paid_ads_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    await _render_owner_ads(callback, db_session)
    await callback.answer()


@router.callback_query(F.data.startswith("owner:paid_ads:delete:"))
async def owner_paid_ads_delete(callback: CallbackQuery, db_session, **kwargs):
    if not is_paid_ads_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        button_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid sponsor button.", show_alert=True)
        return
    row = await db_session.get(SponsorButton, button_id)
    if not row:
        await callback.answer("Sponsor button not found.", show_alert=True)
        return
    await db_session.delete(row)
    await db_session.commit()
    await _render_owner_ads(callback, db_session)
    await callback.answer("Sponsor button deleted.")


@router.callback_query(F.data == "owner:paid_ads:add")
async def owner_paid_ads_add(callback: CallbackQuery, state: FSMContext, **kwargs):
    if not is_paid_ads_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    await state.set_state(PaidAdStates.waiting_owner_sponsor_add)
    await callback.message.answer(
        "Send: <code>Button Title | https://t.me/your_channel</code>\\n"
        "Owner-added buttons are active for 7 days. Send /cancel to stop.",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(PaidAdStates.waiting_owner_sponsor_add)
async def owner_paid_ads_add_input(message: Message, state: FSMContext, db_session, **kwargs):
    if not message.from_user or not is_paid_ads_owner(message.from_user.id) or message.chat.type != "private":
        await state.clear()
        return
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        await message.answer("Cancelled.")
        return
    if "|" not in raw:
        await message.answer("Format: Button Title | https://t.me/your_channel")
        return
    title, url = (part.strip() for part in raw.split("|", 1))
    if not title or len(title) > 64 or not _URL_RE.fullmatch(url):
        await message.answer("Please use a title up to 64 characters and a valid https://t.me/ link.")
        return
    db_session.add(SponsorButton(title=title, url=url, expiry=datetime.now(timezone.utc) + timedelta(days=7)))
    await db_session.commit()
    await state.clear()
    await message.answer("✅ Sponsor button added for 7 days.")
