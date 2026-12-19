"""Isolated /ban, /mute and approval commands, separate from ChannelGuard."""
import json
import re
from datetime import datetime, timedelta, timezone
from html import escape
from types import SimpleNamespace

import structlog
from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import BigInteger, Boolean, Column, DateTime, Index, Integer, UniqueConstraint, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Base, User
from bot.services.moderation_service import ban_user, mute_user, unban_user, unmute_user

logger = structlog.get_logger()
router = Router(name="moderation_commands")

PERMISSION_FIELDS = ("spam", "bio_channel", "media", "flood")
PERMISSION_LABELS = {
    "spam": "🚫 Spam",
    "bio_channel": "🔗 Bio + Channel",
    "media": "🖼️ Media",
    "flood": "🌊 Flood",
}
_DURATION_RE = re.compile(
    r"(\d+)(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|w|wk|wks|week|weeks)",
    re.I,
)
_DURATION_UNITS = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
    "w": 604800, "wk": 604800, "wks": 604800, "week": 604800, "weeks": 604800,
}
_APPROVAL_CACHE_KEY = "approved_perms:{chat_id}:{user_id}"
_approval_redis_client = None


class ApprovedPermissions(Base):
    """Durable per-group approval state with four independent feature switches."""
    __tablename__ = "approved_permissions"
    __table_args__ = (
        UniqueConstraint("group_id", "user_id", name="uq_approved_permissions_group_user"),
        Index("ix_approved_permissions_group_user", "group_id", "user_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(BigInteger, nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    approved = Column(Boolean, nullable=False, default=True)
    bio_link = Column(Boolean, nullable=False, default=False)
    channel = Column(Boolean, nullable=False, default=False)
    chat_links = Column(Boolean, nullable=False, default=False)
    media = Column(Boolean, nullable=False, default=False)
    spam = Column(Boolean, nullable=False, default=False)
    bio_channel = Column(Boolean, nullable=False, default=False)
    flood = Column(Boolean, nullable=False, default=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


def parse_duration(value: str):
    """Parse 30s, 10m, 2h, 7d, 1w and compound forms such as 1h30m."""
    compact = re.sub(r"\s+", "", (value or "").strip().lower())
    if not compact:
        return None
    position = 0
    seconds = 0
    for match in _DURATION_RE.finditer(compact):
        if match.start() != position:
            return None
        seconds += int(match.group(1)) * _DURATION_UNITS[match.group(2).lower()]
        position = match.end()
    if position != len(compact) or seconds <= 0 or seconds > 366 * 86400:
        return None
    return seconds


def format_duration(seconds: int) -> str:
    remaining = int(seconds)
    parts = []
    for size, label in ((604800, "week"), (86400, "day"), (3600, "hour"), (60, "minute"), (1, "second")):
        amount, remaining = divmod(remaining, size)
        if amount:
            parts.append(f"{amount} {label}{'' if amount == 1 else 's'}")
    return " ".join(parts) or "0 seconds"


def _cache_key(chat_id: int, user_id: int) -> str:
    return _APPROVAL_CACHE_KEY.format(chat_id=chat_id, user_id=user_id)


def _permission_values(row=None) -> dict:
    return {field: bool(getattr(row, field, False)) if row else False for field in PERMISSION_FIELDS}


MEDIA_LOCK_VIOLATIONS = frozenset({
    "locked_photo", "locked_video", "locked_gif", "locked_voice",
    "locked_audio", "locked_document", "locked_sticker", "locked_poll",
})


def filter_approved_violations(violations, permissions):
    """Remove only the approved spam, media-lock, and flood violations."""
    allowed = set(violations)
    if permissions.get("spam"):
        allowed.discard("duplicate_spam")
    if permissions.get("flood"):
        allowed.discard("flood")
    if permissions.get("media"):
        allowed.difference_update(MEDIA_LOCK_VIOLATIONS)
    return [violation for violation in violations if violation in allowed]


async def _cache_permissions(redis_client, chat_id: int, user_id: int, row=None) -> None:
    if redis_client is None:
        return
    payload = {"approved": bool(row and row.approved), **_permission_values(row)}
    try:
        await redis_client.set(_cache_key(chat_id, user_id), json.dumps(payload, separators=(",", ":")))
    except Exception as exc:
        logger.warning("Approved-permissions Redis update failed", chat_id=chat_id, user_id=user_id, error=str(exc))


async def get_approved_permissions(
    chat_id: int,
    user_id: int,
    *,
    redis_client=None,
    db_session: AsyncSession | None = None,
) -> dict:
    """Return ON/OFF approval flags. Redis is the fast path; PostgreSQL is authoritative."""
    client = redis_client or _approval_redis_client
    key = _cache_key(chat_id, user_id)
    if client is not None:
        try:
            cached = await client.get(key)
            if cached:
                data = json.loads(cached)
                if data.get("approved"):
                    return {field: bool(data.get(field, False)) for field in PERMISSION_FIELDS}
                return {field: False for field in PERMISSION_FIELDS}
        except Exception as exc:
            logger.debug("Approval cache miss; falling back to SQL", error=str(exc))

    async def load(session):
        row = await session.scalar(select(ApprovedPermissions).where(
            ApprovedPermissions.group_id == chat_id,
            ApprovedPermissions.user_id == user_id,
            ApprovedPermissions.approved.is_(True),
        ))
        await _cache_permissions(client, chat_id, user_id, row)
        return _permission_values(row)

    if db_session is not None:
        return await load(db_session)
    from bot.database.connection import async_session_maker
    async with async_session_maker() as session:
        return await load(session)


def _status(member) -> str:
    value = getattr(member, "status", "")
    return str(getattr(value, "value", value)).lower()


async def _authorize_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
    member = await bot.get_chat_member(chat_id, user_id)
    status = _status(member)
    return status == "creator" or (
        status == "administrator" and bool(getattr(member, "can_restrict_members", False))
    )


def _parse_command_args(message: Message):
    parts = (message.text or "").split()
    args = parts[1:] if len(parts) > 1 else []
    silent = "-s" in args
    return [part for part in args if part != "-s"], silent


async def _resolve_target(message: Message, session: AsyncSession, args: list[str]):
    reply_user = getattr(getattr(message, "reply_to_message", None), "from_user", None)
    if reply_user is not None:
        return reply_user, args

    mention = next(
        (entity.user for entity in (message.entities or []) if entity.type == "text_mention" and entity.user),
        None,
    )
    if mention is not None:
        return mention, args[1:] if args else args

    if not args:
        return None, args
    identifier, remaining = args[0], args[1:]
    if identifier.startswith("@"):
        username = identifier[1:].strip().lower()
        if not username:
            return None, remaining
        target = await session.scalar(select(User).where(
            func.lower(func.replace(User.username, "@", "")) == username
        ))
        return target, remaining
    try:
        user_id = int(identifier)
    except ValueError:
        return None, remaining
    if user_id <= 0:
        return None, remaining
    return SimpleNamespace(id=user_id, first_name=f"User {user_id}", last_name=None, username=None), remaining


async def _verified_target(bot: Bot, chat_id: int, target):
    member = await bot.get_chat_member(chat_id, target.id)
    return getattr(member, "user", target), member


async def _ensure_user_record(session: AsyncSession, target) -> None:
    """Create the FK parent needed by the existing GroupMember moderation audit."""
    if await session.get(User, target.id) is not None:
        return
    candidate = User(
        id=target.id,
        telegram_id=target.id,
        first_name=getattr(target, "first_name", None) or f"User {target.id}",
        last_name=getattr(target, "last_name", None),
        username=getattr(target, "username", None),
        is_bot=bool(getattr(target, "is_bot", False)),
    )
    try:
        async with session.begin_nested():
            session.add(candidate)
            await session.flush()
    except IntegrityError:
        if await session.get(User, target.id) is None:
            raise


async def _target_protection_error(bot: Bot, target, member):
    me = await bot.get_me()
    if target.id == me.id:
        return "The bot cannot be moderated."
    if _status(member) in {"administrator", "creator"}:
        return "Administrators and the group owner cannot be moderated."
    return None


async def _prepare_command(message: Message, bot: Bot, session: AsyncSession):
    if message.chat.type not in {"group", "supergroup"}:
        await message.reply("This command can only be used in a group.")
        return None
    if message.from_user is None:
        await message.reply("An identifiable group administrator is required for this action.")
        return None
    try:
        authorized = await _authorize_admin(bot, message.chat.id, message.from_user.id)
    except Exception:
        await message.reply("Could not verify your group permissions. Please try again.")
        return None
    if not authorized:
        await message.reply("You must be a group administrator with Restrict Members permission to use this command.")
        return None
    args, silent = _parse_command_args(message)
    target, remaining = await _resolve_target(message, session, args)
    if target is None:
        await message.reply("Reply to a member or provide an @username or numeric user ID.")
        return None
    try:
        target, member = await _verified_target(bot, message.chat.id, target)
        protection_error = await _target_protection_error(bot, target, member)
        if protection_error is None:
            await _ensure_user_record(session, target)
    except Exception:
        await message.reply("I could not verify this user in the group. Please check the username or user ID.")
        return None
    if protection_error:
        await message.reply(protection_error)
        return None
    return target, remaining, silent, member


async def _delete_command(message: Message):
    try:
        await message.delete()
    except Exception as exc:
        logger.debug("Could not delete moderation command", chat_id=message.chat.id, error=str(exc))


async def _run_action(session: AsyncSession, action):
    try:
        succeeded = await action
        if not succeeded:
            await session.rollback()
            return False
        await session.commit()
        return True
    except Exception:
        await session.rollback()
        logger.exception("Moderation command failed")
        return False


def _mention(user) -> str:
    name = " ".join(x for x in (getattr(user, "first_name", None), getattr(user, "last_name", None)) if x)
    name = name or getattr(user, "username", None) or f"User {user.id}"
    return f'<a href="tg://user?id={user.id}">{escape(str(name))}</a>'


def _action_keyboard(action: str, user_id: int):
    label = "🔓 Unban" if action == "unban" else "🔊 Unmute"
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=label, callback_data=f"modcmd:{action}:{user_id}")
    ]])


def _approval_keyboard(row: ApprovedPermissions):
    items = [
        InlineKeyboardButton(
            text=f"{PERMISSION_LABELS[field]}: {'✅' if getattr(row, field, False) else '❌'}",
            callback_data=f"approved_perm:{row.user_id}:{field}",
        )
        for field in PERMISSION_FIELDS
    ]
    return InlineKeyboardMarkup(inline_keyboard=[items[:2], items[2:]])


@router.message(Command("ban"))
async def command_ban(message: Message, bot: Bot, db_session: AsyncSession, **kwargs):
    prepared = await _prepare_command(message, bot, db_session)
    if prepared is None:
        return
    target, args, silent, _ = prepared
    reason = " ".join(args).strip()
    if not await _run_action(db_session, ban_user(bot, db_session, message.chat.id, target.id, message.from_user.id, reason)):
        await message.reply("The ban could not be completed. Check the bot's Ban Users permission.")
        return
    await _delete_command(message)
    if silent:
        return
    text = f"🔨 {_mention(target)} (<code>{target.id}</code>) has been banned from the group."
    if reason:
        text += f" (Reason: {escape(reason)})"
    await message.answer(text, parse_mode="HTML", reply_markup=_action_keyboard("unban", target.id))


@router.message(Command("unban"))
async def command_unban(message: Message, bot: Bot, db_session: AsyncSession, **kwargs):
    prepared = await _prepare_command(message, bot, db_session)
    if prepared is None:
        return
    target, _, _, _ = prepared
    if not await _run_action(db_session, unban_user(bot, db_session, message.chat.id, target.id, message.from_user.id)):
        await message.reply("The unban could not be completed. Check the bot's Ban Users permission.")
        return
    await _delete_command(message)
    await message.answer(f"🔓 {_mention(target)} has been unbanned.", parse_mode="HTML")


@router.message(Command("mute"))
async def command_mute(message: Message, bot: Bot, db_session: AsyncSession, **kwargs):
    prepared = await _prepare_command(message, bot, db_session)
    if prepared is None:
        return
    target, args, silent, _ = prepared
    duration = parse_duration(args[0]) if args else None
    reason = " ".join(args[1:] if duration is not None else args).strip()
    if not await _run_action(db_session, mute_user(
        bot, db_session, message.chat.id, target.id, message.from_user.id, duration, reason
    )):
        await message.reply("The mute could not be completed. Check the bot's Restrict Members permission.")
        return
    await _delete_command(message)
    if silent:
        return
    duration_text = f" for {format_duration(duration)}" if duration else " permanently"
    text = f"🔇 {_mention(target)} (<code>{target.id}</code>) has been muted{duration_text}."
    if reason:
        text += f" (Reason: {escape(reason)})"
    await message.answer(text, parse_mode="HTML", reply_markup=_action_keyboard("unmute", target.id))


@router.message(Command("unmute"))
async def command_unmute(message: Message, bot: Bot, db_session: AsyncSession, **kwargs):
    prepared = await _prepare_command(message, bot, db_session)
    if prepared is None:
        return
    target, _, _, _ = prepared
    if not await _run_action(db_session, unmute_user(bot, db_session, message.chat.id, target.id, message.from_user.id)):
        await message.reply("The unmute could not be completed. Check the bot's Restrict Members permission.")
        return
    await _delete_command(message)
    await message.answer(f"🔊 {_mention(target)} has been unmuted.", parse_mode="HTML")


@router.message(Command("approve"))
async def command_approve(message: Message, bot: Bot, db_session: AsyncSession, **kwargs):
    global _approval_redis_client
    prepared = await _prepare_command(message, bot, db_session)
    if prepared is None:
        return
    target, _, _, target_member = prepared
    _approval_redis_client = getattr(bot, "_redis_client", None)
    row = await db_session.scalar(select(ApprovedPermissions).where(
        ApprovedPermissions.group_id == message.chat.id,
        ApprovedPermissions.user_id == target.id,
    ))
    if row is None:
        row = ApprovedPermissions(group_id=message.chat.id, user_id=target.id, approved=True)
        try:
            async with db_session.begin_nested():
                db_session.add(row)
                await db_session.flush()
        except IntegrityError:
            row = await db_session.scalar(select(ApprovedPermissions).where(
                ApprovedPermissions.group_id == message.chat.id,
                ApprovedPermissions.user_id == target.id,
            ))
    row.approved = True
    try:
        if _status(target_member) == "restricted":
            if not await unmute_user(bot, db_session, message.chat.id, target.id, message.from_user.id):
                raise RuntimeError("Could not restore the member's chat permissions.")
        await db_session.commit()
    except Exception as exc:
        await db_session.rollback()
        logger.warning("Could not approve member", chat_id=message.chat.id, user_id=target.id, error=str(exc))
        await message.reply("The approval could not be saved. Please try again.")
        return
    await _cache_permissions(_approval_redis_client, message.chat.id, target.id, row)
    await _delete_command(message)
    await message.answer(
        f"✅ {_mention(target)} — Approved Permissions (Only toggled ON features are allowed):",
        parse_mode="HTML",
        reply_markup=_approval_keyboard(row),
    )


@router.message(Command("unapprove"))
async def command_unapprove(message: Message, bot: Bot, db_session: AsyncSession, **kwargs):
    global _approval_redis_client
    prepared = await _prepare_command(message, bot, db_session)
    if prepared is None:
        return
    target, _, _, _ = prepared
    _approval_redis_client = getattr(bot, "_redis_client", None)
    row = await db_session.scalar(select(ApprovedPermissions).where(
        ApprovedPermissions.group_id == message.chat.id,
        ApprovedPermissions.user_id == target.id,
    ))
    if row is None or not row.approved:
        await message.reply("This member does not have an active approval.")
        return
    try:
        await db_session.delete(row)
        await db_session.commit()
    except Exception as exc:
        await db_session.rollback()
        logger.warning("Could not revoke member approval", chat_id=message.chat.id, user_id=target.id, error=str(exc))
        await message.reply("The approval could not be revoked. Please try again.")
        return
    if _approval_redis_client is not None:
        try:
            await _approval_redis_client.delete(_cache_key(message.chat.id, target.id))
        except Exception:
            await _cache_permissions(_approval_redis_client, message.chat.id, target.id, None)
    await _delete_command(message)
    await message.answer(f"🚫 {_mention(target)}'s approval has been revoked.", parse_mode="HTML")


async def _callback_admin_check(callback: CallbackQuery, require_restrict=False) -> bool:
    if callback.message is None or callback.message.chat.type not in {"group", "supergroup"}:
        await callback.answer("This control is only available in a group.", show_alert=True)
        return False
    try:
        member = await callback.bot.get_chat_member(callback.message.chat.id, callback.from_user.id)
        status = _status(member)
        allowed = status in {"administrator", "creator"}
        if require_restrict:
            allowed = status == "creator" or (
                status == "administrator" and bool(getattr(member, "can_restrict_members", False))
            )
        if not allowed:
            await callback.answer("Only authorized group administrators can use this control.", show_alert=True)
            return False
        return True
    except Exception:
        await callback.answer("Could not verify your administrator permissions.", show_alert=True)
        return False


@router.callback_query(F.data.startswith("modcmd:"))
async def moderation_action_callback(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    if not await _callback_admin_check(callback, require_restrict=True):
        return
    try:
        _, action, raw_user_id = (callback.data or "").split(":", 2)
        user_id = int(raw_user_id)
    except (ValueError, TypeError):
        await callback.answer("Invalid moderation action.", show_alert=True)
        return
    chat_id = callback.message.chat.id
    try:
        target, member = await _verified_target(
            callback.bot, chat_id, SimpleNamespace(id=user_id, first_name=f"User {user_id}")
        )
        protection_error = await _target_protection_error(callback.bot, target, member)
        if protection_error:
            await callback.answer(protection_error, show_alert=True)
            return
        if action == "unban":
            success = await unban_user(callback.bot, db_session, chat_id, user_id, callback.from_user.id)
        elif action == "unmute":
            success = await unmute_user(callback.bot, db_session, chat_id, user_id, callback.from_user.id)
        else:
            await callback.answer("Unknown moderation action.", show_alert=True)
            return
        if not success:
            await db_session.rollback()
            await callback.answer("The action could not be completed.", show_alert=True)
            return
        await db_session.commit()
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.answer("Action completed.")
    except Exception as exc:
        await db_session.rollback()
        logger.warning("Moderation action button failed", chat_id=chat_id, user_id=user_id, action=action, error=str(exc))
        await callback.answer("The action could not be completed.", show_alert=True)


@router.callback_query(F.data.startswith("approved_perm:"))
async def toggle_approved_permission(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    global _approval_redis_client
    if not await _callback_admin_check(callback):
        return
    try:
        _, raw_user_id, field = (callback.data or "").split(":", 2)
        user_id = int(raw_user_id)
        if field not in PERMISSION_FIELDS:
            raise ValueError("Unknown permission.")
    except (ValueError, TypeError):
        await callback.answer("Invalid permission control.", show_alert=True)
        return
    chat_id = callback.message.chat.id
    row = await db_session.scalar(select(ApprovedPermissions).where(
        ApprovedPermissions.group_id == chat_id,
        ApprovedPermissions.user_id == user_id,
        ApprovedPermissions.approved.is_(True),
    ))
    if row is None:
        await callback.answer("This approval is no longer active.", show_alert=True)
        return
    setattr(row, field, not bool(getattr(row, field, False)))
    try:
        await db_session.commit()
    except Exception as exc:
        await db_session.rollback()
        logger.warning("Could not update approved permission", chat_id=chat_id, user_id=user_id, field=field, error=str(exc))
        await callback.answer("Could not save this permission. Please try again.", show_alert=True)
        return
    _approval_redis_client = getattr(callback.bot, "_redis_client", None)
    await _cache_permissions(_approval_redis_client, chat_id, user_id, row)
    try:
        user = await callback.bot.get_chat(user_id)
        mention = _mention(user)
    except Exception:
        mention = f'<a href="tg://user?id={user_id}">User {user_id}</a>'
    await callback.message.edit_text(
        f"✅ {mention} — Approved Permissions (Only toggled ON features are allowed):",
        parse_mode="HTML",
        reply_markup=_approval_keyboard(row),
    )
    await callback.answer("Permission updated.")
