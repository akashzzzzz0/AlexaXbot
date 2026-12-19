from datetime import datetime, timedelta, timezone
from typing import Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_, func, delete
from sqlalchemy.exc import IntegrityError
from aiogram import Bot
from aiogram.types import ChatPermissions
from bot.database.models import (
    GroupMember, Warning, UserNote, ActionLog, GroupSettings
)
import structlog
from html import escape as html_escape

logger = structlog.get_logger()

async def _get_or_create_group_member(session: AsyncSession, group_id: int, user_id: int) -> GroupMember:
    member = await session.scalar(
        select(GroupMember).where(
            GroupMember.group_id == group_id,
            GroupMember.user_id == user_id,
        )
    )
    if member is not None:
        return member
    candidate = GroupMember(group_id=group_id, user_id=user_id)
    try:
        async with session.begin_nested():
            session.add(candidate)
            await session.flush()
        return candidate
    except IntegrityError:
        member = await session.scalar(
            select(GroupMember).where(
                GroupMember.group_id == group_id,
                GroupMember.user_id == user_id,
            )
        )
        if member is None:
            raise
        return member



FULL_PERMISSIONS = ChatPermissions(
    can_send_messages=True,
    can_send_audios=True,
    can_send_documents=True,
    can_send_photos=True,
    can_send_videos=True,
    can_send_video_notes=True,
    can_send_voice_notes=True,
    can_send_polls=True,
    can_send_other_messages=True,
    can_add_web_page_previews=True,
    can_change_info=False,
    can_invite_users=True,
    can_pin_messages=False,
)

MUTED_PERMISSIONS = ChatPermissions(
    can_send_messages=False,
    can_send_audios=False,
    can_send_documents=False,
    can_send_photos=False,
    can_send_videos=False,
    can_send_video_notes=False,
    can_send_voice_notes=False,
    can_send_polls=False,
    can_send_other_messages=False,
)


async def log_action(
    session: AsyncSession,
    group_id: int,
    action: str,
    user_id: Optional[int] = None,
    admin_id: Optional[int] = None,
    details: Optional[dict] = None,
    message_id: Optional[int] = None,
) -> None:
    log = ActionLog(
        group_id=group_id,
        user_id=user_id,
        admin_id=admin_id,
        action=action,
        details=details,
        message_id=message_id,
    )
    session.add(log)



async def _announce_automatic_action(
    bot: Bot,
    group_id: int,
    user_id: int,
    action: str,
    reason: str,
    duration: Optional[int] = None,
) -> None:
    """Post a clear audit message when ALEXA automatically mutes or bans a member."""
    try:
        target_name = f"User {user_id}"
        try:
            target_user = await bot.get_chat(user_id)
            target_name = (
                getattr(target_user, "full_name", None)
                or getattr(target_user, "first_name", None)
                or target_name
            )
        except Exception:
            pass
        target = f'<a href="tg://user?id={user_id}">{html_escape(str(target_name))}</a> (<code>{user_id}</code>)'
        reason_text = html_escape((reason or "").strip() or "No reason provided")
        if action == "mute":
            if duration and duration > 0:
                minutes = duration // 60
                if minutes >= 60 and minutes % 60 == 0:
                    duration_text = f"{minutes // 60} hour(s)"
                elif minutes >= 60:
                    duration_text = f"{minutes // 60} hour(s) {minutes % 60} minute(s)"
                else:
                    duration_text = f"{max(1, minutes)} minute(s)"
            else:
                duration_text = "Indefinite"
            heading = "🔇 MEMBER MUTED BY ALEXA"
        else:
            duration_text = "Permanent until an admin unbans the member"
            heading = "🚫 MEMBER BANNED BY ALEXA"
        await bot.send_message(
            group_id,
            f"<b>{heading}</b>\n"
            f"👤 Member: {target}\n"
            f"📝 Full reason: <code>{reason_text}</code>\n"
            f"⏳ Duration: <b>{html_escape(duration_text)}</b>",
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception as exc:
        logger.warning(
            "Could not post automatic moderation reason",
            group_id=group_id,
            user_id=user_id,
            action=action,
            error=str(exc),
        )


def _should_announce_automatic_action(bot: Bot, admin_id: int, reason: str) -> bool:
    # Automated protection paths use the bot's own ID. Warning-limit escalations
    # are triggered by a moderator's warning but enforced automatically by ALEXA.
    return admin_id == getattr(bot, "id", None) or (reason or "").strip() in {
        "Max warnings reached",
        "Warning limit reached",
    }


async def _notify_missing_moderation_permission(
    bot: Bot, group_id: int, action: str, detail: str = "",
) -> None:
    """Tell group admins when Alexa cannot safely perform a moderation action."""
    action_label = "ban" if action == "ban" else "mute"
    required_permission = "Ban Users / Restrict Members"
    detail_text = f" Details: {html_escape(detail)}" if detail else ""
    try:
        await bot.send_message(
            group_id,
            "⚠️ <b>Admin notice:</b> Alexa cannot perform this "
            f"{action_label} because it does not have the required "
            f"<b>{required_permission}</b> administrator permission. "
            "No action was applied. Please update Alexa's admin rights."
            f"{detail_text}",
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception as exc:
        logger.warning(
            "Could not notify group about missing moderation permission",
            group_id=group_id,
            action=action,
            error=str(exc),
        )


async def _has_moderation_permission(bot: Bot, group_id: int, action: str) -> bool:
    """Only allow ban/mute attempts after Telegram confirms Alexa has the right."""
    try:
        bot_member = await bot.get_chat_member(group_id, bot.id)
    except Exception as exc:
        logger.warning(
            "Could not verify Alexa's moderation permissions; refusing action",
            group_id=group_id,
            action=action,
            error=str(exc),
        )
        await _notify_missing_moderation_permission(bot, group_id, action)
        return False

    status = getattr(bot_member, "status", None)
    status = getattr(status, "value", status)
    if status == "creator":
        return True

    has_permission = (
        status == "administrator"
        and bool(getattr(bot_member, "can_restrict_members", False))
    )
    if not has_permission:
        await _notify_missing_moderation_permission(bot, group_id, action)
        logger.warning(
            "Alexa lacks required administrator permission; moderation action skipped",
            group_id=group_id,
            action=action,
            status=status,
        )
    return has_permission


async def ban_user(
    bot: Bot,
    session: AsyncSession,
    group_id: int,
    user_id: int,
    admin_id: int,
    reason: str = "",
    until: Optional[datetime] = None,
) -> bool:
    try:
        if not await _has_moderation_permission(bot, group_id, "ban"):
            return False
        await bot.ban_chat_member(
            chat_id=group_id,
            user_id=user_id,
            until_date=until,
        )
        member = await session.scalar(
            select(GroupMember).where(
                and_(GroupMember.group_id == group_id, GroupMember.user_id == user_id)
            )
        )
        if member is None:
            # Manual /ban can target a verified group member who has never
            # generated a GroupMember row. Persist the ban state for owner
            # activity/member filters instead of recording only an ActionLog.
            member = await _get_or_create_group_member(session, group_id, user_id)
        member.is_banned = True
        member.ban_reason = reason
        await log_action(session, group_id, "ban", user_id, admin_id, {"reason": reason})
        if _should_announce_automatic_action(bot, admin_id, reason):
            await _announce_automatic_action(bot, group_id, user_id, "ban", reason)
        return True
    except Exception as e:
        logger.error("Ban failed", error=str(e), user_id=user_id, group_id=group_id)
        return False


async def unban_user(
    bot: Bot,
    session: AsyncSession,
    group_id: int,
    user_id: int,
    admin_id: int,
) -> bool:
    try:
        await bot.unban_chat_member(chat_id=group_id, user_id=user_id, only_if_banned=True)
        member = await session.scalar(
            select(GroupMember).where(
                and_(GroupMember.group_id == group_id, GroupMember.user_id == user_id)
            )
        )
        if member:
            member.is_banned = False
            member.ban_reason = None
        await log_action(session, group_id, "unban", user_id, admin_id)
        return True
    except Exception as e:
        logger.error("Unban failed", error=str(e))
        return False


async def kick_user(
    bot: Bot,
    session: AsyncSession,
    group_id: int,
    user_id: int,
    admin_id: int,
    reason: str = "",
) -> bool:
    try:
        await bot.ban_chat_member(chat_id=group_id, user_id=user_id)
        await bot.unban_chat_member(chat_id=group_id, user_id=user_id)
        await log_action(session, group_id, "kick", user_id, admin_id, {"reason": reason})
        return True
    except Exception as e:
        logger.error("Kick failed", error=str(e))
        return False


async def mute_user(
    bot: Bot,
    session: AsyncSession,
    group_id: int,
    user_id: int,
    admin_id: int,
    duration: Optional[int] = None,
    reason: str = "",
) -> bool:
    try:
        # Refuse the action unless Telegram confirms Alexa has live permission.
        if not await _has_moderation_permission(bot, group_id, "mute"):
            return False
        target_member = await bot.get_chat_member(group_id, user_id)
        if getattr(target_member, "status", None) in ("administrator", "creator"):
            logger.warning("Mute unavailable: target is a group administrator", group_id=group_id, user_id=user_id)
            return False

        until = None
        until_dt = None
        if duration and duration > 0:
            until_dt = datetime.now(timezone.utc) + timedelta(seconds=duration)
            until = until_dt
        await bot.restrict_chat_member(
            chat_id=group_id,
            user_id=user_id,
            permissions=MUTED_PERMISSIONS,
            until_date=until,
        )
        member = await _get_or_create_group_member(session, group_id, user_id)
        member.is_muted = True
        member.mute_until = until_dt
        await log_action(session, group_id, "mute", user_id, admin_id, {"duration": duration, "reason": reason})
        if _should_announce_automatic_action(bot, admin_id, reason):
            await _announce_automatic_action(bot, group_id, user_id, "mute", reason, duration)
        return True
    except Exception as e:
        logger.error("Mute failed", error=str(e))
        return False


async def unmute_user(
    bot: Bot,
    session: AsyncSession,
    group_id: int,
    user_id: int,
    admin_id: int,
) -> bool:
    try:
        # Explicitly restore the standard send permissions after a mute.
        # Using the group's default ChatPermissions here can leave some fields
        # unset/false and accidentally keep the member restricted.
        await bot.restrict_chat_member(
            chat_id=group_id,
            user_id=user_id,
            permissions=FULL_PERMISSIONS,
        )
        member = await session.scalar(
            select(GroupMember).where(
                and_(GroupMember.group_id == group_id, GroupMember.user_id == user_id)
            )
        )
        if member:
            member.is_muted = False
            member.mute_until = None
        await log_action(session, group_id, "unmute", user_id, admin_id)
        await session.flush()
        return True
    except Exception as e:
        logger.error("Unmute failed", error=str(e), user_id=user_id, group_id=group_id, admin_id=admin_id)
        return False


async def warn_user(
    session: AsyncSession,
    group_id: int,
    user_id: int,
    admin_id: int,
    reason: str = "",
    max_warns: int = 3,
) -> tuple[int, bool]:
    warning = Warning(
        group_id=group_id,
        user_id=user_id,
        admin_id=admin_id,
        reason=reason,
    )
    session.add(warning)
    member = await session.scalar(
        select(GroupMember).where(
            and_(GroupMember.group_id == group_id, GroupMember.user_id == user_id)
        )
    )
    if member:
        member.warn_count = (member.warn_count or 0) + 1
        warn_count = member.warn_count
    else:
        warn_count_result = await session.scalar(
            select(func.count()).where(
                and_(Warning.group_id == group_id, Warning.user_id == user_id)
            )
        )
        warn_count = warn_count_result or 1
    await log_action(session, group_id, "warn", user_id, admin_id, {"reason": reason})
    return warn_count, warn_count >= max_warns


async def unwarn_user(
    session: AsyncSession,
    group_id: int,
    user_id: int,
) -> bool:
    latest = await session.scalar(
        select(Warning)
        .where(and_(Warning.group_id == group_id, Warning.user_id == user_id))
        .order_by(Warning.created_at.desc())
    )
    if not latest:
        return False
    await session.delete(latest)
    member = await session.scalar(
        select(GroupMember).where(
            and_(GroupMember.group_id == group_id, GroupMember.user_id == user_id)
        )
    )
    if member and member.warn_count > 0:
        member.warn_count -= 1
    return True


async def get_user_warnings(session: AsyncSession, group_id: int, user_id: int) -> list:
    result = await session.execute(
        select(Warning)
        .where(and_(Warning.group_id == group_id, Warning.user_id == user_id))
        .order_by(Warning.created_at.desc())
    )
    return result.scalars().all()


async def add_note(
    session: AsyncSession,
    group_id: int,
    user_id: int,
    admin_id: int,
    note: str,
) -> None:
    n = UserNote(group_id=group_id, user_id=user_id, admin_id=admin_id, note=note)
    session.add(n)


async def get_notes(session: AsyncSession, group_id: int, user_id: int) -> list:
    result = await session.execute(
        select(UserNote)
        .where(and_(UserNote.group_id == group_id, UserNote.user_id == user_id))
        .order_by(UserNote.created_at.desc())
    )
    return result.scalars().all()


async def get_user_history(session: AsyncSession, group_id: int, user_id: int) -> dict:
    from bot.database.models import GroupMember
    member = await session.scalar(
        select(GroupMember).where(
            and_(GroupMember.group_id == group_id, GroupMember.user_id == user_id)
        )
    )
    logs = await session.execute(
        select(ActionLog)
        .where(and_(ActionLog.group_id == group_id, ActionLog.user_id == user_id))
        .order_by(ActionLog.created_at.desc())
        .limit(20)
    )
    warnings = await get_user_warnings(session, group_id, user_id)
    return {
        "member": member,
        "logs": logs.scalars().all(),
        "warnings": warnings,
    }
