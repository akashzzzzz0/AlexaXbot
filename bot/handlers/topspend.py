"""Global Alexa shop-spending hall of fame."""
from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import User
from bot.utils.display import format_coin_currency
from bot.services.shop_spending import (
    get_spender_rank,
    get_top_spenders,
    purchased_item_emojis_html,
    safe_name,
)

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
            "◈━━━━━━━━━━━━━━◈\n\n"
            "No shop purchases recorded yet.\n"
            "👤 <b>Your Rank:</b> <code>Unranked</code> (<code>0 ⭐</code> • <code>$0</code>)",
            parse_mode="HTML",
        )
        return

    blocks = [
        "⚜️ <b>𝐀𝐋𝐄𝐗𝐀 𝐄𝐌𝐏𝐈𝐑𝐄 • 𝐑𝐎𝐘𝐀𝐋 𝐓𝐎𝐏 𝐒𝐏𝐄𝐍𝐃𝐄𝐑𝐒</b> ⚜️",
        "<i>Global Hall of Fame — Broadcasted Across All Groups!</i>",
        "◈━━━━━━━━━━━━━━◈",
    ]
    medals = ("👑", "🥈", "🥉")
    tags = ("ᴠɪᴘ ᴏᴡɴᴇʀ", "ʙʟᴀᴄᴋ ᴄᴀʀᴅ", "ʀᴏʏᴀʟ ᴠɪᴘ")
    for rank, user in enumerate(rows[:3], 1):
        items = await purchased_item_emojis_html(db_session, user.id)
        block = (
            f'<blockquote>{medals[rank - 1]} '
            f'<a href="tg://user?id={user.id}"><b>{safe_name(user)}</b></a> '
            f'〔 {tags[rank - 1]} 〕\n'
            f"💎 <code>{int(user.total_stars_spent or 0):,} ⭐</code>  |  "
            f"🪙 <code>{format_coin_currency(user.total_coins_spent or 0)}</code>\n"
            f"🏛️ {items}"
        )
        if rank == 1:
            block += "\n📡 <i>Fame: Featured on every user's /bal &amp; /shop!</i>"
        blocks.append(block + "</blockquote>")

    blocks.append("◈━━━━━━━━━━━━━━◈")
    for rank, user in enumerate(rows[3:5], 4):
        blocks.append(
            f'🔹 <b>#{rank} •</b> <a href="tg://user?id={user.id}"><b>{safe_name(user)}</b></a> — '
            f"<code>{int(user.total_stars_spent or 0):,} ⭐</code> • "
            f"<code>{int(user.total_coins_spent or 0):,} Coins</code>"
        )
    blocks.append("◈━━━━━━━━━━━━━━◈")

    rank = await get_spender_rank(db_session, caller)
    stars = int(caller.total_stars_spent or 0)
    coins = int(caller.total_coins_spent or 0)
    to_beat = max(1, int(rows[0].total_stars_spent or 0) - stars + 1)
    blocks.append(
        f"👤 <b>Your Rank:</b> <code>#{rank}</code> "
        f"(<code>{stars:,} ⭐</code> • <code>{format_coin_currency(coins)}</code>)"
    )
    if rank == 1:
        blocks.append("👑 <i>You are ruling the VIP Throne! Keep flexing via /shop</i>")
    else:
        blocks.append(
            f"🔥 <i>Spend just <b>{to_beat:,} ⭐</b> in /shop to claim the VIP Throne!</i>"
        )
    await message.answer("\n\n".join(blocks), parse_mode="HTML")
