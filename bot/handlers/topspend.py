"""Global Alexa shop-spending hall of fame."""
from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import User
from bot.services.shop_spending import get_spender_rank, get_top_spenders, purchased_items_html, safe_name

router = Router(name="top_spend")

@router.message(Command("topspend"))
async def top_spend(message: Message, db_session: AsyncSession, db_user=None, **kwargs):
    rows = await get_top_spenders(db_session, 5)
    caller = db_user or await db_session.get(User, message.from_user.id)
    if caller is None:
        await message.answer("Open Alexa with /start before checking your spender rank.")
        return

    if not rows:
        await message.answer(
            "⚜️ <b>𝐀𝐋𝐄𝐗𝐀 𝐄𝐌𝐏𝐈𝐑𝐄 • 𝐑𝐎𝐘𝐀𝐋 𝐓𝐎𝐏 𝐒𝐏𝐄𝐍𝐃𝐄𝐑𝐒</b> ⚜️\n"
            "<i>Global Hall of Fame — Broadcasted Across All Groups!</i>\n"
            "◈━━━━━━━━━━━━━━━━━━━━━━◈\n\n"
            "No shop purchases recorded yet.\n"
            "🚫 <b>Your Status:</b> <code>Unranked</code> (<code>0 ⭐</code> • <code>0 Coins</code>)",
            parse_mode="HTML",
        )
        return

    blocks = [
        "⚜️ <b>𝐀𝐋𝐄𝐗𝐀 𝐄𝐌𝐏𝐈𝐑𝐄 • 𝐑𝐎𝐘𝐀𝐋 𝐓𝐎𝐏 𝐒𝐏𝐄𝐍𝐃𝐄𝐑𝐒</b> ⚜️",
        "<i>Global Hall of Fame — Broadcasted Across All Groups!</i>",
        "◈━━━━━━━━━━━━━━━━━━━━━━◈",
    ]
    labels = ("𝐕𝐈𝐏 𝐎𝐖𝐍𝐄𝐑", "𝐁𝐋𝐀𝐂𝐊 𝐂𝐀𝐑𝐃", "𝐑𝐎𝐘𝐀𝐋 𝐕𝐈𝐏")
    medals = ("👑", "🥈", "🥉")
    for rank, user in enumerate(rows[:3], 1):
        items = await purchased_items_html(db_session, user.id)
        block = (
            f"<blockquote>{medals[rank - 1]} <b>#{rank} • {safe_name(user)}</b> 〔 {labels[rank - 1]} 〕\n"
            f"💎 <code>{int(user.total_stars_spent or 0):,} ⭐</code>  |  "
            f"🪙 <code>{int(user.total_coins_spent or 0):,} Coins</code>\n"
            f"🏛️ {items}"
        )
        if rank == 1:
            block += "\n📡 <i>Fame: Featured on every user's /bal &amp; /shop!</i>"
        blocks.append(block + "</blockquote>")

    blocks.append("◈━━━━━━━━━━━━━━━━━━━━━━◈")
    for rank, user in enumerate(rows[3:5], 4):
        blocks.append(
            f"🔹 <b>#{rank} • {safe_name(user)}</b> — "
            f"<code>{int(user.total_stars_spent or 0):,} ⭐</code> • "
            f"<code>{int(user.total_coins_spent or 0):,} Coins</code>"
        )
    blocks.append("◈━━━━━━━━━━━━━━━━━━━━━━◈")

    rank = await get_spender_rank(db_session, caller)
    stars = int(caller.total_stars_spent or 0)
    coins = int(caller.total_coins_spent or 0)
    status = "VIP Elite" if rank <= 5 else "Unranked"
    to_beat = max(1, int(rows[0].total_stars_spent or 0) - stars + 1)
    blocks.append(
        f"🚫 <b>Your Status:</b> <code>{status} (#{rank})</code> "
        f"(<code>{stars:,} ⭐</code> • <code>{coins:,} Coins</code>)"
    )
    blocks.append(
        f"🔥 <i>Spend just <b>{to_beat:,} ⭐</b> in /shop to steal <b>#1</b> "
        " &amp; put YOUR name across all groups!</i>"
    )
    await message.answer("\n\n".join(blocks), parse_mode="HTML")
