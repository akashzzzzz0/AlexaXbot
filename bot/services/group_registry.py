"""Shared database registry for Alexa's active group records."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Group


def membership_is_live(member) -> bool:
    """Return whether a Telegram ChatMember response says the bot is present."""
    raw_status = getattr(member, "status", "")
    status = str(getattr(raw_status, "value", raw_status))
    if status in {"left", "kicked"}:
        return False
    if status == "restricted" and getattr(member, "is_member", True) is False:
        return False
    return True


async def get_live_groups(session: AsyncSession, bot=None) -> list[Group]:
    """Return every active group already recorded in the database.

    The membership middleware maintains Group.is_active from Telegram updates.
    Do not re-check each chat here: a transient Telegram lookup/permission
    failure must never hide a database record from owner lists or retire it.
    The optional bot argument remains for backwards compatibility.
    """
    result = await session.scalars(
        select(Group)
        .where(Group.is_active.is_(True))
        .order_by(Group.title.asc(), Group.id.asc())
    )
    return list(result.all())


def paginate_groups(groups, page: int = 0, page_size: int = 8):
    """Return one stable page plus its normalized index and total page count."""
    if page_size < 1:
        raise ValueError("page_size must be at least 1")
    page_count = max(1, (len(groups) + page_size - 1) // page_size)
    page = max(0, min(int(page), page_count - 1))
    start = page * page_size
    return groups[start:start + page_size], page, page_count
