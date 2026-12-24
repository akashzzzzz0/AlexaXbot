"""Shared, lightweight global shop-spending queries and HTML formatting."""
from html import escape

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import GameProfile, User


def _spender_order():
    return (User.total_stars_spent.desc(), User.total_coins_spent.desc(), User.id.asc())


async def get_top_spenders(session: AsyncSession, limit: int = 5):
    return (await session.scalars(
        select(User)
        .where(or_(User.total_stars_spent > 0, User.total_coins_spent > 0))
        .order_by(*_spender_order())
        .limit(max(1, int(limit)))
    )).all()


async def get_spender_rank(session: AsyncSession, user: User) -> int:
    stars = int(user.total_stars_spent or 0)
    coins = int(user.total_coins_spent or 0)
    ahead = await session.scalar(
        select(func.count()).select_from(User).where(
            or_(User.total_stars_spent > 0, User.total_coins_spent > 0),
            or_(
                User.total_stars_spent > stars,
                and_(User.total_stars_spent == stars, User.total_coins_spent > coins),
                and_(User.total_stars_spent == stars, User.total_coins_spent == coins, User.id < user.id),
            )
        )
    )
    return int(ahead or 0) + 1


def safe_name(user: User) -> str:
    return escape(user.first_name or user.username or str(user.id))


async def purchased_items_html(session: AsyncSession, user_id: int) -> str:
    profile = await session.get(GameProfile, user_id)
    if profile is None:
        return "No profile items yet."
    # Import the canonical shop catalog lazily to avoid handler import cycles.
    from bot.handlers.inline_shop import EMOJIS, ITEMS, _all_badges, _all_titles

    pieces = []
    owned_keys = list(profile.owned_items or [])
    for entry in owned_keys:
        if not isinstance(entry, str) or ":" not in entry:
            continue
        kind, key = entry.split(":", 1)
        if kind == "emoji" and key in EMOJIS:
            label, emoji_id, fallback, _ = EMOJIS[key]
            pieces.append(f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji> <b>{escape(label)}</b>')
        elif kind == "title" and key in _all_titles():
            pieces.append(escape(_all_titles()[key][0]))
        elif kind == "badge" and key in _all_badges():
            pieces.append(escape(_all_badges()[key][0]))
        elif kind == "item" and key in ITEMS:
            pieces.append(escape(ITEMS[key][0]))
        elif kind == "sticker":
            pieces.append("🎟️ <b>Sticker</b>")
    # Include emoji unlocks created before owned_items was introduced/populated.
    known_emoji_ids = {value[1] for key, value in EMOJIS.items()
                       if f"emoji:{key}" in owned_keys}
    for label, emoji_id, fallback, _ in EMOJIS.values():
        if emoji_id in (profile.owned_emojis or []) and emoji_id not in known_emoji_ids:
            pieces.append(f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji> <b>{escape(label)}</b>')
    return " · ".join(pieces) if pieces else "No profile items yet."


async def purchased_item_emojis_html(session: AsyncSession, user_id: int) -> str:
    """Return owned shop emoji icons only, ordered from highest to lowest price."""
    profile = await session.get(GameProfile, user_id)
    if profile is None:
        return ""
    from bot.handlers.inline_shop import EMOJIS

    owned_keys = set(profile.owned_items or [])
    owned_ids = set(profile.owned_emojis or [])
    owned = []
    for key, (_label, emoji_id, fallback, price) in EMOJIS.items():
        if f"emoji:{key}" in owned_keys or emoji_id in owned_ids:
            owned.append((price, f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'))
    owned.sort(key=lambda item: item[0], reverse=True)
    return "  ".join(icon for _price, icon in owned)


async def top_spender_box(session: AsyncSession) -> str:
    leaders = await get_top_spenders(session, 1)
    if not leaders:
        return ""
    leader = leaders[0]
    emoji = await purchased_item_emojis_html(session, leader.id)
    return (
        '\n<blockquote>👑 <b>Alexa Top Spender:</b> '
        f'<a href="tg://user?id={leader.id}"><b>{safe_name(leader)}</b></a>'
        f' {emoji} — /topspend</blockquote>'
    )
