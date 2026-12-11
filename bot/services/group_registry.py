"""Telegram-backed reconciliation for Alexa's registered group records."""
import asyncio

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Group


def membership_is_live(member) -> bool:
    """Return whether Telegram's ChatMember response says the bot is still present."""
    raw_status = getattr(member, "status", "")
    status = str(getattr(raw_status, "value", raw_status))
    if status in {"left", "kicked"}:
        return False
    if status == "restricted" and getattr(member, "is_member", True) is False:
        return False
    return True


def _is_definitive_removal_error(error: Exception) -> bool:
    message = str(error).lower()
    return any(marker in message for marker in (
        "chat not found", "bot is not a member", "bot was kicked",
        "user not found", "kicked from",
    ))


async def get_live_groups(session: AsyncSession, bot) -> list[Group]:
    """Return groups confirmed by Telegram; retire only definite removals.

    Checks are concurrency-limited. Temporary/network/API errors do not mark
    a group inactive, preventing transient outages from deleting valid entries.
    """
    groups = list((await session.scalars(
        select(Group).where(Group.is_active.is_(True)).order_by(Group.title.asc())
    )).all())
    if not groups:
        return []

    me = await bot.get_me()
    semaphore = asyncio.Semaphore(8)
    removed_ids: set[int] = set()

    async def check(group: Group) -> bool:
        async with semaphore:
            try:
                member = await bot.get_chat_member(group.id, me.id)
            except TelegramForbiddenError:
                removed_ids.add(group.id)
                return False
            except TelegramBadRequest as exc:
                if _is_definitive_removal_error(exc):
                    removed_ids.add(group.id)
                    return False
                return True
            except Exception:
                return True
            if not membership_is_live(member):
                removed_ids.add(group.id)
                return False
            return True

    results = await asyncio.gather(*(check(group) for group in groups))
    if removed_ids:
        for group in groups:
            if group.id in removed_ids:
                group.is_active = False
        await session.commit()
    return [group for group, is_live in zip(groups, results) if is_live]
