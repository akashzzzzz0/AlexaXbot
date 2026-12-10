"""Enforce the group's persisted content-lock settings on incoming messages."""
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject
from sqlalchemy import select

from bot.database.models import GroupMember, SecuritySettings
from bot.services.security_service import check_content_lock_violations
import structlog

logger = structlog.get_logger()

LOCK_FIELDS = (
    "lock_text", "lock_links", "lock_photos", "lock_videos", "lock_gifs",
    "lock_audio", "lock_voice", "lock_documents", "lock_polls", "lock_games",
    "lock_bots", "lock_forwards", "lock_contacts", "lock_locations",
    "lock_stickers", "lock_inline", "lock_mentions", "lock_hashtags",
)


class ContentLockEnforcementMiddleware(BaseMiddleware):
    """Delete messages that violate enabled content locks, without changing anti-* rules."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, Message) or event.chat.type not in ("group", "supergroup"):
            return await handler(event, data)

        sender = getattr(event, "from_user", None)
        sender_chat = getattr(event, "sender_chat", None)
        bot = getattr(event, "bot", None)

        # ALEXA's own posts and anonymous administrator posts are never subject
        # to member content locks.
        if sender is not None and bot is not None and sender.id == getattr(bot, "id", None):
            return await handler(event, data)
        if sender_chat is not None and sender_chat.id == event.chat.id:
            return await handler(event, data)

        security = data.get("group_security")
        session = data.get("db_session")
        if security is not None and getattr(security, "group_id", event.chat.id) != event.chat.id:
            security = None
        if security is None:
            if session is None:
                logger.error(
                    "Content locks could not load group settings: database session missing",
                    group_id=event.chat.id,
                    message_id=event.message_id,
                )
                return await handler(event, data)
            try:
                security = await session.scalar(
                    select(SecuritySettings).where(SecuritySettings.group_id == event.chat.id)
                )
            except Exception as exc:
                logger.exception(
                    "Content-lock settings lookup failed",
                    group_id=event.chat.id,
                    message_id=event.message_id,
                    error=str(exc),
                )
                return await handler(event, data)

        if security is None or not any(bool(getattr(security, field, False)) for field in LOCK_FIELDS):
            return await handler(event, data)

        try:
            violations = check_content_lock_violations(event, security)
        except Exception as exc:
            logger.exception(
                "Content-lock scan failed",
                group_id=event.chat.id,
                message_id=event.message_id,
                error=str(exc),
            )
            return await handler(event, data)

        matched = [violation for violation in violations if violation.startswith("locked_")]
        if not matched:
            return await handler(event, data)

        # Approval bypasses only explicitly enabled link/media content locks.
        if sender is not None:
            try:
                from bot.handlers.moderation_commands import get_approved_permissions, filter_approved_violations
                permissions = await get_approved_permissions(
                    event.chat.id,
                    sender.id,
                    redis_client=getattr(bot, "_redis_client", None),
                    db_session=session,
                )
                matched = filter_approved_violations(matched, permissions)
            except Exception as exc:
                logger.warning(
                    "Could not load approved content permissions; enforcing content locks",
                    group_id=event.chat.id,
                    user_id=sender.id,
                    error=str(exc),
                )
        if not matched:
            return await handler(event, data)

        # Verify administrator exemptions only for messages that actually match
        # a lock. This avoids a Telegram API request for every ordinary message
        # while a group's locks are enabled.
        try:
            from bot.config import settings
            if sender is not None and settings.effective_owner_id and sender.id == settings.effective_owner_id:
                return await handler(event, data)
        except Exception:
            pass

        if sender is not None and bot is not None:
            try:
                membership = await bot.get_chat_member(event.chat.id, sender.id)
                status = getattr(membership.status, "value", membership.status)
                if status in ("administrator", "creator"):
                    return await handler(event, data)
            except Exception as exc:
                logger.warning(
                    "Could not verify sender admin status for content locks; enforcing enabled locks",
                    group_id=event.chat.id,
                    user_id=sender.id,
                    error=str(exc),
                )

        if getattr(event, "sticker", None) is not None and "locked_sticker" in matched and sender is not None:
            member = data.get("db_member")
            if member is None or getattr(member, "group_id", event.chat.id) != event.chat.id or getattr(member, "user_id", sender.id) != sender.id:
                member = None
            if member is None and session is not None:
                try:
                    member = await session.scalar(
                        select(GroupMember).where(
                            GroupMember.group_id == event.chat.id,
                            GroupMember.user_id == sender.id,
                        )
                    )
                except Exception as exc:
                    logger.warning(
                        "Could not load sticker-lock approval; applying sticker lock",
                        group_id=event.chat.id,
                        user_id=sender.id,
                        error=str(exc),
                    )
            if bool(getattr(member, "approved_sticker", False)):
                matched = [
                    violation for violation in check_content_lock_violations(
                        event, security, approved_sticker_user=True
                    )
                    if violation.startswith("locked_")
                ]

        if not matched:
            return await handler(event, data)

        try:
            await event.delete()
            logger.info(
                "Content lock deleted a message",
                group_id=event.chat.id,
                user_id=getattr(sender, "id", None),
                message_id=event.message_id,
                locks=matched,
                edited=bool(getattr(event, "edit_date", None)),
            )
        except Exception as exc:
            logger.error(
                "Content lock matched a message but Telegram deletion failed",
                group_id=event.chat.id,
                user_id=getattr(sender, "id", None),
                message_id=event.message_id,
                locks=matched,
                error=str(exc),
                hint="Make ALEXA an administrator with Delete Messages permission.",
            )
        # Do not pass a locked message into AI, filters, games, or other handlers,
        # even if Telegram rejected deletion because the bot lacks permissions.
        return None
