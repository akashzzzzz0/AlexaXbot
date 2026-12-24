"""Compact global shop-spending leaderboard; separate currencies remain explicit."""
from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from bot.database.models import User

router = Router(name="top_spend")

@router.message(Command("topspend"))
async def top_spend(message: Message, db_session: AsyncSession, **kwargs):
    rows = (await db_session.scalars(
        select(User)
        .where((User.total_stars_spent > 0) | (User.total_coins_spent > 0))
        .order_by(User.total_stars_spent.desc(), User.total_coins_spent.desc(), User.id.asc())
        .limit(10)
    )).all()
    if not rows:
        await message.answer("🏆 <b>TOP SPENDERS</b>\n\nNo shop purchases recorded yet.", parse_mode="HTML")
        return
    lines = ["🏆 <b>TOP SPENDERS</b>", "<i>Ranked by Stars spent, then Coins spent.</i>", ""]
    for rank, user in enumerate(rows, 1):
        name = (user.first_name or "User").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        lines.append(f"{rank}. <b>{name}</b> — ⭐ {int(user.total_stars_spent or 0):,} · 🪙 {int(user.total_coins_spent or 0):,}")
    await message.answer("\n".join(lines), parse_mode="HTML")
