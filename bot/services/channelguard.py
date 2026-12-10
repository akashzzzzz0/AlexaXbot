"""Redis-backed warning counters for Bio+Channel Analyser.

The SQL warning rows remain the durable audit/history source. Redis is the
fast counter; existing SQL rows seed a missing Redis key so deployments keep
their previous warning history during the upgrade.
"""
from sqlalchemy import delete, func, select

from bot.database.models import GroupMember, Warning


def channelguard_warning_key(group_id: int, user_id: int) -> str:
    return f"bio_warns:{int(group_id)}:{int(user_id)}"


async def next_channelguard_warning_count(redis_client, session, group_id: int, user_id: int) -> int:
    query = select(func.count()).select_from(Warning).where(
        Warning.group_id == group_id,
        Warning.user_id == user_id,
        Warning.reason.like("ChannelGuard:%"),
    )
    database_count = int(await session.scalar(query) or 0)
    if redis_client is not None:
        key = channelguard_warning_key(group_id, user_id)
        try:
            current = await redis_client.get(key)
            if current is None:
                await redis_client.set(key, database_count, nx=True)
            return int(await redis_client.incr(key))
        except Exception:
            # Redis outages must not disable moderation; SQL remains a safe
            # fallback and the next Redis-backed event rehydrates the counter.
            pass
    return database_count + 1


async def clear_channelguard_warning_records(session, group_id: int, user_id: int) -> int:
    """Clear only Bio+Channel warning rows; preserve unrelated moderation warnings."""
    count = int(await session.scalar(
        select(func.count()).select_from(Warning).where(
            Warning.group_id == group_id,
            Warning.user_id == user_id,
            Warning.reason.like("ChannelGuard:%"),
        )
    ) or 0)
    await session.execute(delete(Warning).where(
        Warning.group_id == group_id,
        Warning.user_id == user_id,
        Warning.reason.like("ChannelGuard:%"),
    ))
    member = await session.scalar(select(GroupMember).where(
        GroupMember.group_id == group_id,
        GroupMember.user_id == user_id,
    ))
    if member is not None and count:
        member.warn_count = max(0, (member.warn_count or 0) - count)
    await session.flush()
    return count


async def clear_channelguard_redis_counter(redis_client, group_id: int, user_id: int) -> None:
    if redis_client is None:
        return
    try:
        await redis_client.delete(channelguard_warning_key(group_id, user_id))
    except Exception:
        # The SQL warning history has already been reset by the caller. A
        # transient Redis failure should not undo an approval/verification.
        pass
