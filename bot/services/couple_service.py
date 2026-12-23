"""Small DB-only helpers for reciprocal couple relationships."""
from html import escape

from bot.database.models import Couple, User


def make_couple_rows(user_id: int, partner_id: int):
    """Create the two reciprocal rows; uniqueness guarantees one partner per user."""
    if int(user_id) == int(partner_id):
        raise ValueError("A user cannot be their own partner")
    return (
        Couple(user_id=int(user_id), partner_id=int(partner_id)),
        Couple(user_id=int(partner_id), partner_id=int(user_id)),
    )


def format_user_mention(user) -> str:
    """Return an HTML-safe Telegram mention for a stored user."""
    return f'<a href="tg://user?id={int(user.id)}">{escape(user.first_name or "Player")}</a>'


async def get_couple_partner(session, user_id: int):
    relationship = await session.get(Couple, int(user_id))
    if relationship is None:
        return None
    return await session.get(User, relationship.partner_id)
