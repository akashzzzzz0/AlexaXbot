import re
import secrets
import time
from datetime import datetime, timedelta, timezone

from aiogram import Router, F
from aiogram.filters import StateFilter, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, InlineKeyboardMarkup, InlineKeyboardButton, LabeledPrice, PreCheckoutQuery
from sqlalchemy import select, func, delete

from bot.config import settings
from bot.database.models import (User, Group, SponsorButton, PaidAdSubmission, PaidBroadcastCampaign, DMBroadcastJob, GroupBroadcastJob, PaidAdsDMOptOut)

router = Router()
_URL_RE = re.compile(r"^https://t\.me/[A-Za-z0-9_+/=-]+/?$")
_LINK_TRIGGER_RE = re.compile(r"(?:https?://|t\.me/|telegram\.me/|(?<![\w@])@[A-Za-z][A-Za-z0-9_]{4,31}\b)", re.IGNORECASE)
_LINK_MENU_COOLDOWN_SECONDS = 43200
_link_menu_last_sent = {}
OWNER_IDS = {int(value) for value in (getattr(settings, "OWNER_ID", 0), getattr(settings, "BOT_OWNER_ID", 0)) if value}


def is_paid_ads_owner(user_id: int) -> bool:
    return user_id in OWNER_IDS


class PaidAdStates(StatesGroup):
    waiting_sponsor_submission = State()
    waiting_owner_sponsor_add = State()
    waiting_broadcast_content = State()


def calculate_prices(total_users: int, total_groups: int) -> dict:
    """Published fixed package prices; live audience counts remain database-backed."""
    return {
        "groups_price": 300,
        "dm_price": 400,
        "combo_price": 600,
        "pinned_price": 400,
        "welcome_price": 750,
    }


PAID_ADS_MENU_TEXT = (
    "📢 Want Real Members & Instant Growth?\n\n"
    "Stop wasting time on dead promotions. Put your channel, group, or bot directly in front of thousands of active Telegram users right now! 📈\n\n"
    "✅ 100% Real & Active Audience\n"
    "⚡ Instant Setup & High Engagement\n\n"
    "👇 Pick your package below and start growing today:"
)

PLACEMENT_DESCRIPTIONS = {
    "groups": "📢 Groups Broadcast — Placement Details\n\nYour promotional message/post will be broadcasted directly across all active Telegram groups where Alexa is added, giving your link instant mass visibility! 🚀",
    "dm": "📨 DM Broadcast — Placement Details\n\nYour promotional message will be sent directly to the private DMs (inboxes) of all active Alexa users, ensuring maximum open rates and real engagement! 🔥",
    "pinned": "📌 Start Bot Sponsor Button — Placement Details\n\nYour custom button (Title + Link) will appear directly inside Alexa’s /start welcome menu for 7 full days. Every user who starts or uses the bot will see your button right on the main screen! ⭐",
    "combo": "🚀 Combo Promo (DM + Groups) — Placement Details\n\nGet maximum reach with our all-in-one blast! Your promotional post will be broadcasted to both all active Alexa users in their DMs AND all groups where Alexa is added simultaneously! 💎",
    "welcome": "🎉 Groups Welcome Ad Button — Placement Details\n\nWhenever a new member joins any group where Alexa is active, your custom ad button will appear right below Alexa’s welcome message for 7 full days—capturing fresh, active users every minute! 🎉",
}


async def live_ad_stats(session):
    total_users = await session.scalar(
        select(func.count()).select_from(User).where(User.dm_started.is_(True), User.is_bot.is_(False))
    ) or 0
    total_groups = await session.scalar(
        select(func.count()).select_from(Group).where(Group.is_active.is_(True))
    ) or 0
    return int(total_users), int(total_groups)


def _pricing_markup(total_users: int = 0, total_groups: int = 0):
    prices = calculate_prices(0, 0)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"👥 Groups Broadcast — $6 USDT | {prices['groups_price']} ⭐", callback_data="paid_ads_groups")],
        [InlineKeyboardButton(text=f"📨 DM Broadcast — $8 USDT | {prices['dm_price']} ⭐", callback_data="paid_ads_dm")],
        [InlineKeyboardButton(text=f"📌 Start Bot Sponsor Button (7 Days) — $8 USDT | {prices['pinned_price']} ⭐", callback_data="paid_ads_pinned")],
        [InlineKeyboardButton(text=f"🚀 Combo Promo (DM + Groups) — $12 USDT | {prices['combo_price']} ⭐", callback_data="paid_ads_combo")],
        [InlineKeyboardButton(text=f"🎉 Groups Welcome Ad Button (7 Days) — $15 USDT | {prices['welcome_price']} ⭐", callback_data="paid_ads_welcome")],
    ])


async def _send_paid_ads_menu(message: Message):
    await message.answer(PAID_ADS_MENU_TEXT, reply_markup=_pricing_markup())


@router.message(StateFilter(None), F.chat.type == "private", F.text.regexp(_LINK_TRIGGER_RE) | F.caption.regexp(_LINK_TRIGGER_RE))
async def paid_ads_link_menu_trigger(message: Message, db_session, **kwargs):
    if not message.from_user or is_paid_ads_owner(message.from_user.id):
        return
    user_id = message.from_user.id
    now = time.monotonic()
    if now - _link_menu_last_sent.get(user_id, 0) < _LINK_MENU_COOLDOWN_SECONDS:
        return
    if await db_session.get(PaidAdsDMOptOut, user_id):
        return
    await _send_paid_ads_menu(message)
    _link_menu_last_sent[user_id] = now


@router.message(Command("ads_off"))
async def paid_ads_dm_opt_out(message: Message, db_session, state: FSMContext, **kwargs):
    if message.chat.type != "private" or not message.from_user:
        return
    existing = await db_session.get(PaidAdsDMOptOut, message.from_user.id)
    if existing is None:
        db_session.add(PaidAdsDMOptOut(user_id=message.from_user.id))
        await db_session.commit()
    await state.clear()
    await message.answer("✅ You are opted out of paid DM advertising. Use /ads_on if you change your mind.")


@router.message(Command("ads_on"))
async def paid_ads_dm_opt_in(message: Message, db_session, state: FSMContext, **kwargs):
    if message.chat.type != "private" or not message.from_user:
        return
    await db_session.execute(delete(PaidAdsDMOptOut).where(PaidAdsDMOptOut.user_id == message.from_user.id))
    await db_session.commit()
    await state.clear()
    await message.answer("✅ Paid DM advertising is enabled for your account again.")


@router.callback_query(F.data == "paid_ads_info")
async def paid_ads_info(callback: CallbackQuery, **kwargs):
    await _send_paid_ads_menu(callback.message)
    await callback.answer()


async def _ask_broadcast_content(message: Message, state: FSMContext, package: str, *, owner_free: bool, payment_charge_id=None):
    await state.set_state(PaidAdStates.waiting_broadcast_content)
    await state.update_data(
        broadcast_package=package,
        owner_free=owner_free,
        broadcast_payment_charge_id=payment_charge_id,
    )
    await message.answer(
        "📢 Send the ad message now (text, photo, video, document, or a message with a link).\n"
        "ALEXA will show the exact preview to the owner for approval before anything is sent.\n"
        "Send /cancel to stop.",
    )


async def _begin_broadcast_checkout(callback: CallbackQuery, package: str, state: FSMContext, db_session):
    if is_paid_ads_owner(callback.from_user.id):
        await _ask_broadcast_content(callback.message, state, package, owner_free=True)
        await callback.answer("Owner bypass: no payment required.")
        return
    users, groups = await live_ad_stats(db_session)
    prices = calculate_prices(users, groups)
    price = {"groups": prices["groups_price"], "dm": prices["dm_price"], "combo": prices["combo_price"]}[package]
    payload = f"ad_{package}_{callback.from_user.id}_{price}_{secrets.token_hex(5)}"
    titles = {"groups": "Paid Groups Broadcast", "dm": "Paid DM Broadcast", "combo": "Paid Full Combo Broadcast"}
    descriptions = {
        "groups": "Owner-reviewed ad delivery to groups that opted into promotional posts.",
        "dm": "Owner-reviewed ad delivery to users who have started the bot and have not been banned.",
        "combo": "Owner-reviewed ad delivery to eligible DMs and opted-in groups.",
    }
    await callback.bot.send_invoice(
        chat_id=callback.from_user.id,
        title=titles[package],
        description=descriptions[package],
        payload=payload,
        currency="XTR",
        prices=[LabeledPrice(label=titles[package], amount=price)],
        provider_token="",
    )
    await callback.answer()


@router.callback_query(F.data == "paid_ads_groups")
async def paid_ads_groups(callback: CallbackQuery, state: FSMContext, db_session, **kwargs):
    await callback.message.answer(PLACEMENT_DESCRIPTIONS["groups"])
    await _begin_broadcast_checkout(callback, "groups", state, db_session)


@router.callback_query(F.data == "paid_ads_dm")
async def paid_ads_dm(callback: CallbackQuery, state: FSMContext, db_session, **kwargs):
    await callback.message.answer(PLACEMENT_DESCRIPTIONS["dm"])
    await _begin_broadcast_checkout(callback, "dm", state, db_session)


@router.callback_query(F.data == "paid_ads_combo")
async def paid_ads_combo(callback: CallbackQuery, state: FSMContext, db_session, **kwargs):
    await callback.message.answer(PLACEMENT_DESCRIPTIONS["combo"])
    await _begin_broadcast_checkout(callback, "combo", state, db_session)


async def _ask_sponsor_submission(message: Message, state: FSMContext, *, owner_free: bool):
    await state.set_state(PaidAdStates.waiting_sponsor_submission)
    await state.update_data(owner_free=owner_free)
    await message.answer(
        "📌 Send your sponsor button in this format:\n"
        "<code>Button Title | https://t.me/your_channel</code>\n\n"
        "The button will be active for 7 days after owner approval. Send /cancel to stop.",
        parse_mode="HTML",
    )


@router.callback_query(F.data == "paid_ads_pinned")
async def paid_ads_pinned(callback: CallbackQuery, state: FSMContext, db_session, **kwargs):
    await callback.message.answer(PLACEMENT_DESCRIPTIONS["pinned"])
    if is_paid_ads_owner(callback.from_user.id):
        await _ask_sponsor_submission(callback.message, state, owner_free=True)
        await callback.answer("Owner bypass: no payment required.")
        return
    users, groups = await live_ad_stats(db_session)
    price = calculate_prices(users, groups)["pinned_price"]
    payload = f"ad_pinned_{callback.from_user.id}_{price}_{secrets.token_hex(5)}"
    await callback.bot.send_invoice(
        chat_id=callback.from_user.id,
        title="7-Day Start Bot Sponsor Button",
        description="Your approved sponsor link will appear in ALEXA's start menu for 7 days.",
        payload=payload,
        currency="XTR",
        prices=[LabeledPrice(label="7-Day Sponsor Button", amount=price)],
        provider_token="",
    )
    await callback.answer()


@router.callback_query(F.data == "paid_ads_welcome")
async def paid_ads_welcome(callback: CallbackQuery, state: FSMContext, db_session, **kwargs):
    await callback.message.answer(PLACEMENT_DESCRIPTIONS["welcome"])
    if is_paid_ads_owner(callback.from_user.id):
        from bot.handlers.welcome_sponsor import WelcomeSponsorStates
        await state.set_state(WelcomeSponsorStates.waiting_owner_set)
        await callback.message.answer(
            "Send: <code>Button Title | https://example.com/link | 7 | @ClientUsername</code>",
            parse_mode="HTML",
        )
        await callback.answer("Owner setup started.")
        return
    users, groups = await live_ad_stats(db_session)
    price = calculate_prices(users, groups)["welcome_price"]
    payload = f"ad_welcome_{callback.from_user.id}_{price}_{secrets.token_hex(5)}"
    await callback.bot.send_invoice(
        chat_id=callback.from_user.id,
        title="7-Day Welcome Sponsor Ad",
        description="Your clickable sponsor button appears under new-member welcome messages in groups where Alexa is active.",
        payload=payload,
        currency="XTR",
        prices=[LabeledPrice(label="7-Day Welcome Sponsor Ad", amount=price)],
        provider_token="",
    )
    await callback.answer()


@router.pre_checkout_query(F.invoice_payload.startswith("ad_"))
async def paid_ads_pre_checkout(query: PreCheckoutQuery):
    parts = (query.invoice_payload or "").split("_")
    valid = (
        len(parts) == 5 and parts[0] == "ad"
        and parts[1] in {"pinned", "groups", "dm", "combo", "welcome"}
        and parts[2].isdigit() and int(parts[2]) == query.from_user.id
        and parts[3].isdigit() and query.currency == "XTR"
        and query.total_amount == int(parts[3])
    )
    await query.answer(ok=valid, error_message=None if valid else "This Stars invoice is invalid or no longer matches its price.")


@router.message(F.successful_payment.invoice_payload.startswith("ad_"))
async def paid_ads_payment_success(message: Message, state: FSMContext, **kwargs):
    payment = message.successful_payment
    parts = (payment.invoice_payload or "").split("_")
    if not (
        len(parts) == 5 and parts[0] == "ad"
        and parts[1] in {"pinned", "groups", "dm", "combo"}
        and parts[2].isdigit() and int(parts[2]) == message.from_user.id
        and parts[3].isdigit() and payment.currency == "XTR"
        and payment.total_amount == int(parts[3])
    ):
        await message.answer("Payment details could not be verified. Please contact the owner.")
        return
    if parts[1] == "welcome":
        from bot.handlers.welcome_sponsor import WelcomeSponsorStates
        await state.set_state(WelcomeSponsorStates.waiting_paid_submission)
        await state.update_data(welcome_ad_charge_id=payment.telegram_payment_charge_id)
        await message.answer(
            "Payment confirmed. Send: <code>Button Title | https://example.com/link | 7 | @ClientUsername</code>\n"
            "Your 7-day Welcome Sponsor Ad will go live after owner approval. Send /cancel to stop.",
            parse_mode="HTML",
        )
    elif parts[1] == "pinned":
        await state.update_data(payment_charge_id=payment.telegram_payment_charge_id)
        await _ask_sponsor_submission(message, state, owner_free=False)
    else:
        await _ask_broadcast_content(
            message, state, parts[1], owner_free=False,
            payment_charge_id=payment.telegram_payment_charge_id,
        )


@router.message(PaidAdStates.waiting_broadcast_content)
async def paid_ads_submit_broadcast(message: Message, state: FSMContext, db_session, **kwargs):
    if message.chat.type != "private" or not message.from_user:
        return
    if (message.text or "").strip().lower() == "/cancel":
        await state.clear()
        await message.answer("Broadcast submission cancelled.")
        return
    if not any(getattr(message, field, None) for field in ("text", "caption", "photo", "video", "document", "animation", "audio", "voice", "sticker", "video_note")):
        await message.answer("Please send an ad message with text or media, optionally including a link.")
        return
    data = await state.get_data()
    charge_id = data.get("broadcast_payment_charge_id")
    if charge_id:
        duplicate = await db_session.scalar(
            select(PaidBroadcastCampaign).where(PaidBroadcastCampaign.payment_charge_id == charge_id)
        )
        if duplicate:
            await state.clear()
            await message.answer("This Stars payment has already been submitted.")
            return
    preview = await message.bot.copy_message(
        chat_id=settings.effective_owner_id,
        from_chat_id=message.chat.id,
        message_id=message.message_id,
    )
    campaign = PaidBroadcastCampaign(
        advertiser_id=message.from_user.id,
        owner_id=settings.effective_owner_id,
        package=data["broadcast_package"],
        # Queue from the owner's retained preview copy so deleting the
        # advertiser's original message cannot break a scheduled campaign.
        source_chat_id=settings.effective_owner_id,
        source_message_id=preview.message_id,
        payment_charge_id=charge_id,
        status="pending",
    )
    db_session.add(campaign)
    await db_session.commit()
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Approve & Run", callback_data=f"paid_broadcast_approve:{campaign.id}"),
        InlineKeyboardButton(text="❌ Reject", callback_data=f"paid_broadcast_reject:{campaign.id}"),
    ]])
    await message.bot.edit_message_reply_markup(
        chat_id=settings.effective_owner_id,
        message_id=preview.message_id,
        reply_markup=markup,
    )
    await message.bot.send_message(
        settings.effective_owner_id,
        f"📢 <b>Paid broadcast awaiting approval</b>\n"
        f"Campaign: <code>#{campaign.id}</code> · Package: <b>{campaign.package.upper()}</b>\n"
        f"Advertiser: <code>{message.from_user.id}</code>\n"
        f"Payment: {'Owner free bypass' if data.get('owner_free') else 'Telegram Stars verified'}",
        parse_mode="HTML",
    )
    await state.clear()
    await message.answer("✅ Ad received. The owner will review the preview before any broadcast starts.")


async def _paid_broadcast_owner_action(callback: CallbackQuery, db_session, approve: bool):
    if not is_paid_ads_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        campaign_id = int(callback.data.rsplit(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Invalid campaign.", show_alert=True)
        return
    campaign = await db_session.get(PaidBroadcastCampaign, campaign_id)
    if campaign is None or campaign.status != "pending":
        await callback.answer("This campaign was already processed.", show_alert=True)
        return
    if not approve:
        campaign.status = "rejected"
        await db_session.commit()
        try:
            await callback.bot.send_message(campaign.advertiser_id, "❌ Your paid broadcast was rejected by the owner. No broadcast was started.")
        except Exception:
            pass
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.answer("Campaign rejected.")
        return

    # Preflight both queues before creating either job, so a Full Combo never
    # starts only one side because another campaign is already active.
    active_dm = await db_session.scalar(select(DMBroadcastJob.id).where(
        DMBroadcastJob.status.in_(("queued", "running", "paused"))
    ).limit(1))
    active_group = await db_session.scalar(select(GroupBroadcastJob.id).where(
        GroupBroadcastJob.status.in_(("queued", "running", "paused"))
    ).limit(1))
    wants_dm = campaign.package in {"dm", "combo"}
    wants_groups = campaign.package in {"groups", "combo"}
    if (wants_dm and active_dm is not None) or (wants_groups and active_group is not None):
        await callback.answer("A broadcast queue is busy. Please approve again after the active campaign finishes.", show_alert=True)
        return

    campaign.status = "running"
    campaign.approved_at = datetime.now(timezone.utc)
    try:
        if wants_groups:
            from bot.services.group_broadcast import enqueue_group_broadcast
            group_job_id, group_count = await enqueue_group_broadcast(
                db_session, campaign.id, campaign.owner_id,
                campaign.source_chat_id, campaign.source_message_id, commit=False,
            )
            campaign.group_job_id = group_job_id
        else:
            group_count = 0
        if wants_dm:
            from bot.services.dm_broadcast import enqueue_dm_broadcast
            dm_job_id, dm_count = await enqueue_dm_broadcast(
                db_session, campaign.owner_id,
                campaign.source_chat_id, campaign.source_message_id, commit=False,
            )
            campaign.dm_job_id = dm_job_id
        else:
            dm_count = 0
        await db_session.commit()
    except Exception as exc:
        # Both queue snapshots are staged in this transaction. Roll back the
        # entire Full Combo if either side cannot be created; never leave one
        # half running after an approval failure.
        await db_session.rollback()
        await callback.answer(f"Queue could not start: {str(exc)[:120]}", show_alert=True)
        return

    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer("Approved. Durable broadcast queues started.")
    try:
        await callback.bot.send_message(
            campaign.advertiser_id,
            f"✅ Your ad was approved and queued. Eligible groups: {group_count}; eligible DMs: {dm_count}. You'll receive a completion report when all selected queues finish.",
        )
    except Exception:
        pass


@router.callback_query(F.data.startswith("paid_broadcast_approve:"))
async def paid_broadcast_approve(callback: CallbackQuery, db_session, **kwargs):
    await _paid_broadcast_owner_action(callback, db_session, True)


@router.callback_query(F.data.startswith("paid_broadcast_reject:"))
async def paid_broadcast_reject(callback: CallbackQuery, db_session, **kwargs):
    await _paid_broadcast_owner_action(callback, db_session, False)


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
    charge_id = data.get("payment_charge_id")
    if charge_id:
        existing = await db_session.scalar(select(PaidAdSubmission).where(PaidAdSubmission.payment_charge_id == charge_id))
        if existing:
            await state.clear()
            await message.answer("This Stars payment has already been submitted.")
            return
    submission = PaidAdSubmission(user_id=message.from_user.id, title=title, url=url, status="pending", payment_charge_id=charge_id)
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
        f"📢 <b>New sponsor button submission</b>\n"
        f"User: <code>{message.from_user.id}</code>\n"
        f"Title: <b>{title}</b>\nURL: {url}\n"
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
    await callback.message.edit_text("\n".join(body), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))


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
        "Send: <code>Button Title | https://t.me/your_channel</code>\n"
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
