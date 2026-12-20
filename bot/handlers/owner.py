import asyncio
import random
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from aiogram import Router, F, Bot
from aiogram.types import CallbackQuery, Message, BotCommand, BotCommandScopeDefault, BotCommandScopeChat, ReplyParameters
from aiogram.exceptions import TelegramRetryAfter, TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, desc, delete
from sqlalchemy.exc import IntegrityError
from aiogram.utils.keyboard import InlineKeyboardBuilder
from bot.database.models import User, Group, GroupMember, GroupSettings, ActionLog, SecuritySettings, BioLinkProtectionSetting, BioLinkProtectionConfig, ScamReview, InboxMessage, GlobalSetting, GroupPromotionOptIn, Referral, AffiliateRequest
from bot.keyboards.main_menu import back_button_kb
from bot.config import settings
from bot.services.alexa_chat_switch import set_chat_enabled
from bot.services.economy_service import add_coins
from bot.services.group_registry import get_live_groups, paginate_groups, refresh_group_metadata
from bot.utils.helpers import format_number, format_money, parse_money
import structlog
from html import escape

logger = structlog.get_logger()
router = Router()

async def _owner_get_or_create(session: AsyncSession, model, *criteria, **defaults):
    """Race-safe creation of one-per-group owner-managed settings rows."""
    row = await session.scalar(select(model).where(*criteria))
    if row is not None:
        return row
    candidate = model(**defaults)
    try:
        async with session.begin_nested():
            session.add(candidate)
            await session.flush()
        return candidate
    except IntegrityError:
        row = await session.scalar(select(model).where(*criteria))
        if row is None:
            raise
        return row


_INBOX_TIMEZONE = ZoneInfo("Asia/Kolkata")


def _format_inbox_timestamp(value) -> str:
    if value is None:
        return "time unknown"
    # Database timestamps are stored as UTC; handle both naive and aware values.
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(_INBOX_TIMEZONE).strftime("%d %b %Y, %H:%M")

_maintenance_mode = False
_ai_chat_enabled = True


def _ai_chat_button_text() -> str:
    return "🔴 AI Chat ON · Tap to turn OFF" if _ai_chat_enabled else "🟢 AI Chat OFF · Tap to turn ON"


def _ai_chat_callback_data() -> str:
    return "owner:chat:off" if _ai_chat_enabled else "owner:chat:on"


def _maintenance_button_text() -> str:
    return (
        "🔴 Maintenance ON · Tap to turn OFF"
        if _maintenance_mode
        else "🟢 Maintenance OFF · Tap to turn ON"
    )


def _maintenance_callback_data() -> str:
    return "owner:maintenance:off" if _maintenance_mode else "owner:maintenance:on"


def _maintenance_control_kb(enabled: bool):
    builder = InlineKeyboardBuilder()
    builder.button(
        text="🟢 Turn Maintenance OFF" if enabled else "🔴 Turn Maintenance ON",
        callback_data="owner:maintenance:off" if enabled else "owner:maintenance:on",
    )
    builder.button(text="◀️ Owner Panel", callback_data="owner:menu")
    builder.adjust(1)
    return builder.as_markup()


_PROCESS_STARTED = time.monotonic()


def _migrated_supergroup_id(error: Exception) -> int | None:
    """Extract Telegram's replacement chat ID from a group-migration error."""
    import re

    match = re.search(
        r"(?:migrated to a supergroup with id|upgraded to a supergroup with id)\s+(-?\d+)",
        str(error),
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    try:
        migrated_id = int(match.group(1))
    except (TypeError, ValueError):
        return None
    return migrated_id if migrated_id < 0 else None


def _unique_group_broadcast_targets(groups):
    """Collapse old/new registry rows that resolve to the same Telegram chat."""
    unique_targets = {}
    for group in groups:
        target_id = int(group.telegram_chat_id or group.id)
        if target_id not in unique_targets or group.telegram_chat_id:
            unique_targets[target_id] = group
    return list(unique_targets.items())


def _telegram_bot_is_present(member) -> bool:
    """Return True only for Telegram statuses that prove the bot is in the chat."""
    raw_status = getattr(member, "status", "")
    status = str(getattr(raw_status, "value", raw_status))
    if status in {"left", "kicked"}:
        return False
    if status == "restricted":
        return getattr(member, "is_member", True) is not False
    return status in {"member", "administrator", "creator"}


def _promotion_chat_is_gone(error: Exception) -> bool:
    """Identify errors that prove this stored group is no longer reachable."""
    text = str(error).lower()
    return any(
        marker in text
        for marker in (
            "bot was kicked",
            "bot is not a member",
            "chat not found",
            "group is deactivated",
            "chat was deactivated",
        )
    )


async def _verified_group_promotion_targets(bot: Bot, groups, session: AsyncSession):
    """Verify bot membership, retaining active DB targets on transient Telegram lookup errors."""
    semaphore = asyncio.Semaphore(4)
    unavailable = []
    verified = []
    unverified = []

    async def get_member(chat_id: int):
        try:
            return await bot.get_chat_member(chat_id, bot.id)
        except TelegramRetryAfter as exc:
            await asyncio.sleep(max(1, int(exc.retry_after)) + 1)
            return await bot.get_chat_member(chat_id, bot.id)

    async def verify(group):
        async with semaphore:
            target_id = int(group.telegram_chat_id or group.id)
            try:
                member = await get_member(target_id)
            except TelegramBadRequest as exc:
                migrated_id = _migrated_supergroup_id(exc)
                if migrated_id and migrated_id != target_id:
                    group.telegram_chat_id = migrated_id
                    target_id = migrated_id
                    try:
                        member = await get_member(target_id)
                    except Exception as retry_exc:
                        if _promotion_chat_is_gone(retry_exc):
                            group.is_active = False
                            unavailable.append((group.title or str(group.id), str(retry_exc)[:180]))
                        else:
                            unverified.append(group)
                        return
                elif "chat not found" in str(exc).lower() and group.username:
                    try:
                        chat = await bot.get_chat(f"@{group.username}")
                        target_id = int(chat.id)
                        group.telegram_chat_id = target_id if target_id != int(group.id) else None
                        member = await get_member(target_id)
                    except Exception as lookup_exc:
                        if _promotion_chat_is_gone(lookup_exc):
                            group.is_active = False
                            unavailable.append((group.title or str(group.id), str(lookup_exc)[:180]))
                        else:
                            unverified.append(group)
                        return
                elif _promotion_chat_is_gone(exc):
                    group.is_active = False
                    unavailable.append((group.title or str(group.id), str(exc)[:180]))
                    return
                else:
                    # Errors such as CHAT_RESTRICTED are not proof that Alexa left.
                    unverified.append(group)
                    return
            except TelegramForbiddenError as exc:
                if _promotion_chat_is_gone(exc):
                    group.is_active = False
                    unavailable.append((group.title or str(group.id), str(exc)[:180]))
                else:
                    unverified.append(group)
                return
            except Exception:
                # Network/server errors must not hide a DB-registered group from this send.
                unverified.append(group)
                return

            if not _telegram_bot_is_present(member):
                group.is_active = False
                unavailable.append((group.title or str(group.id), "Alexa is no longer a member of this group."))
                return
            verified.append(group)

    await asyncio.gather(*(verify(group) for group in groups))
    # Persist migrated IDs and confirmed departures without deleting group data.
    await session.commit()
    candidates = _unique_group_broadcast_targets(verified + unverified)
    confirmed_ids = {int(group.telegram_chat_id or group.id) for group in verified}
    deferred_ids = {int(group.telegram_chat_id or group.id) for group in unverified} - confirmed_ids
    return candidates, unavailable, len(deferred_ids)

async def _copy_owner_promotion_message(message: Message, bot: Bot, chat_id: int):
    """Copy an owner message; fall back to resending its payload when copyMessage is refused."""
    try:
        return await message.copy_to(chat_id=chat_id)
    except TelegramBadRequest as exc:
        if "message can't be copied" not in str(exc).lower():
            raise

        markup = getattr(message, "reply_markup", None)
        if message.text is not None:
            return await bot.send_message(
                chat_id=chat_id,
                text=message.text,
                entities=message.entities,
                parse_mode=None,
                reply_markup=markup,
            )

        caption = message.caption
        caption_entities = message.caption_entities
        common = {
            "chat_id": chat_id,
            "caption": caption,
            "caption_entities": caption_entities,
            "parse_mode": None,
            "reply_markup": markup,
        }
        if message.photo:
            return await bot.send_photo(photo=message.photo[-1].file_id, **common)
        for attr, method in (
            ("video", "send_video"),
            ("animation", "send_animation"),
            ("document", "send_document"),
            ("audio", "send_audio"),
            ("voice", "send_voice"),
        ):
            media = getattr(message, attr, None)
            if media:
                return await getattr(bot, method)(**{attr: media.file_id}, **common)
        if message.sticker:
            return await bot.send_sticker(
                chat_id=chat_id, sticker=message.sticker.file_id, reply_markup=markup
            )
        if message.video_note:
            return await bot.send_video_note(
                chat_id=chat_id, video_note=message.video_note.file_id, reply_markup=markup
            )
        if message.contact:
            return await bot.send_contact(
                chat_id=chat_id, phone_number=message.contact.phone_number,
                first_name=message.contact.first_name,
                last_name=message.contact.last_name,
                reply_markup=markup,
            )
        if message.location:
            return await bot.send_location(
                chat_id=chat_id, latitude=message.location.latitude,
                longitude=message.location.longitude, reply_markup=markup,
            )
        if message.venue:
            return await bot.send_venue(
                chat_id=chat_id, latitude=message.venue.location.latitude,
                longitude=message.venue.location.longitude,
                title=message.venue.title, address=message.venue.address,
                reply_markup=markup,
            )
        raise


class OwnerStates(StatesGroup):
    waiting_broadcast = State()
    waiting_group_promotion = State()
    waiting_unban_user_id = State()
    waiting_unmute_user_id = State()
    waiting_purge_range = State()
    waiting_inbox_reply = State()
    waiting_inbox_direct = State()
    waiting_owner_coin_amount = State()


def is_owner(user_id: int) -> bool:
    return bool(settings.effective_owner_id) and user_id == settings.effective_owner_id


def owner_kb(_=None) -> object:
    """Build the complete native Telegram Owner Panel; no web Mini App launcher."""
    builder = InlineKeyboardBuilder()
    builder.button(text="📊 Statistics", callback_data="owner:stats")
    builder.button(text="🩺 Bot Health", callback_data="owner:health")
    builder.button(text="👥 Groups", callback_data="owner:groups")
    builder.button(text="📈 Group Activities", callback_data="owner:activities")
    builder.button(text="🔗 Group Links", callback_data="owner:links")
    builder.button(text="➕ Add Alexa to Groups", callback_data="owner:addgroups")
    builder.button(text="👤 Active DM Users", callback_data="owner:users")
    builder.button(text="📩 User Messages / Inbox", callback_data="owner:inbox")
    builder.button(text="📨 DM Broadcast", callback_data="owner:broadcast")
    builder.button(text="👑 GLOBAL PROMOTION — ALL GROUPS", callback_data="owner:promotion")
    builder.button(text="🚀 Free Group Promotion Requests", callback_data="owner:promo_requests")
    builder.button(text="✉️ Message Selected Groups", callback_data="owner:group_message")
    builder.button(text="🎁 Referrals / Stars", callback_data="owner:referrals")
    builder.button(text="🧠 Global AI Control", callback_data="owner:ai")
    builder.button(text=_ai_chat_button_text(), callback_data=_ai_chat_callback_data())
    builder.button(text="🌐 Global Controls", callback_data="owner:global_controls")
    builder.button(text="🚨 Emergency Controls", callback_data="owner:emergency")
    builder.button(text="🔨 Ban All", callback_data="owner:banall")
    builder.button(text=_maintenance_button_text(), callback_data="owner:maintenance")
    builder.button(text="⚙️ Owner Settings", callback_data="owner:settings")
    builder.adjust(2, 2, 2, 2, 2, 2, 2, 2, 2, 2)
    return builder.as_markup()

# NOTE: this function is intentionally called only by the bot owner.
async def _active_groups(session: AsyncSession):
    """Use the shared live-group registry for every owner control."""
    return await get_live_groups(session)




_GROUP_REGISTRY_PAGE_SIZE = 8


def _owner_group_page_kb(groups, action: str, page: int, page_count: int):
    builder = InlineKeyboardBuilder()
    for group in groups:
        title = (group.title or str(group.id)).replace("\\n", " ")[:42]
        builder.button(text=f"👥 {title}", callback_data=f"owner:{action}:{group.id}")
    if page > 0:
        if action == "activity":
            builder.button(text="⬅️ Previous", callback_data=f"owner:activities:page:{page - 1}")
        else:
            builder.button(text="⬅️ Previous", callback_data=f"owner:links:page:{page - 1}")
    if page + 1 < page_count:
        if action == "activity":
            builder.button(text="Next ➡️", callback_data=f"owner:activities:page:{page + 1}")
        else:
            builder.button(text="Next ➡️", callback_data=f"owner:links:page:{page + 1}")
    builder.button(text="◀️ Owner Panel", callback_data="owner:menu")
    builder.adjust(1)
    return builder.as_markup()


async def _show_owner_group_registry_page(callback: CallbackQuery, db_session: AsyncSession, action: str, page: int = 0):
    groups = await get_live_groups(db_session, callback.bot)
    label = "Group Activities" if action == "activity" else "Group Links"
    if not groups:
        await callback.message.edit_text(
            f"📭 <b>{label}</b>\n\nNo live groups are currently available.",
            parse_mode="HTML",
            reply_markup=back_button_kb(None, "owner:menu"),
        )
        return
    visible, page, page_count = paginate_groups(groups, page, _GROUP_REGISTRY_PAGE_SIZE)
    await callback.message.edit_text(
        f"📈 <b>{label}</b>\n\nLive groups: <b>{len(groups)}</b>\n"
        f"Page: <b>{page + 1}/{page_count}</b>\n\nSelect a group below.",
        parse_mode="HTML",
        reply_markup=_owner_group_page_kb(visible, action, page, page_count),
    )


def _group_list_kb(groups, action: str, page: int = 0, page_count: int = 1):
    builder = InlineKeyboardBuilder()
    for group in groups:
        builder.button(text=f"👥 {(group.title or str(group.id))[:48]}", callback_data=f"owner:{action}:{group.id}")
    if page > 0:
        builder.button(text="⬅️ Previous", callback_data=f"owner:{action}:page:{page - 1}")
    if page + 1 < page_count:
        builder.button(text="Next ➡️", callback_data=f"owner:{action}:page:{page + 1}")
    builder.button(text="◀️ Back to Owner Panel", callback_data="owner:menu")
    builder.adjust(1)
    return builder.as_markup()


async def _show_owner_group_list_page(callback: CallbackQuery, session: AsyncSession, action: str, page: int = 0):
    groups = await _active_groups(session)
    visible, page, page_count = paginate_groups(groups, page, _GROUP_REGISTRY_PAGE_SIZE)
    labels = {"group": "Active Groups", "banall": "BAN ALL"}
    label = labels.get(action, "Active Groups")
    if action == "emergency":
        markup = await _emergency_groups_kb(visible, session, page, page_count)
    else:
        markup = _group_list_kb(visible, action, page, page_count)
    await callback.message.edit_text(
        f"📋 <b>{label}</b>\n\nRegistered active groups: <b>{len(groups)}</b>\nPage: <b>{page + 1}/{page_count}</b>\n\nSelect a group below.",
        parse_mode="HTML",
        reply_markup=markup,
    )


async def _emergency_groups_kb(groups, session: AsyncSession, page: int = 0, page_count: int = 1):
    builder = InlineKeyboardBuilder()
    for group in groups:
        security = await session.scalar(
            select(SecuritySettings).where(SecuritySettings.group_id == group.id)
        )
        enabled = bool(security and security.emergency_mode)
        status = "🔴 LOCKDOWN ON" if enabled else "🟢 LOCKDOWN OFF"
        builder.button(
            text=f"{status} · {(group.title or str(group.id))[:30]}",
            callback_data=f"owner:emergency:{group.id}",
        )
    if page > 0:
        builder.button(text="⬅️ Previous", callback_data=f"owner:emergency:page:{page - 1}")
    if page + 1 < page_count:
        builder.button(text="Next ➡️", callback_data=f"owner:emergency:page:{page + 1}")
    builder.button(text="◀️ Back to Owner Panel", callback_data="owner:menu")
    builder.adjust(1)
    return builder.as_markup()


def _emergency_detail_kb(group_id: int, enabled: bool):
    builder = InlineKeyboardBuilder()
    builder.button(
        text="🔓 Disable Lockdown" if enabled else "🚨 Activate Lockdown",
        callback_data=f"owner:emergency:{group_id}",
    )
    builder.button(text="🔄 Refresh Group Status", callback_data=f"owner:emergency_view:{group_id}")
    builder.button(text="📋 All Groups", callback_data="owner:emergency")
    builder.button(text="👑 Owner Panel", callback_data="owner:menu")
    builder.adjust(1, 1, 2)
    return builder.as_markup()


def _group_detail_kb(group_id: int):
    builder = InlineKeyboardBuilder()
    builder.button(text="🛡️ Security Settings", callback_data=f"owner:security:{group_id}")
    builder.button(text="🔒 Content Locks", callback_data=f"owner:locks:{group_id}")
    builder.button(text="🔎 Bio+Channel Analyser", callback_data=f"owner:biolink:{group_id}")
    builder.button(text="🚨 Emergency Lockdown", callback_data=f"owner:emergency_view:{group_id}")
    builder.button(text="📈 Activity", callback_data=f"owner:activity:{group_id}")
    builder.button(text="🔗 Group Link", callback_data=f"owner:link:{group_id}")
    builder.button(text="🧹 Purge Messages", callback_data=f"owner:purge:{group_id}")
    builder.button(text="🔕 Join/Leave/Ban Messages: Toggle", callback_data=f"owner:silent_service:{group_id}")
    builder.button(text="🔓 Unban Member", callback_data=f"owner:banlist:{group_id}")
    builder.button(text="🆔 Unban by User ID", callback_data=f"owner:unbanid:{group_id}")
    builder.button(text="🔇 Unmute by User ID", callback_data=f"owner:unmuteid:{group_id}")
    builder.button(text="🔨 Ban All", callback_data=f"owner:banall:{group_id}")
    builder.button(text="🚪 Remove Alexa from Group", callback_data=f"owner:leave_group:{group_id}")
    builder.button(text="🔄 Refresh", callback_data=f"owner:group:{group_id}")
    builder.button(text="◀️ Groups", callback_data="owner:groups")
    builder.adjust(1, 1, 1, 1, 2, 2, 1, 1, 2)
    return builder.as_markup()


async def _render_group(callback: CallbackQuery, session: AsyncSession, group_id: int):
    group = await session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active/registered.", show_alert=True)
        return
    count = await session.scalar(
        select(func.count()).select_from(GroupMember).where(GroupMember.group_id == group_id)
    )
    action_count = await session.scalar(
        select(func.count()).select_from(ActionLog).where(ActionLog.group_id == group_id)
    )
    recent_logs = (await session.scalars(
        select(ActionLog).where(ActionLog.group_id == group_id)
        .order_by(desc(ActionLog.created_at)).limit(3)
    )).all()
    recent_activity = "\n".join(
        f"• {escape(log.action)} — {escape(log.created_at.strftime('%m-%d %H:%M') if log.created_at else 'time unknown')}"
        for log in recent_logs
    ) or "• No activity logs yet."
    link = f"https://t.me/{group.username.lstrip('@')}" if group.username else (group.invite_link or "")
    permissions = []
    try:
        me = await callback.bot.get_chat_member(group_id, callback.bot.id)
        status = str(getattr(me.status, "value", me.status))
        if status == "creator":
            permissions = ["Group creator"]
        elif status == "administrator":
            checks = [
                ("Delete messages", "can_delete_messages"), ("Restrict members", "can_restrict_members"),
                ("Invite users", "can_invite_users"), ("Pin messages", "can_pin_messages"),
                ("Change group info", "can_change_info"), ("Promote admins", "can_promote_members"),
                ("Manage topics", "can_manage_topics"), ("Manage video chats", "can_manage_video_chats"),
            ]
            permissions = [label for label, attr in checks if getattr(me, attr, False)]
            if not link and getattr(me, "can_invite_users", False):
                try:
                    invite = await callback.bot.create_chat_invite_link(group_id, name="ALEXA Owner Panel")
                    link = invite.invite_link
                    group.invite_link = link
                except Exception:
                    pass
        else:
            permissions = ["Not an administrator"]
    except Exception as exc:
        logger.warning("Could not fetch bot group permissions", group_id=group_id, error=str(exc))
        permissions = ["Could not fetch permissions"]
    if not link:
        link = "Private link unavailable (grant Invite Users permission)"
    safe_link = escape(link)
    safe_title = escape(group.title or "Untitled")
    title_html = f'<a href="{safe_link}"><b>{safe_title}</b></a>' if link.startswith("https://") else f"<b>{safe_title}</b>"
    text = (
        f"👥 {title_html}\n\n"
        f"🆔 <code>{group.id}</code>\n"
        f"📌 Type: <code>{escape(group.type)}</code>\n"
        f"👤 Tracked members: <b>{format_number(count or 0)}</b>\n"
        f"📝 Logged activities: <b>{format_number(action_count or 0)}</b>\n"
        f"📈 <b>Recent activity</b>\n{recent_activity}\n"
        f"🤖 ALEXA status: <b>ACTIVE</b>\n"
        f"🔗 Group link: {safe_link}\n\n"
        f"🛡️ <b>ALEXA permissions</b>\n" + ("\n".join(f"• {escape(item)}" for item in permissions) if permissions else "• None reported")
    )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=_group_detail_kb(group_id), disable_web_page_preview=True)


@router.message(Command("owner"))
async def owner_panel(message: Message, _: callable, **kwargs):
    if not is_owner(message.from_user.id) or message.chat.type != "private":
        # Never post the owner panel into a group, even if the owner invokes it there.
        return
    await message.answer(
        "💠 <b>ALEXA VIP OWNER</b>\n\n"
        "👑 Owner access verified. Your normal Telegram Owner Panel is ready below.",
        reply_markup=owner_kb(),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "owner:settings")
async def owner_settings(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    user_count = await db_session.scalar(select(func.count()).select_from(User).where(User.dm_started.is_(True), User.is_banned.is_(False)))
    group_count = await db_session.scalar(
        select(func.count()).select_from(Group).where(Group.is_active.is_(True))
    )
    builder = InlineKeyboardBuilder()
    builder.button(text=_maintenance_button_text(), callback_data=_maintenance_callback_data())
    builder.button(text="🚨 Emergency Controls", callback_data="owner:emergency")
    builder.button(text="👑 GLOBAL PROMOTION — ALL GROUPS", callback_data="owner:promotion")
    builder.button(text="🚀 Free Group Promotion Requests", callback_data="owner:promo_requests")
    builder.button(text="👥 Groups • Activity • Links • Permissions", callback_data="owner:groups")
    builder.button(text="💰 Add £ to My Account", callback_data="owner:addcoins")
    builder.button(text="◀️ Owner Panel", callback_data="owner:menu")
    builder.adjust(1, 2, 1, 1)
    await callback.message.edit_text(
        "⚙️ <b>ALEXA OWNER SETTINGS</b>\n\n"
        f"Maintenance: <b>{'ON' if _maintenance_mode else 'OFF'}</b>\n"
        f"DM starters: <b>{format_number(user_count or 0)}</b>\n"
        f"Active groups: <b>{format_number(group_count or 0)}</b>\n\n"
        "Choose a control below. These controls are restricted to the configured bot owner.",
        parse_mode="HTML", reply_markup=builder.as_markup()
    )
    await callback.answer()


@router.callback_query(F.data == "owner:addcoins")
async def owner_add_coins_start(callback: CallbackQuery, state: FSMContext, **kwargs):
    if not is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    await state.set_state(OwnerStates.waiting_owner_coin_amount)
    await callback.message.answer("Send the GBP amount to add (e.g. 1.25).")
    await callback.answer()


@router.message(OwnerStates.waiting_owner_coin_amount, F.text & ~F.text.startswith('/'))
async def owner_add_coins_apply(message: Message, db_session: AsyncSession, state: FSMContext, **kwargs):
    if not is_owner(message.from_user.id) or message.chat.type != "private":
        await state.clear()
        return
    try:
        amount = parse_money(message.text or "")
        if amount is None:
            raise ValueError
    except (TypeError, ValueError):
        await state.clear()
        return
    owner_user = await db_session.scalar(select(User).where((User.telegram_id == message.from_user.id) | (User.id == message.from_user.id)))
    if owner_user is None:
        await state.clear()
        return
    balance = await add_coins(db_session, owner_user.id, amount, "owner_credit", "Owner-added £")
    await db_session.commit()
    await state.clear()
    await message.reply(f"✅ Added {format_money(amount)} to your account. Balance: {format_money(balance)}.")


@router.callback_query(F.data == "owner:chat")
@router.callback_query(F.data.startswith("owner:chat:"))
async def toggle_owner_ai_chat(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    global _ai_chat_enabled
    if not is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return

    row = await db_session.get(GlobalSetting, "owner_ai_chat_enabled")
    current = bool(row is None or row.value != "0")
    if callback.data == "owner:chat:on":
        enabled = True
    elif callback.data == "owner:chat:off":
        enabled = False
    else:
        enabled = not current

    if row is None:
        row = await _owner_get_or_create(
            db_session, GlobalSetting, GlobalSetting.key == "owner_ai_chat_enabled",
            key="owner_ai_chat_enabled", value="1" if enabled else "0",
        )
    else:
        row.value = "1" if enabled else "0"
    await db_session.commit()
    _ai_chat_enabled = enabled
    set_chat_enabled(enabled)

    builder = InlineKeyboardBuilder()
    builder.button(
        text="🟢 Turn AI Chat ON" if not enabled else "🔴 Turn AI Chat OFF",
        callback_data="owner:chat:on" if not enabled else "owner:chat:off",
    )
    builder.button(text="◀️ Owner Panel", callback_data="owner:menu")
    builder.adjust(1)
    await callback.message.edit_text(
        "💬 <b>ALEXA AI CHAT CONTROL</b>\n\n"
        f"Status: <b>{'🟢 ON' if enabled else '🔴 OFF'}</b>\n\n"
        + ("Alexa AI chat replies are enabled." if enabled else "Alexa AI chat replies are paused. Moderation, admin commands, games, and all other bot features remain active."),
        parse_mode="HTML", reply_markup=builder.as_markup(),
    )
    await callback.answer("AI Chat ON" if enabled else "AI Chat OFF")


@router.callback_query(F.data == "owner:health")
async def owner_health(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    db_status = "🟢 Connected"
    try:
        await db_session.execute(select(1))
        active_groups = await db_session.scalar(
            select(func.count()).select_from(Group).where(Group.is_active.is_(True))
        )
        dm_users = await db_session.scalar(
            select(func.count()).select_from(User).where(User.dm_started.is_(True))
        )
        pending_reviews = await db_session.scalar(
            select(func.count()).select_from(ScamReview).where(ScamReview.status == "pending")
        )
    except Exception as exc:
        await db_session.rollback()
        db_status = "🔴 Check failed"
        active_groups = dm_users = pending_reviews = 0
        logger.warning("Owner health database check failed", error=str(exc))
    uptime_seconds = max(0, int(time.monotonic() - _PROCESS_STARTED))
    hours, remainder = divmod(uptime_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    uptime = f"{hours}h {minutes}m {seconds}s"
    text = (
        "🩺 <b>ALEXA BOT HEALTH MONITOR</b>\n\n"
        "🟢 Process: <b>Running</b>\n"
        f"🗄️ Database: <b>{db_status}</b>\n"
        f"⏱️ Process uptime: <code>{uptime}</code>\n"
        f"👥 Active groups: <b>{format_number(active_groups or 0)}</b>\n"
        f"👤 DM starters: <b>{format_number(dm_users or 0)}</b>\n"
        f"🛡️ Pending scam reviews: <b>{format_number(pending_reviews or 0)}</b>\n\n"
        "This is a live snapshot, not a guarantee of uninterrupted hosting. "
        "The external /health endpoint remains available when the host keeps the process awake."
    )
    builder = InlineKeyboardBuilder()
    builder.button(text="🔄 Refresh", callback_data="owner:health")
    builder.button(text="◀️ Owner Panel", callback_data="owner:menu")
    builder.adjust(2)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=builder.as_markup())
    await callback.answer()


@router.callback_query(F.data == "owner:stats")
async def owner_stats(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    user_count = await db_session.scalar(select(func.count()).select_from(User).where(User.dm_started.is_(True), User.is_banned.is_(False)))
    group_count = await db_session.scalar(
        select(func.count()).select_from(Group).where(Group.is_active.is_(True))
    )
    member_count = await db_session.scalar(select(func.count()).select_from(GroupMember))
    text = (
        "📊 <b>ALEXA Global Statistics</b>\n\n"
        f"👤 DM starters: <b>{format_number(user_count or 0)}</b>\n"
        f"👥 Active groups: <b>{format_number(group_count or 0)}</b>\n"
        f"🗃️ Tracked group memberships: <b>{format_number(member_count or 0)}</b>\n"
        f"🔧 Maintenance: <b>{'ON' if _maintenance_mode else 'OFF'}</b>"
    )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=back_button_kb(_, "owner:menu"))
    await callback.answer()


@router.callback_query(F.data == "owner:groups")
async def owner_groups(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    await _show_owner_group_list_page(callback, db_session, "group")
    await callback.answer()


@router.callback_query(F.data.startswith("owner:groups:page:"))
@router.callback_query(F.data.startswith("owner:group:page:"))
async def owner_groups_page(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        page = int(callback.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        await callback.answer("Invalid page.", show_alert=True)
        return
    await _show_owner_group_list_page(callback, db_session, "group", page)
    await callback.answer()


@router.callback_query(F.data.startswith("owner:leave_group:"))
async def owner_leave_group_prompt(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        group_id = int(callback.data.rsplit(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Invalid group.", show_alert=True)
        return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active/registered.", show_alert=True)
        return
    builder = InlineKeyboardBuilder()
    builder.button(text="🚪 Yes, make Alexa leave", callback_data=f"owner:leave_confirm:{group_id}")
    builder.button(text="❌ Cancel", callback_data=f"owner:group:{group_id}")
    builder.adjust(1, 1)
    await callback.message.edit_text(
        "⚠️ <b>REMOVE ALEXA FROM GROUP?</b>\n\n"
        f"Group: <b>{escape(group.title or 'Untitled')}</b>\n"
        f"Group ID: <code>{group.id}</code>\n\n"
        "Alexa will leave this group. Its active status will be removed from the Owner Panel list. "
        "You can add Alexa back to the group later.",
        parse_mode="HTML",
        reply_markup=builder.as_markup(),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("owner:leave_confirm:"))
async def owner_leave_group_confirm(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        group_id = int(callback.data.rsplit(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Invalid group.", show_alert=True)
        return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active/registered.", show_alert=True)
        return
    group_title = group.title or str(group.id)
    try:
        await callback.bot.leave_chat(chat_id=group_id)
    except Exception as exc:
        logger.warning("Owner requested bot leave but Telegram rejected it", group_id=group_id, error=str(exc))
        await callback.answer("Alexa could not leave. Check bot membership and try again.", show_alert=True)
        return
    group.is_active = False
    try:
        await db_session.commit()
    except Exception as exc:
        await db_session.rollback()
        logger.error("Alexa left group but database status update failed", group_id=group_id, error=str(exc))
        await callback.message.edit_text(
            f"⚠️ Alexa left <b>{escape(group_title)}</b>, but the active-group record could not be updated. "
            "Refresh the group list and check the database.",
            parse_mode="HTML",
            reply_markup=back_button_kb(None, "owner:groups"),
        )
        await callback.answer("Alexa left; database update needs checking.", show_alert=True)
        return
    await callback.message.edit_text(
        f"✅ <b>Alexa has left the group</b>\n\n"
        f"Group: <b>{escape(group_title)}</b>\n"        f"ID: <code>{group_id}</code>\n\n"
        "This group has been removed from the active-group list.",
        parse_mode="HTML",
        reply_markup=back_button_kb(None, "owner:groups"),
    )
    await callback.answer("Alexa left the selected group.")


@router.callback_query(F.data.startswith("owner:group:"))
async def owner_group(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True)
        return
    await _render_group(callback, db_session, group_id)
    await callback.answer()



def _owner_security_fields():
    return {
        "anti_spam": ("Anti-Spam", "anti_spam"),
        "anti_flood": ("Anti-Flood", "anti_flood"),
        "anti_raid": ("Anti-Raid", "anti_raid"),
        "anti_bot": ("Anti-Bot", "anti_bot"),
        "anti_link": ("Anti-Link", "anti_link"),
        "anti_scam": ("Anti-Scam", "anti_scam"),
        "anti_invite": ("Anti-Invite Links", "anti_invite"),
        "anti_advertisement": ("Anti-Advertisement", "anti_advertisement"),
    }


def _owner_security_kb(group_id: int, security: SecuritySettings, locks: bool = False):
    builder = InlineKeyboardBuilder()
    if locks:
        fields = {
            "lock_text": "Text", "lock_links": "Links", "lock_photos": "Photos",
            "lock_videos": "Videos", "lock_gifs": "GIFs", "lock_audio": "Audio",
            "lock_voice": "Voice", "lock_documents": "Documents", "lock_polls": "Polls",
            "lock_games": "Games", "lock_bots": "Bots", "lock_forwards": "Forwards",
            "lock_contacts": "Contacts", "lock_locations": "Locations", "lock_stickers": "Stickers",
            "lock_inline": "Inline buttons", "lock_mentions": "Mentions", "lock_hashtags": "Hashtags",
        }
    else:
        fields = {key: value[0] for key, value in _owner_security_fields().items()}
        fields["emergency_mode"] = "Emergency Lockdown"
    for field, label in fields.items():
        enabled = bool(getattr(security, field, False))
        builder.button(
            text=f"{'🟢' if enabled else '🔴'} {label}: {'ON' if enabled else 'OFF'}",
            callback_data=f"owner:security_toggle:{group_id}:{field}",
        )
    builder.button(text="◀️ Group Dashboard", callback_data=f"owner:group:{group_id}")
    builder.button(text="👑 Owner Panel", callback_data="owner:menu")
    builder.adjust(1)
    return builder.as_markup()


async def _render_owner_security(callback: CallbackQuery, session: AsyncSession, group_id: int, locks: bool = False):
    group = await session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active/registered.", show_alert=True)
        return
    security = await _owner_get_or_create(
        session, SecuritySettings, SecuritySettings.group_id == group_id, group_id=group_id,
    )
    title = "Content Locks" if locks else "Security Settings"
    description = (
        "Toggle the content types ALEXA should block in this group."
        if locks else
        "Configure this group's security independently. Changes save to this group only."
    )
    await callback.message.edit_text(
        f"🛡️ <b>{escape(title)} — {escape(group.title)}</b>\n\n{description}\n\n"
        "🟢 ON  •  🔴 OFF",
        parse_mode="HTML",
        reply_markup=_owner_security_kb(group_id, security, locks=locks),
    )


def _owner_biolink_kb(group_id: int, enabled: bool, action: str, duration: int):
    builder = InlineKeyboardBuilder()
    builder.button(
        text=("🟢 Bio+Channel Analyser ON" if enabled else "🔴 Bio+Channel Analyser OFF"),
        callback_data=f"owner:biolink_toggle:{group_id}",
    )
    for value, label in (
        ("warn_mute", "⚠️ 3 warnings → Mute"),
        ("warn_ban", "⚠️ 3 warnings → Ban"),
        ("mute", "Immediate Mute"),
        ("ban", "Immediate Ban"),
    ):
        prefix = "✅ " if action == value else ""
        builder.button(text=prefix + label, callback_data=f"owner:biolink_action:{group_id}:{value}")
    for seconds, label in ((900, "15m"), (1800, "30m"), (3600, "1h"), (21600, "6h"), (86400, "24h")):
        prefix = "✅ " if duration == seconds else ""
        builder.button(
            text=f"{prefix}Mute duration: {label}",
            callback_data=f"owner:biolink_duration:{group_id}:{seconds}",
        )
    builder.button(text="◀️ Back to Group", callback_data=f"owner:group:{group_id}")
    builder.adjust(1, 2, 2, 2, 2, 1)
    return builder.as_markup()


async def _owner_render_biolink(callback: CallbackQuery, session: AsyncSession, group_id: int):
    group = await session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active.", show_alert=True)
        return
    setting = await _owner_get_or_create(
        session, BioLinkProtectionSetting,
        BioLinkProtectionSetting.group_id == group_id,
        group_id=group_id, enabled=False,
    )
    config = await _owner_get_or_create(
        session, BioLinkProtectionConfig,
        BioLinkProtectionConfig.group_id == group_id,
        group_id=group_id, action="warn_mute", mute_duration=3600,
    )
    labels = {
        "warn_mute": "3 warnings then mute",
        "warn_ban": "3 warnings then ban",
        "mute": "immediate mute",
        "ban": "immediate ban",
        "warn": "warnings only",
    }
    await callback.message.edit_text(
        f"🔎 <b>Bio+Channel Analyser — {escape(group.title)}</b>\n\n"
        f"Status: <b>{'ON' if setting.enabled else 'OFF'}</b>\n"
        f"Action: <b>{escape(labels.get(config.action, config.action))}</b>\n"
        f"Mute duration: <b>{max(1, config.mute_duration // 60)} minutes</b>\n\n"
        "One switch controls both Bio Link Protection and connected personal-channel analysis. No /channelguard command is needed. The analyser checks member bios and connected-channel details/posts for non-ALEXA links.",
        parse_mode="HTML",
        reply_markup=_owner_biolink_kb(group_id, bool(setting.enabled), config.action, config.mute_duration),
    )


@router.callback_query(F.data.startswith("owner:biolink:"))
async def owner_biolink_open(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True)
        return
    await _owner_render_biolink(callback, db_session, group_id)
    await callback.answer()


@router.callback_query(F.data.startswith("owner:biolink_toggle:"))
async def owner_biolink_toggle(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True)
        return
    setting = await _owner_get_or_create(
        db_session, BioLinkProtectionSetting,
        BioLinkProtectionSetting.group_id == group_id,
        group_id=group_id, enabled=False,
    )
    setting.enabled = not bool(setting.enabled)
    await db_session.flush()
    await _owner_render_biolink(callback, db_session, group_id)
    await callback.answer("Bio Link Protection updated.")


@router.callback_query(F.data.startswith("owner:biolink_action:"))
async def owner_biolink_action(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        parts = callback.data.split(":", 3)
        group_id, action = int(parts[2]), parts[3]
    except (ValueError, TypeError):
        await callback.answer("Invalid setting.", show_alert=True)
        return
    if action not in {"warn_mute", "warn_ban", "mute", "ban"}:
        await callback.answer("Invalid action.", show_alert=True)
        return
    config = await _owner_get_or_create(
        db_session, BioLinkProtectionConfig,
        BioLinkProtectionConfig.group_id == group_id,
        group_id=group_id, action=action, mute_duration=3600,
    )
    config.action = action
    await db_session.flush()
    await _owner_render_biolink(callback, db_session, group_id)
    await callback.answer("Bio Link action updated.")


@router.callback_query(F.data.startswith("owner:biolink_duration:"))
async def owner_biolink_duration(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        parts = callback.data.split(":", 3)
        group_id, duration = int(parts[2]), int(parts[3])
    except (ValueError, TypeError):
        await callback.answer("Invalid duration.", show_alert=True)
        return
    if duration not in {900, 1800, 3600, 21600, 86400}:
        await callback.answer("Invalid duration.", show_alert=True)
        return
    config = await _owner_get_or_create(
        db_session, BioLinkProtectionConfig,
        BioLinkProtectionConfig.group_id == group_id,
        group_id=group_id, action="warn_mute", mute_duration=duration,
    )
    config.mute_duration = duration
    await db_session.flush()
    await _owner_render_biolink(callback, db_session, group_id)
    await callback.answer("Mute duration updated.")



@router.callback_query(F.data.startswith("owner:security:"))
async def owner_security_open(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True); return
    try: group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True); return
    await _render_owner_security(callback, db_session, group_id, locks=False)
    await callback.answer()


@router.callback_query(F.data.startswith("owner:locks:"))
async def owner_locks_open(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True); return
    try: group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True); return
    await _render_owner_security(callback, db_session, group_id, locks=True)
    await callback.answer()


@router.callback_query(F.data.startswith("owner:security_toggle:"))
async def owner_security_toggle(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True); return
    try:
        _, _, group_id_text, field = callback.data.split(":", 3)
        group_id = int(group_id_text)
    except (ValueError, TypeError):
        await callback.answer("Invalid setting.", show_alert=True); return
    allowed = {key for key in _owner_security_fields()}
    allowed.update({
        "emergency_mode", "lock_text", "lock_links", "lock_photos", "lock_videos",
        "lock_gifs", "lock_audio", "lock_voice", "lock_documents", "lock_polls",
        "lock_games", "lock_bots", "lock_forwards", "lock_contacts", "lock_locations",
        "lock_stickers", "lock_inline", "lock_mentions", "lock_hashtags",
    })
    if field not in allowed:
        await callback.answer("Unknown setting.", show_alert=True); return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active.", show_alert=True); return
    security = await _owner_get_or_create(
        db_session, SecuritySettings, SecuritySettings.group_id == group_id, group_id=group_id,
    )
    setattr(security, field, not bool(getattr(security, field, False)))
    try: await db_session.commit()
    except Exception as exc:
        await db_session.rollback()
        logger.warning("owner_group_security_toggle_failed", group_id=group_id, field=field, error=str(exc))
        await callback.answer("Could not save this setting.", show_alert=True); return
    await _render_owner_security(callback, db_session, group_id, locks=field.startswith("lock_"))
    await callback.answer(f"{field.replace('_', ' ').title()} updated.")


@router.callback_query(F.data == "owner:global_controls")
async def owner_global_controls(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True); return
    groups = await _active_groups(db_session)
    fields = {
        **{key: label for key, (label, _) in _owner_security_fields().items()},
        "emergency_mode": "Emergency Lockdown",
    }
    enabled_counts = {field: 0 for field in fields}
    for group in groups:
        security = await db_session.scalar(
            select(SecuritySettings).where(SecuritySettings.group_id == group.id)
        )
        if security:
            for field in fields:
                enabled_counts[field] += int(bool(getattr(security, field, False)))
    total = len(groups)

    def toggle_label(name: str, enabled_count: int) -> str:
        if total and enabled_count == total:
            return f"🟢 {name}: ON · Tap to turn OFF"
        if enabled_count:
            return f"🟡 {name}: MIXED · Tap to turn ON everywhere"
        return f"🔴 {name}: OFF · Tap to turn ON"

    builder = InlineKeyboardBuilder()
    for field, label in fields.items():
        builder.button(
            text=toggle_label(label, enabled_counts[field]),
            callback_data=f"owner:global_toggle:{field}",
        )
    builder.button(text="👥 Per-Group Settings", callback_data="owner:groups")
    builder.button(text="◀️ Owner Panel", callback_data="owner:menu")
    builder.adjust(1)
    summary = "\n".join(
        f"{label}: <b>{format_number(enabled_counts[field])}/{format_number(total)}</b> groups"
        for field, label in fields.items()
    )
    await callback.message.edit_text(
        "🌐 <b>GLOBAL CONTROLS</b>\n\n"
        f"Active groups: <b>{format_number(total)}</b>\n"
        f"{summary}\n\n"
        "Each control applies to all active registered groups. If every group is ON, tap to turn it OFF everywhere; otherwise tap to turn it ON everywhere. "
        "Lockdown requires Delete Messages permission in each group.",
        parse_mode="HTML", reply_markup=builder.as_markup()
    )
    await callback.answer()


@router.callback_query(F.data.startswith("owner:global_toggle:"))
async def owner_global_toggle(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        _, _, field = callback.data.split(":", 2)
    except ValueError:
        await callback.answer("Invalid global setting.", show_alert=True)
        return
    if field not in {*_owner_security_fields().keys(), "emergency_mode"}:
        await callback.answer("Invalid global setting.", show_alert=True)
        return

    groups = await _active_groups(db_session)
    if not groups:
        await callback.answer("No active registered groups found.", show_alert=True)
        return

    # A single button acts as a true global toggle: mixed/off becomes ON everywhere;
    # only when all groups are ON does it turn the setting OFF everywhere.
    enabled_count = 0
    for group in groups:
        security = await db_session.scalar(
            select(SecuritySettings).where(SecuritySettings.group_id == group.id)
        )
        if security and bool(getattr(security, field, False)):
            enabled_count += 1
    enabled = enabled_count != len(groups)

    try:
        for group in groups:
            security = await _owner_get_or_create(
                db_session, SecuritySettings, SecuritySettings.group_id == group.id, group_id=group.id,
            )
            setattr(security, field, enabled)
        await db_session.commit()
    except Exception as exc:
        await db_session.rollback()
        logger.warning("owner_global_toggle_failed", field=field, error=str(exc))
        await callback.answer("Could not apply global setting.", show_alert=True)
        return

    await owner_global_controls(callback, _, db_session)


@router.callback_query(F.data.startswith("owner:global_set:"))
async def owner_global_set(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True); return
    try:
        _, _, field, value_text = callback.data.split(":", 3)
        enabled = value_text == "1"
    except ValueError:
        await callback.answer("Invalid global setting.", show_alert=True); return
    if field not in {*_owner_security_fields().keys(), "emergency_mode"} or value_text not in {"0", "1"}:
        await callback.answer("Invalid global setting.", show_alert=True); return
    groups = await _active_groups(db_session); changed = 0
    try:
        for group in groups:
            security = await _owner_get_or_create(
                db_session, SecuritySettings, SecuritySettings.group_id == group.id, group_id=group.id,
            )
            setattr(security, field, enabled); changed += 1
        await db_session.commit()
    except Exception as exc:
        await db_session.rollback()
        logger.warning("owner_global_setting_failed", field=field, error=str(exc))
        await callback.answer("Could not apply global setting.", show_alert=True); return
    # Refresh the global dashboard; it will acknowledge this callback once.
    await owner_global_controls(callback, _, db_session)



def _known_bans_kb(group_id: int, members):
    builder = InlineKeyboardBuilder()
    for member in members:
        user = member.user
        telegram_id = getattr(user, "telegram_id", None) or user.id
        name = " ".join(part for part in [user.first_name, user.last_name] if part).strip() or "Unknown user"
        username = f" (@{user.username})" if user.username else ""
        builder.button(
            text=f"🔓 {name[:24]}{username[:12]}",
            callback_data=f"owner:unban:{group_id}:{telegram_id}",
        )
    builder.button(text="🆔 Unban by User ID", callback_data=f"owner:unbanid:{group_id}")
    builder.button(text="🔄 Refresh List", callback_data=f"owner:banlist:{group_id}")
    builder.button(text="◀️ Group Dashboard", callback_data=f"owner:group:{group_id}")
    builder.adjust(1)
    return builder.as_markup()


@router.callback_query(F.data.startswith("owner:banlist:"))
async def owner_known_bans(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True); return
    try: group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True); return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active/registered.", show_alert=True); return
    try:
        me = await callback.bot.get_chat_member(group_id, callback.bot.id)
        status = str(getattr(me.status, "value", me.status))
        if status not in {"administrator", "creator"} or (status == "administrator" and not getattr(me, "can_restrict_members", False)):
            await callback.answer("ALEXA needs admin + Restrict Members permission in this group.", show_alert=True); return
    except Exception:
        await callback.answer("Could not verify ALEXA's permissions in this group.", show_alert=True); return
    result = await db_session.execute(
        select(GroupMember).where(
            GroupMember.group_id == group_id,
            GroupMember.is_banned.is_(True),
        ).order_by(desc(GroupMember.last_activity)).limit(30)
    )
    members = result.scalars().all()
    if not members:
        text = (
            f"🔓 <b>Known Bans — {escape(group.title)}</b>\n\n"
            "No members marked as banned in ALEXA's database. Telegram does not provide bots a complete list of every banned member, "
            "so use <b>Unban by User ID</b> for bans not recorded here."
        )
    else:
        text = (
            f"🔓 <b>Known Bans — {escape(group.title)}</b>\n\n"
            f"Showing up to {len(members)} member(s) recorded as banned by ALEXA. Tap a member to unban.\n"
            "For bans not in this database, use Unban by User ID."
        )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=_known_bans_kb(group_id, members))
    await callback.answer()


@router.callback_query(F.data.startswith("owner:unbanid:"))
async def owner_unban_by_id_start(callback: CallbackQuery, state: FSMContext, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True); return
    try: group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True); return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active/registered.", show_alert=True); return
    try:
        me = await callback.bot.get_chat_member(group_id, callback.bot.id)
        status = str(getattr(me.status, "value", me.status))
        if status not in {"administrator", "creator"} or (status == "administrator" and not getattr(me, "can_restrict_members", False)):
            await callback.answer("ALEXA needs admin + Restrict Members permission.", show_alert=True); return
    except Exception:
        await callback.answer("Could not verify ALEXA's permissions.", show_alert=True); return
    await state.set_state(OwnerStates.waiting_unban_user_id)
    await state.update_data(unban_group_id=group_id)
    await callback.message.answer(
        f"🆔 <b>Unban Member — {escape(group.title)}</b>\n\n"
        "Send the member's numeric Telegram User ID. Username alone cannot be used by Telegram's unban API.\n"
        "Send /cancel to cancel.",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(OwnerStates.waiting_unban_user_id)
async def owner_unban_user_id_input(message: Message, state: FSMContext, db_session: AsyncSession, **kwargs):
    if not is_owner(message.from_user.id) or message.chat.type != "private":
        await state.clear(); return
    value = (message.text or "").strip()
    if value.lower() == "/cancel":
        await state.clear(); await message.answer("Unban cancelled."); return
    try:
        user_id = int(value)
        if user_id <= 0: raise ValueError
    except ValueError:
        await message.answer("Please send a valid numeric Telegram User ID, or /cancel.")
        return
    data = await state.get_data()
    try: group_id = int(data["unban_group_id"])
    except (KeyError, TypeError, ValueError):
        await state.clear(); await message.answer("Group selection expired. Open Owner Panel again."); return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await state.clear(); await message.answer("Group is not active/registered."); return
    try:
        me = await message.bot.get_chat_member(group_id, message.bot.id)
        status = str(getattr(me.status, "value", me.status))
        if status not in {"administrator", "creator"} or (status == "administrator" and not getattr(me, "can_restrict_members", False)):
            await state.clear(); await message.answer("ALEXA needs admin + Restrict Members permission in that group."); return
        await message.bot.unban_chat_member(chat_id=group_id, user_id=user_id, only_if_banned=True)
        record = await db_session.scalar(
            select(GroupMember)
            .join(User, GroupMember.user_id == User.id)
            .where(
                GroupMember.group_id == group_id,
                (User.telegram_id == user_id) | (User.id == user_id),
            )
        )
        if record:
            record.is_banned = False
            record.ban_reason = None
        await db_session.commit()
        await message.answer(f"✅ User <code>{user_id}</code> unbanned from <b>{escape(group.title)}</b>.", parse_mode="HTML")
    except TelegramBadRequest as exc:
        await message.answer(f"Telegram could not unban this ID: {escape(str(exc)[:250])}", parse_mode="HTML")
    except TelegramForbiddenError:
        await message.answer("Unban failed: ALEXA does not have permission in that group.")
    except Exception as exc:
        await db_session.rollback()
        logger.warning("owner_unban_by_id_failed", group_id=group_id, user_id=user_id, error=str(exc))
        await message.answer("Unban failed. Check the group permissions and user ID.")
    finally:
        await state.clear()


@router.callback_query(F.data.startswith("owner:unmuteid:"))
async def owner_unmute_by_id_start(callback: CallbackQuery, state: FSMContext, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True)
        return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active/registered.", show_alert=True)
        return
    try:
        me = await callback.bot.get_chat_member(group_id, callback.bot.id)
        status = str(getattr(me.status, "value", me.status))
        if status not in {"administrator", "creator"} or (
            status == "administrator" and not getattr(me, "can_restrict_members", False)
        ):
            await callback.answer("ALEXA needs admin + Restrict Members permission.", show_alert=True)
            return
    except Exception:
        await callback.answer("Could not verify ALEXA's permissions.", show_alert=True)
        return

    await state.set_state(OwnerStates.waiting_unmute_user_id)
    await state.update_data(unmute_group_id=group_id)
    await callback.message.answer(
        f"🔇 <b>Unmute Member — {escape(group.title)}</b>\n\n"
        "Send the member's numeric Telegram User ID. Username alone cannot be used for this action.\n"
        "Send /cancel to cancel.",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(OwnerStates.waiting_unmute_user_id)
async def owner_unmute_user_id_input(message: Message, state: FSMContext, db_session: AsyncSession, **kwargs):
    if not message.from_user or not is_owner(message.from_user.id) or message.chat.type != "private":
        await state.clear()
        return
    value = (message.text or "").strip()
    if value.lower() == "/cancel":
        await state.clear()
        await message.answer("Unmute cancelled.")
        return
    try:
        user_id = int(value)
        if user_id <= 0:
            raise ValueError
    except ValueError:
        await message.answer("Please send a valid numeric Telegram User ID, or /cancel.")
        return

    data = await state.get_data()
    try:
        group_id = int(data["unmute_group_id"])
    except (KeyError, TypeError, ValueError):
        await state.clear()
        await message.answer("Group selection expired. Open Owner Panel again.")
        return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await state.clear()
        await message.answer("Group is not active/registered.")
        return

    try:
        me = await message.bot.get_chat_member(group_id, message.bot.id)
        status = str(getattr(me.status, "value", me.status))
        if status not in {"administrator", "creator"} or (
            status == "administrator" and not getattr(me, "can_restrict_members", False)
        ):
            await state.clear()
            await message.answer("ALEXA needs admin + Restrict Members permission in that group.")
            return

        # Reuse the same explicit send permissions as the regular /unmute command.
        from bot.services.moderation_service import FULL_PERMISSIONS
        await message.bot.restrict_chat_member(
            chat_id=group_id,
            user_id=user_id,
            permissions=FULL_PERMISSIONS,
        )
        record = await db_session.scalar(
            select(GroupMember)
            .join(User, GroupMember.user_id == User.id)
            .where(
                GroupMember.group_id == group_id,
                (User.telegram_id == user_id) | (User.id == user_id),
            )
        )
        if record:
            record.is_muted = False
            record.mute_until = None
        await db_session.commit()
        await message.answer(
            f"✅ User <code>{user_id}</code> unmuted in <b>{escape(group.title)}</b>.",
            parse_mode="HTML",
        )
    except TelegramBadRequest as exc:
        await db_session.rollback()
        await message.answer(
            f"Telegram could not unmute this ID: {escape(str(exc)[:250])}",
            parse_mode="HTML",
        )
    except TelegramForbiddenError:
        await db_session.rollback()
        await message.answer("Unmute failed: ALEXA does not have Restrict Members permission.")
    except Exception as exc:
        await db_session.rollback()
        logger.warning("owner_unmute_by_id_failed", group_id=group_id, user_id=user_id, error=str(exc))
        await message.answer("Unmute failed. Check the group permissions and user ID.")
    finally:
        await state.clear()


@router.callback_query(F.data.startswith("owner:unban:"))
async def owner_unban_known_member(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True); return
    try:
        _, _, group_id_text, user_id_text = callback.data.split(":", 3)
        group_id, user_id = int(group_id_text), int(user_id_text)
    except ValueError:
        await callback.answer("Invalid member.", show_alert=True); return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active/registered.", show_alert=True); return
    try:
        me = await callback.bot.get_chat_member(group_id, callback.bot.id)
        status = str(getattr(me.status, "value", me.status))
        if status not in {"administrator", "creator"} or (status == "administrator" and not getattr(me, "can_restrict_members", False)):
            await callback.answer("ALEXA needs admin + Restrict Members permission.", show_alert=True); return
        await callback.bot.unban_chat_member(chat_id=group_id, user_id=user_id, only_if_banned=True)
        record = await db_session.scalar(
            select(GroupMember)
            .join(User, GroupMember.user_id == User.id)
            .where(
                GroupMember.group_id == group_id,
                (User.telegram_id == user_id) | (User.id == user_id),
            )
        )
        if record:
            record.is_banned = False
            record.ban_reason = None
        await db_session.commit()
        await callback.answer("Member unbanned successfully.", show_alert=True)
        result = await db_session.execute(
            select(GroupMember).where(
                GroupMember.group_id == group_id,
                GroupMember.is_banned.is_(True),
            ).order_by(desc(GroupMember.last_activity)).limit(30)
        )
        members = result.scalars().all()
        await callback.message.edit_text(
            f"🔓 <b>Known Bans — {escape(group.title)}</b>\n\n"
            + (
                f"Showing up to {len(members)} member(s) recorded as banned by ALEXA.\n"
                "For bans not in this database, use Unban by User ID."
                if members else
                "No members marked as banned in ALEXA's database. Use Unban by User ID for other bans."
            ),
            parse_mode="HTML",
            reply_markup=_known_bans_kb(group_id, members),
        )
    except TelegramBadRequest as exc:
        await callback.answer(f"Telegram unban failed: {str(exc)[:180]}", show_alert=True)
    except TelegramForbiddenError:
        await callback.answer("ALEXA lacks permission to unban this member.", show_alert=True)
    except Exception as exc:
        await db_session.rollback()
        logger.warning("owner_unban_known_member_failed", group_id=group_id, user_id=user_id, error=str(exc))
        await callback.answer("Unban failed. Check permissions.", show_alert=True)



@router.callback_query(F.data.startswith("owner:silent_service:"))
async def owner_toggle_silent_service_messages(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True)
        return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active/registered.", show_alert=True)
        return
    settings_row = await _owner_get_or_create(
        db_session, GroupSettings, GroupSettings.group_id == group_id,
        group_id=group_id, silent_service_messages=True,
    )
    settings_row.silent_service_messages = not bool(settings_row.silent_service_messages)
    enabled = bool(settings_row.silent_service_messages)
    await db_session.commit()
    try:
        await _render_group(callback, db_session, group_id)
    except Exception as exc:
        logger.warning("owner_silent_service_refresh_failed", group_id=group_id, error=str(exc))
    await callback.answer(
        "ON: join/leave/ban service messages will be deleted." if enabled
        else "OFF: join/leave/ban service messages are allowed again."
    )


@router.callback_query(F.data.startswith("owner:purge:"))
async def owner_purge_start(callback: CallbackQuery, state: FSMContext, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True)
        return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active/registered.", show_alert=True)
        return
    try:
        me = await callback.bot.get_chat_member(group_id, callback.bot.id)
        status = str(getattr(me.status, "value", me.status))
        if status not in {"administrator", "creator"} or (
            status == "administrator" and not getattr(me, "can_delete_messages", False)
        ):
            await callback.answer("ALEXA needs admin + Delete Messages permission in this group.", show_alert=True)
            return
    except Exception:
        await callback.answer("Could not verify ALEXA's permissions in this group.", show_alert=True)
        return

    builder = InlineKeyboardBuilder()
    builder.button(text="🗑️ Purge Recent (up to 1000 IDs)", callback_data=f"owner:purge_recent:{group_id}")
    builder.button(text="🔢 Purge by Message ID Range", callback_data=f"owner:purge_range:{group_id}")
    builder.button(text="◀️ Back to Group", callback_data=f"owner:group:{group_id}")
    builder.adjust(1)
    await callback.message.edit_text(
        f"🧹 <b>Purge Messages — {escape(group.title)}</b>\n\n"
        "Choose how to purge this group.\n\n"
        "• <b>Purge Recent:</b> attempts the latest up to 1000 message IDs.\n"
        "• <b>ID Range:</b> enter a START-END range yourself.\n\n"
        "Telegram does not let bots fetch the entire chat history, and messages older than 48 hours "
        "generally cannot be deleted.",
        parse_mode="HTML",
        reply_markup=builder.as_markup(),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("owner:purge_range:"))
async def owner_purge_range_start(callback: CallbackQuery, state: FSMContext, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True)
        return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active/registered.", show_alert=True)
        return
    await state.set_state(OwnerStates.waiting_purge_range)
    await state.update_data(purge_group_id=group_id, purge_group_title=group.title)
    await callback.message.answer(
        f"🧹 <b>Purge Messages — {escape(group.title)}</b>\n\n"
        "Send the message ID range as <code>START-END</code>, for example <code>1200-1250</code>. "
        "Maximum 1000 IDs per request. Telegram may reject messages older than 48 hours. "
        "Send /cancel to stop.",
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("owner:purge_recent:"))
async def owner_purge_recent_start(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True)
        return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active/registered.", show_alert=True)
        return
    try:
        me = await callback.bot.get_chat_member(group_id, callback.bot.id)
        status = str(getattr(me.status, "value", me.status))
        if status not in {"administrator", "creator"} or (
            status == "administrator" and not getattr(me, "can_delete_messages", False)
        ):
            await callback.answer(
                "ALEXA needs admin + Delete Messages permission in this group.",
                show_alert=True,
            )
            return
    except Exception:
        await callback.answer("Could not verify ALEXA's permissions in this group.", show_alert=True)
        return
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Yes, purge recent messages", callback_data=f"owner:purge_recent_confirm:{group_id}")
    builder.button(text="❌ Cancel", callback_data=f"owner:purge:{group_id}")
    builder.adjust(1)
    await callback.message.edit_text(
        f"⚠️ <b>Confirm Purge — {escape(group.title)}</b>\n\n"
        "ALEXA will attempt to delete the latest up to 1000 message IDs in this group, including commands. "
        "Some IDs may be empty or undeletable; Telegram usually rejects messages older than 48 hours.\n\n"
        "Continue?",
        parse_mode="HTML",
        reply_markup=builder.as_markup(),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("owner:purge_recent_confirm:"))
async def owner_purge_recent_confirm(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True)
        return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active/registered.", show_alert=True)
        return
    try:
        me = await callback.bot.get_chat_member(group_id, callback.bot.id)
        status = str(getattr(me.status, "value", me.status))
        if status not in {"administrator", "creator"} or (
            status == "administrator" and not getattr(me, "can_delete_messages", False)
        ):
            await callback.answer("ALEXA needs admin + Delete Messages permission in this group.", show_alert=True)
            return
        marker = await callback.bot.send_message(group_id, "🧹 ALEXA purge started…")
        end_id = marker.message_id
        start_id = max(1, end_id - 999)
        deleted = failed = 0
        for batch_start in range(start_id, end_id + 1, 100):
            batch = list(range(batch_start, min(batch_start + 100, end_id + 1)))
            try:
                await callback.bot.delete_messages(chat_id=group_id, message_ids=batch)
                deleted += len(batch)
            except Exception:
                for message_id in batch:
                    try:
                        await callback.bot.delete_message(chat_id=group_id, message_id=message_id)
                        deleted += 1
                    except Exception:
                        failed += 1
        result_kb = InlineKeyboardBuilder()
        result_kb.button(text="◀️ Back to Group", callback_data=f"owner:group:{group_id}")
        result_kb.button(text="👑 Owner Panel", callback_data="owner:menu")
        result_kb.adjust(1)
        await callback.message.edit_text(
            f"🧹 <b>Purge finished</b>\n\nGroup: <b>{escape(group.title)}</b>\n"
            f"Attempted IDs: <code>{start_id}-{end_id}</code>\n"
            f"Deleted: <b>{deleted}</b>\nCould not delete: <b>{failed}</b>\n\n"
            "Note: this covers recent IDs only; Telegram bots cannot retrieve all historical chat messages.",
            parse_mode="HTML",
            reply_markup=result_kb.as_markup(),
        )
        await callback.answer("Purge finished.")
    except Exception as exc:
        logger.warning("owner_purge_recent_failed", group_id=group_id, error=str(exc))
        await callback.answer("Purge failed. Check bot permissions.", show_alert=True)


@router.message(OwnerStates.waiting_purge_range)
async def owner_purge_range_input(message: Message, state: FSMContext, db_session: AsyncSession, **kwargs):
    if not is_owner(message.from_user.id) or message.chat.type != "private":
        await state.clear(); return
    value = (message.text or "").strip()
    if value.lower() == "/cancel":
        await state.clear(); await message.answer("Purge cancelled."); return
    try:
        left, right = value.replace(" ", "").split("-", 1)
        start_id, end_id = int(left), int(right)
        if start_id <= 0 or end_id < start_id or end_id - start_id + 1 > 1000:
            raise ValueError
    except ValueError:
        await message.answer("Invalid range. Send START-END, e.g. 1200-1250 (maximum 1000 IDs), or /cancel.")
        return
    data = await state.get_data()
    try: group_id = int(data["purge_group_id"])
    except (KeyError, TypeError, ValueError):
        await state.clear(); await message.answer("Group selection expired. Open Owner Panel again."); return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await state.clear(); await message.answer("Group is not active/registered."); return
    try:
        me = await message.bot.get_chat_member(group_id, message.bot.id)
        status = str(getattr(me.status, "value", me.status))
        if status not in {"administrator", "creator"} or (status == "administrator" and not getattr(me, "can_delete_messages", False)):
            await state.clear(); await message.answer("ALEXA needs admin + Delete Messages permission in that group."); return
        deleted = failed = 0
        ids = list(range(start_id, end_id + 1))
        for offset in range(0, len(ids), 100):
            batch = ids[offset:offset + 100]
            try:
                await message.bot.delete_messages(chat_id=group_id, message_ids=batch)
                deleted += len(batch)
            except Exception:
                for message_id in batch:
                    try:
                        await message.bot.delete_message(chat_id=group_id, message_id=message_id)
                        deleted += 1
                    except Exception:
                        failed += 1
        await message.answer(
            f"🧹 <b>Purge finished</b>\n\nGroup: <b>{escape(group.title)}</b>\n"
            f"Range: <code>{start_id}-{end_id}</code>\n"
            f"Deleted: <b>{deleted}</b>\nCould not delete: <b>{failed}</b>",
            parse_mode="HTML",
        )
    except Exception as exc:
        logger.warning("owner_purge_range_failed", group_id=group_id, error=str(exc))
        await message.answer("Purge failed. Check the group permissions and message ID range.")
    finally:
        await state.clear()


@router.callback_query(F.data == "owner:banall")
async def owner_banall_groups(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    await _show_owner_group_list_page(callback, db_session, "banall")
    await callback.answer()


@router.callback_query(F.data.startswith("owner:banall:page:"))
async def owner_banall_groups_page(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        page = int(callback.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        await callback.answer("Invalid page.", show_alert=True)
        return
    await _show_owner_group_list_page(callback, db_session, "banall", page)
    await callback.answer()


@router.callback_query(F.data.startswith("owner:banall:"))
async def owner_banall_confirm(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True)
        return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active.", show_alert=True)
        return
    tracked = await db_session.scalar(
        select(func.count()).select_from(GroupMember).where(
            GroupMember.group_id == group_id, GroupMember.is_banned.is_(False)
        )
    )
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ CONFIRM BAN ALL", callback_data=f"owner:banall_confirm:{group_id}")
    builder.button(text="❌ CANCEL", callback_data=f"owner:group:{group_id}")
    builder.adjust(1)
    await callback.message.edit_text(
        f"⚠️ <b>BAN ALL CONFIRMATION</b>\n\n"
        f"Group: <b>{escape(group.title)}</b>\n"
        f"Tracked eligible records: <b>{format_number(tracked or 0)}</b>\n\n"
        f"The configured bot owner, Telegram administrators/creator, and the bot itself will be skipped. "
        f"Only members that can be legally restricted by the bot will be attempted.",
        parse_mode="HTML",
        reply_markup=builder.as_markup(),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("owner:banall_confirm:"))
async def owner_banall_execute(callback: CallbackQuery, _: callable, db_session: AsyncSession, bot: Bot, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True)
        return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active.", show_alert=True)
        return

    members_result = await db_session.execute(
        select(GroupMember).where(
            GroupMember.group_id == group_id,
            GroupMember.is_banned.is_(False),
        )
    )
    members = members_result.scalars().all()

    await callback.answer("Ban process started.")
    await callback.message.edit_text(
        f"🔨 <b>BAN ALL STARTED</b>\n\n"
        f"Group: <b>{escape(group.title)}</b>\n"
        f"Tracked records: <b>{format_number(len(members))}</b>\n\n"
        f"Processing silently in the background…",
        parse_mode="HTML",
    )

    banned = 0
    skipped = 0
    failed = 0

    # No group message is sent for individual bans. Telegram/API errors are isolated per user.
    for member in members:
        try:
            # The configured bot owner must never be included in Ban All.
            if member.user_id == settings.effective_owner_id:
                skipped += 1
                continue
            tg_member = await bot.get_chat_member(group_id, member.user_id)
            if tg_member.status in ("creator", "administrator", "left", "kicked") or tg_member.user.is_bot:
                skipped += 1
                continue
            await bot.ban_chat_member(
                chat_id=group_id,
                user_id=member.user_id,
                revoke_messages=True,
            )
            member.is_banned = True
            banned += 1
        except Exception as exc:
            failed += 1
            logger.warning(
                "owner_ban_all_member_failed",
                group_id=group_id,
                user_id=member.user_id,
                error=str(exc),
            )

    await db_session.commit()
    await callback.message.edit_text(
        f"✅ <b>BAN ALL FINISHED</b>\n\n"
        f"Group: <b>{escape(group.title)}</b>\n"
        f"🔨 Banned: <b>{banned}</b>\n"
        f"⏭️ Skipped: <b>{skipped}</b>\n"
        f"❌ Failed: <b>{failed}</b>",
        parse_mode="HTML",
        reply_markup=_group_detail_kb(group_id),
    )


@router.callback_query(F.data == "owner:activities")
async def owner_activities_groups(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    await callback.answer("Checking live groups…")
    await _show_owner_group_registry_page(callback, db_session, "activity")



@router.callback_query(F.data.startswith("owner:activities:page:"))
async def owner_activities_groups_page(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        page = int(callback.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        await callback.answer("Invalid page.", show_alert=True)
        return
    await callback.answer("Checking live groups…")
    await _show_owner_group_registry_page(callback, db_session, "activity", page)


@router.callback_query(F.data.startswith("owner:links:page:"))
async def owner_links_groups_page(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        page = int(callback.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        await callback.answer("Invalid page.", show_alert=True)
        return
    await callback.answer("Checking live groups…")
    await _show_owner_group_registry_page(callback, db_session, "link", page)

@router.callback_query(F.data.startswith("owner:activity:"))
async def owner_activity(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    group_id = int(callback.data.rsplit(":", 1)[1])
    group = await db_session.get(Group, group_id)
    if not group:
        await callback.answer("Group not found.", show_alert=True)
        return
    member_count = await db_session.scalar(
        select(func.count()).select_from(GroupMember).where(GroupMember.group_id == group_id)
    )
    log_count = await db_session.scalar(
        select(func.count()).select_from(ActionLog).where(ActionLog.group_id == group_id)
    )
    logs = (
        await db_session.execute(
            select(ActionLog).where(ActionLog.group_id == group_id)
            .order_by(desc(ActionLog.created_at)).limit(10)
        )
    ).scalars().all()
    text = (
        f"📈 <b>{escape(group.title)} — Activities</b>\n\n"
        f"👥 Tracked members: <b>{format_number(member_count or 0)}</b>\n"
        f"📝 Logged actions: <b>{format_number(log_count or 0)}</b>\n\n"
        f"<b>Recent:</b>\n"
    )
    if logs:
        for log in logs:
            when = log.created_at.strftime("%Y-%m-%d %H:%M") if log.created_at else "unknown"
            text += f"• {escape(log.action)} — {escape(when)}\n"
    else:
        text += "• No activity logs yet.\n"
    await callback.message.edit_text(
        text, parse_mode="HTML", reply_markup=_group_detail_kb(group_id)
    )
    await callback.answer()


@router.callback_query(F.data == "owner:links")
async def owner_links_groups(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    await callback.answer("Checking live groups…")
    await _show_owner_group_registry_page(callback, db_session, "link")


@router.callback_query(F.data.startswith("owner:link:"))
async def owner_link(callback: CallbackQuery, _: callable, db_session: AsyncSession, bot: Bot, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    group_id = int(callback.data.rsplit(":", 1)[1])
    group = await db_session.get(Group, group_id)
    if not group:
        await callback.answer("Group not found.", show_alert=True)
        return
    try:
        chat = await bot.get_chat(group_id)
        link = chat.invite_link
        if not link and group.username:
            link = f"https://t.me/{group.username.lstrip('@')}"
        if not link:
            link = group.invite_link
        if not link:
            member = await bot.get_chat_member(group_id, bot.id)
            if str(getattr(member.status, "value", member.status)) == "administrator" and getattr(member, "can_invite_users", False):
                invite = await bot.create_chat_invite_link(group_id, name="ALEXA Owner Link")
                link = invite.invite_link
        if not link:
            raise RuntimeError("No public or stored invite link and Alexa cannot create one")
        group.invite_link = link
        text = f"🔗 <b>{escape(group.title)}</b>\n\n{escape(link)}"
        await callback.message.edit_text(
            text, parse_mode="HTML", reply_markup=_group_detail_kb(group_id)
        )
    except Exception as exc:
        logger.warning("owner_group_link_failed", group_id=group_id, error=str(exc))
        await callback.answer(
            "Could not get/create an invite link. Check the bot's invite permission.",
            show_alert=True,
        )
        return
    await callback.answer()


@router.callback_query(F.data == "owner:addgroups")
async def owner_addgroups(callback: CallbackQuery, _: callable, bot: Bot, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    me = await bot.get_me()
    add_link = f"https://t.me/{me.username}?startgroup=true"
    text = (
        "➕ <b>Add ALEXA to Groups</b>\n\n"
        "Use this link to add the bot to a group:\n"
        f"{escape(add_link)}\n\n"
        "After adding ALEXA as an administrator, the group will appear in Active Groups "
        "when Telegram sends the membership update."
    )
    await callback.message.edit_text(
        text, parse_mode="HTML", reply_markup=back_button_kb(_, "owner:menu")
    )
    await callback.answer()


@router.callback_query(F.data == "owner:users")
@router.callback_query(F.data.startswith("owner:users:"))
async def owner_users(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return

    # Show every recorded DM starter through pages so the full list remains
    # usable even when the database contains hundreds or thousands of users.
    page = 0
    if callback.data.startswith("owner:users:"):
        try:
            page = max(0, int(callback.data.rsplit(":", 1)[1]))
        except (TypeError, ValueError):
            page = 0
    page_size = 25
    user_filter = (User.dm_started.is_(True), User.is_banned.is_(False))
    total = await db_session.scalar(
        select(func.count()).select_from(User).where(*user_filter)
    ) or 0
    max_page = max(0, (total - 1) // page_size)
    page = min(page, max_page)
    result = await db_session.execute(
        select(User).where(*user_filter)
        .order_by(desc(User.last_seen), desc(User.created_at))
        .offset(page * page_size).limit(page_size)    )
    users = result.scalars().all()
    builder = InlineKeyboardBuilder()

    if not users:
        body = "No active DM starters have been recorded yet."
    else:
        lines = []
        for user in users:
            name = escape((user.first_name or "User") + (f" {user.last_name}" if user.last_name else ""))
            username = f" (@{escape(user.username)})" if user.username else ""
            lines.append(f'• <a href="tg://user?id={user.id}">{name}</a>{username} — <code>{user.id}</code>')
            builder.button(text=f"✉️ DM {((user.first_name or 'User')[:18])}", callback_data=f"owner:inbox_direct:{user.id}")
        body = "\n".join(lines)

    if page > 0:
        builder.button(text="⬅️ Previous", callback_data=f"owner:users:{page - 1}")
    builder.button(text="🔄 Refresh", callback_data=f"owner:users:{page}")
    if page < max_page:
        builder.button(text="Next ➡️", callback_data=f"owner:users:{page + 1}")
    builder.button(text="◀️ Owner Panel", callback_data="owner:menu")
    builder.adjust(1)

    page_label = f"Page {page + 1}/{max_page + 1}" if total else "Page 0/0"
    await callback.message.edit_text(
        "👤 <b>Active DM Users</b>\n"
        f"👥 Total: <b>{format_number(total)}</b>\n"
        f"📄 {page_label} (25 per page)\n\n" + body,
        parse_mode="HTML", reply_markup=builder.as_markup()
    )
    await callback.answer()


@router.callback_query(F.data == "owner:maintenance")
@router.callback_query(F.data.startswith("owner:maintenance:"))
async def toggle_maintenance(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    global _maintenance_mode
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    row = await db_session.get(GlobalSetting, "owner_maintenance_mode")
    current = bool(row and row.value == "1")
    if callback.data == "owner:maintenance:on":
        enabled = True
    elif callback.data == "owner:maintenance:off":
        enabled = False
    else:
        # Backward compatibility for any already-sent panel buttons.
        enabled = not current
    changed = enabled != current

    if row is None:
        row = await _owner_get_or_create(
            db_session, GlobalSetting, GlobalSetting.key == "owner_maintenance_mode",
            key="owner_maintenance_mode", value="1" if enabled else "0",
        )
    else:
        row.value = "1" if enabled else "0"
    await db_session.commit()
    _maintenance_mode = enabled

    await callback.message.edit_text(
        "🔧 <b>GLOBAL MAINTENANCE CONTROL</b>\n\n"
        f"Status: <b>{'🔴 ON' if enabled else '🟢 OFF'}</b>\n\n"
        + (
            "All user-facing bot interactions are paused. AI chat and group moderation "
            "are stopped. Only this private owner control remains available."
            if enabled
            else "Alexa is active again. AI chat and group moderation can run normally."
        ),
        parse_mode="HTML",
        reply_markup=_maintenance_control_kb(enabled),
    )

    if enabled and changed:
        # Maintenance is intentionally silent in every group. Confirm only in the owner's DM.
        await callback.answer("Maintenance ON.")
        try:
            await callback.bot.send_message(
                callback.from_user.id,
                "⚙️ <b>Maintenance mode ON ho gaya hai.</b>\n\n"
                "Saare groups mein Alexa ki activity pause kar di gayi hai. "
                "Kisi group mein ON/OFF notification nahi bheja gaya.",
                parse_mode="HTML",
            )
        except Exception as exc:
            logger.warning("Could not send maintenance confirmation to owner DM", error=str(exc))
    elif not enabled:
        # OFF is also silent in groups; the owner panel itself shows the new status.
        await callback.answer("Maintenance OFF.")
    else:
        await callback.answer("Maintenance is already ON.")


@router.callback_query(F.data == "owner:emergency")
async def emergency_controls(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    await _show_owner_group_list_page(callback, db_session, "emergency")
    await callback.answer()


@router.callback_query(F.data.startswith("owner:emergency:page:"))
async def owner_emergency_groups_page(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        page = int(callback.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        await callback.answer("Invalid page.", show_alert=True)
        return
    await _show_owner_group_list_page(callback, db_session, "emergency", page)
    await callback.answer()


@router.callback_query(F.data.startswith("owner:emergency:"))
async def owner_emergency_toggle(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True); return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active.", show_alert=True); return
    security = await _owner_get_or_create(
        db_session, SecuritySettings, SecuritySettings.group_id == group_id, group_id=group_id,
    )
    security.emergency_mode = not bool(security.emergency_mode)
    await db_session.flush()
    await db_session.commit()
    status = "ON" if security.emergency_mode else "OFF"
    enabled = bool(security.emergency_mode)
    await callback.answer(f"Emergency lockdown {status} for {group.title}.", show_alert=True)
    await callback.message.edit_text(
        f"🚨 <b>EMERGENCY LOCKDOWN</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"👥 Group: <b>{escape(group.title)}</b>\n"
        f"Status: <b>{'🔴 ON' if enabled else '🟢 OFF'}</b>\n\n"
        f"{'⛔ Non-admin messages will be deleted.' if enabled else '✅ Normal messages are allowed.'}\n\n"
        "ALEXA must have <b>Delete Messages</b> permission in this group.",
        parse_mode="HTML", reply_markup=_emergency_detail_kb(group_id, enabled)
    )


@router.callback_query(F.data.startswith("owner:emergency_view:"))
async def owner_emergency_view(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        group_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid group.", show_alert=True)
        return
    group = await db_session.get(Group, group_id)
    if not group or not group.is_active:
        await callback.answer("Group is not active.", show_alert=True)
        return
    security = await db_session.scalar(select(SecuritySettings).where(SecuritySettings.group_id == group_id))
    enabled = bool(security and security.emergency_mode)
    await callback.message.edit_text(
        f"🚨 <b>EMERGENCY LOCKDOWN</b>\n━━━━━━━━━━━━━━━━━━\n"
        f"👥 Group: <b>{escape(group.title)}</b>\n"
        f"Status: <b>{'🔴 ON' if enabled else '🟢 OFF'}</b>\n\n"
        "ALEXA must have <b>Delete Messages</b> permission in this group.",
        parse_mode="HTML", reply_markup=_emergency_detail_kb(group_id, enabled)
    )
    await callback.answer("Status refreshed.")


@router.callback_query(F.data == "owner:menu")
async def owner_menu_back(callback: CallbackQuery, _: callable, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    await callback.message.edit_text(
        "💠 <b>ALEXA X</b>  <code>CYBER NEON PRO</code>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "👑 <b>OWNER ACCESS: VERIFIED</b>\n"
        "⚡ <b>ULTRA CONTROL DECK</b>\n\n"
        "📡 <b>CONTROL MODULES</b>\n"
        "Broadcast • Promotion • Global Controls • Statistics\n"
        "Groups • Referrals • Ban All • Settings\n"
        "Maintenance • User List • User Messages • Emergency Controls\n\n"
        "🔹 Select a module below. All owner controls are available directly in Telegram.",
        reply_markup=owner_kb(),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data == "owner:promotion")
async def start_group_promotion(callback: CallbackQuery, _: callable, state: FSMContext, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    await state.set_state(OwnerStates.waiting_group_promotion)
    await callback.message.answer(
        "📣 <b>OWNER GROUP PROMOTION</b>\n\n"
        "Send one message and ALEXA will copy it to every active group where Alexa is present. "
        "This owner promotion is separate from DM verification requests and channel publishing.\n\n"
        ""
        "Text, photos, videos and supported Telegram media can be copied.\n"
        "Send /cancel to stop.",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(OwnerStates.waiting_group_promotion)
async def process_group_promotion(message: Message, _: callable, db_session: AsyncSession, state: FSMContext, bot: Bot, **kwargs):
    if not is_owner(message.from_user.id) or message.chat.type != "private":
        await state.clear()
        return

    if (message.text or "").strip().lower() == "/cancel":
        await state.clear()
        await message.answer("📣 Global group message cancelled.")
        return

    groups = await get_live_groups(db_session, bot)
    if not groups:
        await state.clear()
        await message.answer("Alexa is not currently recorded in any active groups.")
        return

    registered_total = len(groups)
    # Do not trust stale is_active flags alone: verify ALEXA's current Telegram
    # membership, repair migrated IDs, and retire only confirmed unreachable rows.
    targets, unavailable, membership_check_deferred = await _verified_group_promotion_targets(bot, groups, db_session)

    sent = 0
    failed = []
    for initial_target_id, group in targets:
        group_name = group.title or str(group.id)
        if group.username:
            group_name = f"{group_name} (@{group.username})"
        target_id = int(group.telegram_chat_id or initial_target_id)
        delivered = False
        last_error = None
        migration_retried = False
        delivery_error_recorded = False

        for attempt in range(5):
            try:
                await _copy_owner_promotion_message(message, bot, target_id)
                delivered = True
                sent += 1
                break
            except TelegramRetryAfter as exc:
                last_error = exc
                wait_seconds = max(1, int(exc.retry_after)) + 1
                logger.warning(
                    "Owner group broadcast rate limited; retrying",
                    group_id=group.id,
                    target_chat_id=target_id,
                    group_title=group_name,
                    retry_after=wait_seconds,
                    attempt=attempt + 1,
                )
                if attempt < 4:
                    await asyncio.sleep(wait_seconds)
            except TelegramBadRequest as exc:
                last_error = exc
                migrated_id = _migrated_supergroup_id(exc)
                if migrated_id and migrated_id != target_id and not migration_retried:
                    group.telegram_chat_id = migrated_id
                    target_id = migrated_id
                    migration_retried = True
                    await db_session.commit()
                    logger.info(
                        "Updated migrated Telegram group delivery ID",
                        database_group_id=group.id,
                        telegram_chat_id=migrated_id,
                        group_title=group_name,
                    )
                    continue
                if _promotion_chat_is_gone(exc):
                    group.is_active = False
                    await db_session.commit()
                    unavailable.append((group_name, str(exc)[:180]))
                    delivery_error_recorded = True
                else:
                    failed.append((group_name, str(exc)[:180]))
                    delivery_error_recorded = True
                logger.warning(
                    "Owner group broadcast delivery failed",
                    group_id=group.id,
                    target_chat_id=target_id,
                    group_title=group_name,
                    error=str(exc),
                )
                break
            except TelegramForbiddenError as exc:
                last_error = exc
                if _promotion_chat_is_gone(exc):
                    group.is_active = False
                    await db_session.commit()
                    unavailable.append((group_name, str(exc)[:180]))
                    delivery_error_recorded = True
                else:
                    failed.append((group_name, str(exc)[:180]))
                    delivery_error_recorded = True
                break
            except Exception as exc:
                last_error = exc
                failed.append((group_name, str(exc)[:180]))
                delivery_error_recorded = True
                logger.warning(
                    "Owner group broadcast delivery failed",
                    group_id=group.id,
                    target_chat_id=target_id,
                    group_title=group_name,
                    error=str(exc),
                )
                break

        if not delivered and not delivery_error_recorded:
            failed.append((group_name, str(last_error)[:180] if last_error else "delivery failed"))

        await asyncio.sleep(0.05)

    await state.clear()

    details = []
    for name, reason in (unavailable + failed)[:15]:
        category = "Unavailable" if (name, reason) in unavailable else "Delivery failed"
        details.append(f"• {escape(name)} — <b>{category}:</b> <code>{escape(reason)}</code>")
    summary = (
        "📣 <b>GLOBAL GROUP MESSAGE REPORT</b>\n\n"
        f"📚 Registered active DB groups: <b>{registered_total}</b>\n"
        f"🔎 Membership confirmed: <b>{len(targets) - membership_check_deferred}</b>\n"
        f"🕒 Membership checks deferred: <b>{membership_check_deferred}</b>\n"
        f"🟢 Delivered: <b>{sent}</b>\n"
        f"🟠 Unavailable / no longer a member: <b>{len(unavailable)}</b>\n"
        f"🔴 Delivery failed: <b>{len(failed)}</b>"
    )
    if details:
        summary += "\n\n<b>Unavailable / failed groups (first 15):</b>\n" + "\n".join(details)
    if len(unavailable) + len(failed) > 15:
        summary += f"\n…and {len(unavailable) + len(failed) - 15} more."

    summary += (
        f"\n\nCompleted: "
        f"<code>{datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%Y-%m-%d %H:%M')}</code> IST"
    )
    await message.answer(summary, parse_mode="HTML")


async def _send_owner_dm_message(message: Message, user_id: int, reply_to_message_id: int | None = None):
    """Send text with original Telegram entities so links remain clickable."""
    if message.text is not None:
        kwargs = {
            "chat_id": user_id,
            "text": message.text,
            "entities": message.entities,
            "parse_mode": None,
            "disable_web_page_preview": False,
        }
        if reply_to_message_id is not None:
            kwargs["reply_parameters"] = ReplyParameters(message_id=reply_to_message_id, allow_sending_without_reply=True)
        return await message.bot.send_message(**kwargs)
    kwargs = {"chat_id": user_id}
    if reply_to_message_id is not None:
        kwargs["reply_parameters"] = ReplyParameters(message_id=reply_to_message_id, allow_sending_without_reply=True)
    return await message.copy_to(**kwargs)

@router.message(OwnerStates.waiting_broadcast)
async def process_broadcast(message: Message, _: callable, db_session: AsyncSession, state: FSMContext, **kwargs):
    if not is_owner(message.from_user.id):
        await state.clear()
        return
    if message.chat.type != "private":
        return
    if (message.text or "").strip().lower() == "/cancel":
        await state.clear(); await message.reply("DM broadcast cancelled."); return
    # Stream recipients in small chunks: never load the full DM audience into RAM.
    # Keep a conservative per-chat send interval as well as the requested pause
    # between batches. Telegram RetryAfter is authoritative and must be obeyed.
    users = await db_session.stream_scalars(
        select(User)
        .where(User.dm_started.is_(True), User.is_banned.is_(False))
        .order_by(User.id.asc())
        .execution_options(yield_per=25)
    )
    sent = failed = 0
    batch_number = 0
    try:
        async for batch in users.partitions(25):
            batch_number += 1
            for user in batch:
                attempts = 0
                while True:
                    try:
                        await _send_owner_dm_message(message, user.id)
                        sent += 1
                        break
                    except TelegramRetryAfter as exc:
                        attempts += 1
                        await asyncio.sleep(max(1.0, float(exc.retry_after)) + 1.0)
                        if attempts >= 3:
                            failed += 1
                            logger.warning(
                                "DM broadcast recipient skipped after repeated Telegram rate limits",
                                user_id=user.id,
                                retry_after=exc.retry_after,
                            )
                            break
                    except (TelegramForbiddenError, TelegramBadRequest) as exc:
                        failed += 1
                        logger.info("DM broadcast recipient unavailable", user_id=user.id, error=str(exc))
                        break
                    except Exception as exc:
                        failed += 1
                        logger.warning("DM broadcast delivery failed", user_id=user.id, error=str(exc))
                        break
                # Global pacing across recipients; avoid burst-sending 25 messages.
                await asyncio.sleep(1.1)
            if len(batch) == 25:
                await asyncio.sleep(random.uniform(3.0, 4.0))
    finally:
        await users.close()
    await state.clear()
    await message.reply(
        f"📨 <b>DM Broadcast Result</b>\\n\\nSent: <b>{sent}</b>\\nFailed: <b>{failed}</b>\\nBatches: <b>{batch_number}</b>",
        parse_mode="HTML",
    )


@router.callback_query(F.data == "owner:broadcast")
async def start_broadcast(callback: CallbackQuery, _: callable, state: FSMContext, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    await callback.message.answer("📨 <b>DM Broadcast</b>\nSend the message to every recorded user who has started ALEXA in private.\n\nSend /cancel to stop.", parse_mode="HTML")
    await state.set_state(OwnerStates.waiting_broadcast)
    await callback.answer()


async def load_maintenance_mode(session: AsyncSession) -> bool:
    """Restore the persistent owner maintenance switch during startup."""
    global _maintenance_mode, _ai_chat_enabled
    row = await session.get(GlobalSetting, "owner_maintenance_mode")
    _maintenance_mode = bool(row and row.value == "1")
    chat_row = await session.get(GlobalSetting, "owner_ai_chat_enabled")
    _ai_chat_enabled = bool(chat_row is None or chat_row.value != "0")
    set_chat_enabled(_ai_chat_enabled)
    return _maintenance_mode


def get_maintenance_mode() -> bool:
    return _maintenance_mode


@router.callback_query(F.data == "owner:inbox")
async def owner_inbox(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    rows = (await db_session.scalars(
        select(InboxMessage).order_by(desc(InboxMessage.created_at), desc(InboxMessage.id)).limit(500)
    )).all()
    latest_by_user = {}
    for row in rows:
        latest_by_user.setdefault(row.user_id, row)
    if not latest_by_user:
        await callback.message.edit_text(
            "📩 <b>USER MESSAGES</b>\n\nNo user messages have been received yet.",
            parse_mode="HTML", reply_markup=back_button_kb(None, "owner:menu")
        )
        await callback.answer()
        return
    builder = InlineKeyboardBuilder()
    for user_id in list(latest_by_user)[:40]:
        user = await db_session.get(User, user_id)
        if not user:
            continue
        unread = await db_session.scalar(select(func.count()).select_from(InboxMessage).where(
            InboxMessage.user_id == user_id, InboxMessage.is_read.is_(False)
        ))
        name = (user.first_name or "User")[:24]
        handle = f" @{user.username}" if user.username else ""
        label = f"{'🆕 ' + str(unread) + ' · ' if unread else ''}{name}{handle}"[:60]
        builder.button(text=label, callback_data=f"owner:inbox:{user_id}")
    builder.button(text="🗑️ Delete All Messages", callback_data="owner:inbox_delete_all_confirm")
    builder.button(text="🔄 Refresh", callback_data="owner:inbox")
    builder.button(text="◀️ Owner Panel", callback_data="owner:menu")
    builder.adjust(1)
    total_unread = await db_session.scalar(select(func.count()).select_from(InboxMessage).where(InboxMessage.is_read.is_(False)))
    await callback.message.edit_text(
        "📩 <b>USER MESSAGES</b>\n━━━━━━━━━━━━━━━━━━\n"
        f"👤 Conversations: <b>{len(latest_by_user)}</b>\n"
        f"🔔 Unread messages: <b>{total_unread or 0}</b>\n\n"
        "Choose a user to open their saved messages.",
        parse_mode="HTML", reply_markup=builder.as_markup()
    )
    await callback.answer()


@router.callback_query(F.data == "owner:inbox_delete_all_confirm")
async def owner_inbox_delete_all_confirm(callback: CallbackQuery, **kwargs):
    if not is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    builder = InlineKeyboardBuilder()
    builder.button(text="🗑️ YES, DELETE ALL", callback_data="owner:inbox_delete_all")
    builder.button(text="❌ Cancel", callback_data="owner:inbox")
    builder.adjust(1)
    await callback.message.edit_text(
        "⚠️ <b>DELETE ALL USER INBOX MESSAGES?</b>\n\n"
        "This permanently removes every saved message from the User Messages / Inbox history. "
        "It does not delete Telegram chats or messages, group inbox records, users, or any other bot data.\n\n"
        "Confirm only if you want to clear this saved inbox.",
        parse_mode="HTML",
        reply_markup=builder.as_markup(),
    )
    await callback.answer()


@router.callback_query(F.data == "owner:inbox_delete_all")
async def owner_inbox_delete_all(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        total = await db_session.scalar(select(func.count()).select_from(InboxMessage)) or 0
        if total:
            await db_session.execute(delete(InboxMessage))
            await db_session.commit()
        await callback.answer(f"Deleted {total} saved inbox message(s).", show_alert=True)
        await callback.message.edit_text(
            "📩 <b>USER MESSAGES</b>\n\n"
            f"✅ Cleared <b>{total}</b> saved inbox message(s).\n"
            "No Telegram messages, user accounts, group inbox records, or other bot data were changed.",
            parse_mode="HTML",
            reply_markup=back_button_kb(None, "owner:menu"),
        )
    except Exception as exc:
        await db_session.rollback()
        logger.warning("owner_inbox_delete_all_failed", error=str(exc))
        await callback.answer("Could not clear the inbox. No success was reported.", show_alert=True)


@router.callback_query(F.data.startswith("owner:inbox_delete:"))
async def owner_inbox_delete_message(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        _, _, user_id_text, inbox_id_text = callback.data.split(":")
        user_id, inbox_id = int(user_id_text), int(inbox_id_text)
    except (ValueError, IndexError):
        await callback.answer("Invalid message.", show_alert=True)
        return
    item = await db_session.get(InboxMessage, inbox_id)
    if not item or item.user_id != user_id:
        await callback.answer("Message already removed.", show_alert=True)
        return
    await db_session.delete(item)
    await db_session.commit()
    await _render_inbox_conversation(callback, db_session, user_id)
    await callback.answer("Message removed from Alexa inbox.")


async def _render_inbox_conversation(callback: CallbackQuery, db_session: AsyncSession, user_id: int):
    user = await db_session.get(User, user_id)
    if not user:
        await callback.answer("User not found.", show_alert=True)
        return
    messages = (await db_session.scalars(
        select(InboxMessage).where(InboxMessage.user_id == user_id)
        .order_by(desc(InboxMessage.created_at), desc(InboxMessage.id)).limit(10)
    )).all()
    for item in messages:
        item.is_read = True
    sender_name = escape(user.first_name or "User")
    sender_handle = f"@{escape(user.username)}" if user.username else "No username"
    lines = [
        "📩 <b>USER CHAT</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"👤 <b>{sender_name}</b>",
        f"🔗 {sender_handle}  •  🆔 <code>{user.id}</code>",
        "",
    ]
    if messages:
        for item in reversed(messages):
            body = (item.preview or f"[{item.content_type}]").strip()
            if item.content_type != "text" and not body:
                body = f"[{item.content_type}]"
            stamp = _format_inbox_timestamp(item.created_at)
            lines.append(f"<b>{sender_name}:</b>\n{escape(body[:900])}\n<code>{escape(stamp)}</code>\n")
    else:
        lines.append("No saved messages from this user.")
    lines.extend(["", f"Username: <code>{sender_handle}</code>", f"User ID: <code>{user.id}</code>"])
    builder = InlineKeyboardBuilder()
    for item in reversed(messages):
        builder.button(text=f"↩️ Reply to message #{item.id}", callback_data=f"owner:inbox_reply:{user_id}:{item.id}")
        builder.button(text=f"🗑️ Delete message #{item.id}", callback_data=f"owner:inbox_delete:{user_id}:{item.id}")
    builder.button(text="✉️ Send Direct Message", callback_data=f"owner:inbox_direct:{user_id}")
    builder.button(text="🔄 Refresh Messages", callback_data=f"owner:inbox:{user_id}")
    builder.button(text="◀️ All User Messages", callback_data="owner:inbox")
    builder.button(text="👑 Owner Panel", callback_data="owner:menu")
    builder.adjust(1)
    await callback.message.edit_text(
        "\n".join(lines)[:3900],
        parse_mode="HTML", reply_markup=builder.as_markup(), disable_web_page_preview=True
    )


@router.callback_query(F.data.startswith("owner:inbox:"))
async def owner_inbox_conversation(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        user_id = int(callback.data.rsplit(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Invalid user.", show_alert=True)
        return
    await _render_inbox_conversation(callback, db_session, user_id)
    await callback.answer("Messages refreshed.")


@router.callback_query(F.data.startswith("owner:inbox_reply:"))
async def owner_inbox_reply_start(callback: CallbackQuery, state: FSMContext, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        _, _, user_id_text, inbox_id_text = callback.data.split(":")
        user_id, inbox_id = int(user_id_text), int(inbox_id_text)
    except (ValueError, IndexError):
        await callback.answer("Invalid message.", show_alert=True)
        return
    item = await db_session.get(InboxMessage, inbox_id)
    if not item or item.user_id != user_id:
        await callback.answer("Message not found.", show_alert=True)
        return
    await state.set_state(OwnerStates.waiting_inbox_reply)
    await state.update_data(inbox_reply_user_id=user_id, inbox_reply_inbox_id=inbox_id)
    await callback.message.answer(
        f"↩️ Replying to message #{inbox_id} from user <code>{user_id}</code>.\n"
        "Send your reply now. It will be attached to that exact message in the user's chat.\n"
        "Send /cancel to stop.", parse_mode="HTML"
    )
    await callback.answer()


@router.message(OwnerStates.waiting_inbox_reply)
async def owner_inbox_reply_send(message: Message, state: FSMContext, db_session: AsyncSession, **kwargs):
    if not is_owner(message.from_user.id) or message.chat.type != "private":
        await state.clear()
        return
    if (message.text or "").strip().lower() == "/cancel":
        await state.clear()
        await message.reply("Reply cancelled.")
        return
    data = await state.get_data()
    try:
        user_id = int(data.get("inbox_reply_user_id"))
        inbox_id = int(data.get("inbox_reply_inbox_id"))
        item = await db_session.get(InboxMessage, inbox_id)
        if not item or item.user_id != user_id:
            await message.reply("❌ This inbox message no longer exists. Open the inbox and choose a message again.")
            await state.clear()
            return
        try:
            await _send_owner_dm_message(message, user_id, item.telegram_message_id)
            reply_mode = "as a reply to the selected message"
        except TelegramBadRequest as reply_exc:
            # A stale/unreplyable target must not prevent delivery of the actual text/link.
            logger.info("Owner inbox threaded reply fallback", error=str(reply_exc))
            await _send_owner_dm_message(message, user_id)
            reply_mode = "as a direct message"
        await message.reply(f"✅ Reply sent to user <code>{user_id}</code> through ALEXA ({reply_mode}).", parse_mode="HTML")
    except TelegramForbiddenError:
        await message.reply("❌ ALEXA cannot message this user. They may have blocked the bot.")
    except Exception as exc:
        logger.warning("Owner inbox reply failed", error=str(exc))
        await message.reply("❌ Could not deliver the reply. Check that the user has started ALEXA and has not blocked the bot.")
    finally:
        await state.clear()


@router.callback_query(F.data.startswith("owner:inbox_direct:"))
async def owner_inbox_direct_start(callback: CallbackQuery, state: FSMContext, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        user_id = int(callback.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        await callback.answer("Invalid user.", show_alert=True)
        return
    user = await db_session.get(User, user_id)
    if not user or not user.dm_started:
        await callback.answer("User has not started Alexa in DM.", show_alert=True)
        return
    await state.set_state(OwnerStates.waiting_inbox_direct)
    await state.update_data(inbox_direct_user_id=user_id)
    await callback.message.answer(
        f"✉️ Sending a direct message to <b>{escape(user.first_name or 'User')}</b> "
        f"(<code>{user_id}</code>).\nSend the text or media you want Alexa to deliver.\nSend /cancel to stop.",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(OwnerStates.waiting_inbox_direct)
async def owner_inbox_direct_send(message: Message, state: FSMContext, db_session: AsyncSession, **kwargs):
    if not is_owner(message.from_user.id) or message.chat.type != "private":
        await state.clear()
        return
    if (message.text or "").strip().lower() == "/cancel":
        await state.clear()
        await message.reply("Direct message cancelled.")
        return
    data = await state.get_data()
    try:
        user_id = int(data.get("inbox_direct_user_id"))
        user = await db_session.get(User, user_id)
        if not user or not user.dm_started:
            await message.reply("❌ This user has not started Alexa in DM, so Telegram does not allow Alexa to message them.")
            return
        await _send_owner_dm_message(message, user_id)
        await message.reply(f"✅ Direct message sent to {escape(user.first_name or 'the user')} (<code>{user_id}</code>) through Alexa.", parse_mode="HTML")
    except TelegramForbiddenError:
        await message.reply("❌ Alexa cannot message this user. They may have blocked the bot.")
    except Exception as exc:
        logger.warning("Owner inbox direct message failed", error=str(exc))
        await message.reply("❌ Could not deliver the message. Check that the user has started Alexa.")
    finally:
        await state.clear()



@router.callback_query(F.data == "owner:referrals")
async def owner_referrals(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return

    total = await db_session.scalar(select(func.count()).select_from(Referral)) or 0
    rewarded = await db_session.scalar(
        select(func.count()).select_from(Referral).where(Referral.reward_given.is_(True))
    ) or 0
    pending_count = await db_session.scalar(select(func.count()).select_from(AffiliateRequest).where(AffiliateRequest.status == "pending")) or 0
    pending = (await db_session.scalars(
        select(AffiliateRequest).where(AffiliateRequest.status == "pending")
        .order_by(AffiliateRequest.created_at.asc()).limit(12)
    )).all()
    top = (await db_session.execute(
        select(User, func.count(Referral.id).label("ref_count"))
        .join(Referral, Referral.referrer_id == User.id)
        .group_by(User.id).order_by(desc(func.count(Referral.id))).limit(5)
    )).all()

    lines = [
        "🎁 <b>REFERRALS & REWARDS</b>",
        f"Recorded referrals: <b>{format_number(total)}</b>",
        f"Rewards marked given: <b>{format_number(rewarded)}</b>",
        f"Pending Stars/Premium requests: <b>{format_number(pending_count)}</b>",
    ]
    if top:
        lines.extend(["", "<b>Top referrers</b>"])
        lines.extend(
            f"• {escape(user.first_name or 'User')} · <code>{user.id}</code> — {count}"
            for user, count in top
        )
    if pending:
        lines.extend(["", "<b>Pending requests</b>"])
        for item in pending:
            user = await db_session.get(User, item.user_id)
            name = escape(user.first_name if user else f"User {item.user_id}")
            kind = "Stars" if item.request_type == "stars" else "Telegram Premium"
            amount = f" · {item.requested_stars} Stars" if item.requested_stars else ""
            lines.append(f"• #{item.id} · {name} · {kind}{amount}")
    else:
        lines.extend(["", "No pending reward requests."])

    builder = InlineKeyboardBuilder()
    for item in pending:
        kind = "Stars" if item.request_type == "stars" else "Premium"
        builder.button(text=f"✅ Approve #{item.id} ({kind})", callback_data=f"owner:affiliate:{item.id}:approved")
        builder.button(text=f"❌ Reject #{item.id}", callback_data=f"owner:affiliate:{item.id}:rejected")
    builder.button(text="🔄 Refresh", callback_data="owner:referrals")
    builder.button(text="👑 Owner Panel", callback_data="owner:menu")
    builder.adjust(2, 2, 1, 1)
    await callback.message.edit_text("\n".join(lines), parse_mode="HTML", reply_markup=builder.as_markup())
    if not kwargs.get("_skip_callback_answer"):
        await callback.answer()


@router.callback_query(F.data.startswith("owner:affiliate:"))
async def owner_affiliate_review(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    try:
        _, _, request_id_text, status = callback.data.split(":", 3)
        request_id = int(request_id_text)
    except (ValueError, TypeError):
        await callback.answer("Invalid request.", show_alert=True)
        return
    if status not in {"approved", "rejected"}:
        await callback.answer("Invalid review status.", show_alert=True)
        return
    item = await db_session.get(AffiliateRequest, request_id)
    if not item or item.status != "pending":
        await callback.answer("Pending request not found.", show_alert=True)
        return
    item.status = status
    item.admin_reply = "Reviewed by the owner in Telegram Owner Panel"
    await db_session.commit()
    try:
        kind = "Stars" if item.request_type == "stars" else "Telegram Premium"
        await callback.bot.send_message(
            item.user_id,
            f"👑 Your {kind} reward request #{item.id} has been {status}. "
            + ("The owner will arrange the approved reward separately." if status == "approved" else "You can contact the owner if you need more information.")
        )
    except Exception as exc:
        logger.warning("Owner affiliate decision saved but user notification failed", request_id=item.id, error=str(exc))
    await callback.answer(f"Request #{request_id} {status}.", show_alert=True)
    await owner_referrals(callback, db_session, _skip_callback_answer=True)


@router.callback_query(F.data.startswith("owner:"))
async def owner_catch_all(callback: CallbackQuery, _: callable, **kwargs):
    if not is_owner(callback.from_user.id):
        await callback.answer("Not available.", show_alert=True)
        return
    await callback.answer("Feature unavailable.", show_alert=True)


