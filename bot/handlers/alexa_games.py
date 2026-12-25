"""ALEXA virtual coin game commands."""
import random
import secrets
from io import BytesIO
from datetime import datetime, timedelta, timezone
from html import escape
from aiogram import Router, F
from aiogram.types import BufferedInputFile, Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, LabeledPrice, PreCheckoutQuery
from aiogram.filters import Command
from sqlalchemy import select, desc, func, update, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from bot.config import settings
from bot.database.models import User, Wallet, Transaction, Economy, GameProfile, UserShopItem, ShopItem, EliteProfile, ProtectionReminder
from bot.services.user_service import get_or_create_wallet, get_or_create_economy, add_xp
from bot.services.couple_service import get_couple_partner, format_user_mention
from bot.services.economy_service import add_coins, deduct_coins
from bot.utils.helpers import parse_duration, format_number, format_money, format_duration, calculate_level, xp_for_level
from bot.utils.display import format_display_name, format_active_title
from bot.services.shop_spending import get_top_spenders, top_spender_box


def _format_coin_display(amount: int) -> str:
    """Compact display-only currency formatting; stored coin values stay integers."""
    value = max(0, int(amount or 0))
    if value < 1_000:
        return f"${value:,}"
    divisor, suffix = (1_000_000_000, "B") if value >= 1_000_000_000 else ((1_000_000, "M") if value >= 1_000_000 else (1_000, "K"))
    whole, remainder = divmod(value, divisor)
    tenths = (remainder * 10) // divisor
    return f"${whole}.{tenths}{suffix}" if tenths else f"${whole}{suffix}"


router = Router()

PROTECT_COIN_COST = 500
REVIVE_COIN_COST = 250
PROTECT_STARS_PRICES = {7: 50, 30: 150}
ROB_FINE = 50
ROB_AMOUNT_MAX = 1_000_000
DEATH_DURATION = timedelta(hours=2)

_KILL_SCENES = (
    "🎭 {killer} challenged {victim} to a dramatic duel… and won by pure plot armour!",
    "🥷 {killer} pulled off a legendary sneak attack on {victim}. The audience gasped!",
    "🧙 {killer} cast the silly Bonk spell. {victim} has been defeated!",
    "🍌 {victim} slipped on a banana peel placed by {killer}. What a tragic comedy!",
    "🐉 {killer} summoned a tiny dragon. One dramatic puff later, {victim} was down!",
    "🎬 {killer} yelled CUT and sent {victim} into a two-hour intermission!",
    "🧊 {killer} used Freeze Frame. {victim} is taking a timeout!",
    "🎤 {killer} won the rap battle so hard that {victim} fainted from the bars!",
    "🪄 {killer} turned {victim}'s confidence into confetti. Critical plot twist!",
    "🏰 {killer} won the pillow-fort siege. {victim}'s kingdom has fallen!",
    "🦆 A suspicious duck joined {killer}'s team. {victim} never saw the quack attack coming!",
    "⚡ {killer} unleashed the ultimate dad joke. {victim} couldn't recover from the punchline!",
    "🎮 {killer} landed a perfect combo in the imaginary arena. {victim} is KO for now!",
    "🧀 {killer} distracted {victim} with premium cheese and claimed victory!",
    "🚀 {killer} launched {victim} into a cartoon timeout orbit. Back in two hours!",
    "🧸 {killer}'s teddy-bear army overwhelmed {victim}. The fluff was unstoppable!",
    "🎩 {killer} performed a magic trick: now you see {victim}, now they're on cooldown!",
    "🌪️ {killer} summoned a harmless cartoon tornado. {victim} was swept into a nap!",
)
_ROB_SUCCESS_SCENES = (
    "🥷 {robber} pulled off a stealthy wallet swipe and escaped through the vents!",
    "🎩 {robber} distracted {victim} with a magic trick. The wallet changed hands!",
    "🦝 A raccoon accomplice helped {robber} make a clean getaway!",
    "🎭 {robber} used a fake award ceremony to sneak away with the wallet coins!",
    "🛼 {robber} rolled past {victim} before anyone noticed the missing coins!",
    "🧀 {robber} offered premium cheese as a distraction. It worked!",
    "🕵️ {robber} solved the mystery of the unlocked wallet. Case closed!",
    "🎈 {robber} released a cloud of confetti and vanished with the loot!",
    "🐸 {robber} deployed a highly trained frog squad. Ribbit… robbery complete!",
    "🎮 {robber} speed-ran the wallet heist with a flawless combo!",
    "🪄 {robber} performed a coin-swapping illusion. The crowd applauded!",
    "🚲 {robber} made a cartoon getaway while {victim} checked the scoreboard!",
    "🍩 {robber} offered a donut decoy and slipped away with the coins!",
    "📦 {robber} hid inside a suspicious delivery box. The heist worked!",
    "🦆 The duck distraction worked perfectly for {robber}. Quack… success!",
    "🎬 The security cameras were watching a comedy rerun while {robber} escaped!",
)
_ROB_FAIL_SCENES = (
    "🚨 {robber} tripped over their own shoelaces. The heist failed!",
    "🦆 The guard duck recognised {robber}. Quack means NO!",
    "🎈 {robber}'s getaway balloon popped before the plan even began!",
    "🕵️ {victim} spotted the suspicious moustache disguise immediately!",
    "🍌 {robber} slipped on the classic banana peel. Amateur hour!",
    "🎭 {robber} forgot the secret password and got caught in the act!",
    "🐈 The target's cat sounded the alarm. Mission cancelled!",
    "🎮 {robber} pressed the wrong button and triggered the fail animation!",
    "🧀 {robber} got distracted eating the decoy cheese. The wallet stayed safe!",
    "🚲 The getaway bike had a flat tyre. Bad luck!",
    "🧙 {victim} activated the anti-sneak spell. The attempt fizzled!",
    "📸 {robber} waved at the security camera by mistake. Evidence secured!",
    "🎤 {robber} announced the plan out loud. Stealth level: zero!",
    "🛎️ {victim} heard the suspicious tiptoe soundtrack and caught {robber}!",
    "🧸 A teddy-bear security squad blocked the escape route!",
    "🎬 The director yelled retake, but the guards had already arrived!",
)


def _as_utc(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _active_until(value, now=None):
    now = now or datetime.now(timezone.utc)
    value = _as_utc(value)
    return value if value and value > now else None


def _vip_active(user, now=None):
    now = now or datetime.now(timezone.utc)
    if not user or not getattr(user, "is_vip", False):
        return False
    expiry = _as_utc(getattr(user, "vip_expiry", None))
    return expiry is None or expiry > now


async def _refresh_life(game_profile, now=None):
    """Apply the two-hour auto-revive lazily without a background cache/task."""
    now = now or datetime.now(timezone.utc)
    dead_until = _as_utc(getattr(game_profile, "dead_until", None))
    if (game_profile.deaths or 0) > 0 and dead_until is not None and dead_until <= now:
        game_profile.deaths = 0
        game_profile.dead_until = None
        return False
    return (game_profile.deaths or 0) > 0

async def start_auto_revive_worker(bot, interval_seconds=60):
    """Start a resilient DB sweep for expired game deaths."""
    import asyncio
    from sqlalchemy import update
    from bot.database.connection import async_session_maker

    async def _run():
        while True:
            try:
                now = datetime.now(timezone.utc)
                async with async_session_maker() as session:
                    result = await session.execute(
                        update(GameProfile)
                        .where(
                            GameProfile.deaths > 0,
                            GameProfile.dead_until.is_not(None),
                            GameProfile.dead_until <= now,
                        )
                        .values(deaths=0, dead_until=None)
                        .execution_options(synchronize_session=False)
                    )
                    if result.rowcount:
                        await session.commit()
                        from structlog import get_logger
                        get_logger().info("Expired game deaths auto-revived", count=result.rowcount)
                    else:
                        await session.rollback()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                from structlog import get_logger
                get_logger().warning("Auto-revive sweep failed; retrying", error=str(exc))
            await asyncio.sleep(max(10, int(interval_seconds)))

    return asyncio.create_task(_run(), name="alexa-auto-revive")


def _remaining_text(until, now=None):
    now = now or datetime.now(timezone.utc)
    until = _active_until(until, now)
    if not until:
        return "None"
    seconds = max(0, int((until - now).total_seconds()))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    return f"{days}d {hours}h" if days else (f"{hours}h {minutes}m" if hours else f"{minutes}m")


def _robbery_amount(wallet_balance, percent):
    balance = max(0, int(wallet_balance or 0))
    return min(balance, balance * int(percent) // 100)


def _protect_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛡 7 Days — 50 ⭐", callback_data="game_protect:7")],
        [InlineKeyboardButton(text="🛡 30 Days — 150 ⭐", callback_data="game_protect:30")],
    ])


def _shield_keyboard(target_user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="⏳ Check Time", callback_data=f"check_shield:{target_user_id}")
    ]])


def _game_premium_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💎 Buy 3 Days (12,000 Coins)", callback_data="buy_game_prem:3")],
        [InlineKeyboardButton(text="👑 Buy Weekly (25,000 Coins)", callback_data="buy_game_prem:7")],
    ])


def _game_premium_active(user, now=None) -> bool:
    now = now or datetime.now(timezone.utc)
    return bool(user and _active_until(getattr(user, "game_premium_until", None), now))

async def _insert_or_get(session: AsyncSession, candidate, model, *conditions):
    try:
        async with session.begin_nested():
            session.add(candidate)
            await session.flush()
        return candidate
    except IntegrityError:
        existing = await session.scalar(select(model).where(*conditions))
        if existing is None:
            raise
        return existing



async def profile(session: AsyncSession, user_id: int) -> GameProfile:
    row = await session.get(GameProfile, user_id)
    if row is None:
        row = await _insert_or_get(
            session, GameProfile(user_id=user_id),
            GameProfile, GameProfile.user_id == user_id,
        )
    was_dead = (row.deaths or 0) > 0
    is_dead = await _refresh_life(row)
    if was_dead and not is_dead:
        await session.flush()
    return row

async def target_from_reply(message: Message, session: AsyncSession):
    if not message.reply_to_message or not message.reply_to_message.from_user:
        return None
    tg = message.reply_to_message.from_user
    row = await session.get(User, tg.id)
    if row is None:
        row = await _insert_or_get(
            session,
            User(id=tg.id, telegram_id=tg.id, username=tg.username, first_name=tg.first_name or "User", last_name=tg.last_name, is_bot=tg.is_bot),
            User, User.id == tg.id,
        )
        # A newly discovered reply target receives the one-time starter wallet.
        await _insert_or_get(
            session, Wallet(user_id=tg.id, balance=settings.STARTING_BALANCE, bank_balance=0, total_earned=settings.STARTING_BALANCE),
            Wallet, Wallet.user_id == tg.id,
        )
    return row

@router.message(Command("bal"))
async def legacy_balance(message: Message, _: callable, db_session: AsyncSession, db_user, **kwargs):
    target = await target_from_reply(message, db_session) if message.reply_to_message else None
    if message.reply_to_message and not target:
        await message.reply("I couldn't identify that player. Reply to a human user's message with /bal.")
        return
    account = target or db_user
    wallet = await get_or_create_wallet(db_session, account.id)
    economy = await get_or_create_economy(db_session, account.id)
    total_xp = int(economy.total_xp or 0)
    level, _, _ = calculate_level(total_xp)
    level_start_xp = 0 if level == 1 else xp_for_level(level)
    next_level_xp = xp_for_level(level + 1)
    level_progress = max(0, total_xp - level_start_xp)
    level_required = max(1, next_level_xp - level_start_xp)
    game_profile = await profile(db_session, account.id)
    is_dead = await _refresh_life(game_profile)
    higher_kill_scores = await db_session.scalar(
        select(func.count()).select_from(GameProfile).where(GameProfile.kills > (game_profile.kills or 0))
    )
    rank_position = int(higher_kill_scores or 0) + 1
    status = ('<code>Dead</code> <tg-emoji emoji-id="6093636111358235216">💀</tg-emoji>' if is_dead else '<code>Alive</code> 💚')
    # format_display_name already applies html.escape to the user's first name
    # while preserving any equipped Telegram custom emoji markup.
    name = format_display_name(account, game_profile, link=False)
    total_net_worth = (wallet.balance or 0) + (wallet.bank_balance or 0)
    owned_shop_entries = set(game_profile.owned_items or [])
    has_purchased_profile_item = bool(
        game_profile.owned_titles
        or game_profile.owned_badges
        or any(
            isinstance(item, str) and item.startswith(("title:", "badge:", "item:"))
            for item in owned_shop_entries
        )
    )
    balance_lines = ["<blockquote>"] if has_purchased_profile_item else []
    balance_lines.append(
        f'<tg-emoji emoji-id="5974048815789903111">👤</tg-emoji> <b>Name:</b> {name}'
    )
    if game_profile.equipped_title:
        balance_lines.append(f'<b>Title:</b> <i>{escape(game_profile.equipped_title)}</i>')
    if game_profile.equipped_badge:
        balance_lines.append(f'<b>Badge:</b> <i>{escape(game_profile.equipped_badge)}</i>')
    balance_lines.extend([
        f'<tg-emoji emoji-id="6325444137797554944">💰</tg-emoji> <b>Total Net Worth:</b> <code>{_format_coin_display(total_net_worth)}</code>',
        f'<tg-emoji emoji-id="5280769763398671636">🏆</tg-emoji> <b>Rank:</b> <code>{rank_position}</code>',
        f'<tg-emoji emoji-id="5264923082128127803">⚪</tg-emoji> <b>Level:</b> <code>{level} · {format_number(level_progress)}/{format_number(level_required)} XP</code>',
        f'<tg-emoji emoji-id="5260636713356660994">⚔️</tg-emoji> <b>Kills:</b> <code>{game_profile.kills or 0}</code>',
        f'<tg-emoji emoji-id="6325749664591122835">💜</tg-emoji> <b>Status:</b> {status}',
        f'<b>Robs:</b> <code>{game_profile.successful_robs or 0}</code>',
    ])
    if has_purchased_profile_item:
        balance_lines.append("</blockquote>")
    from bot.handlers.inline_shop import _balance_suggestion
    suggestion = await _balance_suggestion(db_session, account.id, int(wallet.balance or 0))
    if suggestion:
        balance_lines.append(suggestion)
    spender_box = (await top_spender_box(db_session)).strip()
    if spender_box:
        balance_lines.append(spender_box)
    await message.bot.send_message(message.chat.id, "\n".join(balance_lines), parse_mode="HTML")

@router.message(Command("profile"))
async def animated_game_profile(message: Message, db_session: AsyncSession, db_user=None, **kwargs):
    """Show a lightweight text profile for the sender or replied-to player."""
    target = await target_from_reply(message, db_session) if message.reply_to_message else None
    if message.reply_to_message and target is None:
        await message.reply("I couldn't identify that player. Reply to a human user's message with /profile.")
        return
    account = target or db_user
    if account is None:
        await message.reply("Open Alexa in private chat and press /start first, then use /profile.")
        return

    wallet = await get_or_create_wallet(db_session, account.id)
    game_profile = await profile(db_session, account.id)
    is_dead = await _refresh_life(game_profile)
    name = format_display_name(account, game_profile, link=False)
    status = ('Dead <tg-emoji emoji-id="6093636111358235216">💀</tg-emoji>' if is_dead else 'Alive 💚')
    partner = await get_couple_partner(db_session, account.id)
    partner_text = format_user_mention(partner) if partner else "None"
    await message.reply(
        f'<tg-emoji emoji-id="5974048815789903111">👤</tg-emoji> <b>Profile:</b> {name}\n'
        f'<b>Partner:</b> {partner_text}\n'
        f'<b>Title:</b> {escape(game_profile.equipped_title or "None")}\n'
        f'<b>Badge:</b> {escape(game_profile.equipped_badge or "None")}\n'
        f'<tg-emoji emoji-id="6325444137797554944">💰</tg-emoji> <b>Wallet:</b> {format_money(wallet.balance or 0)}\n'
        f'<b>Bank:</b> {format_money(wallet.bank_balance or 0)}\n'
        f'<b>Status:</b> {status}\n'
        f'<b>Shield:</b> {_remaining_text(game_profile.protection_until)}\n'
        f'<b>Kills:</b> {game_profile.kills or 0}\n'
        f'<b>Robs:</b> {game_profile.successful_robs or 0}',
        parse_mode="HTML",
    )


@router.message(Command("protect"))
async def protect(message: Message, _: callable, db_session: AsyncSession, db_user, **kwargs):
    parts = (message.text or "").split()
    if len(parts) > 2 or (len(parts) == 2 and parts[1].lower() not in {"1d", "24h", "24hours"}):
        await message.reply("Virtual-coin protection is limited to 1 day. Usage: /protect or /protect 1d")
        return
    row = await profile(db_session, db_user.id)
    now = datetime.now(timezone.utc)
    current_until = _active_until(row.protection_until, now)
    if current_until:
        await message.reply(
            f"🛡 <b>Your shield is already active.</b> Remaining: {_remaining_text(current_until, now)}",
            parse_mode="HTML", reply_markup=_protect_keyboard(),
        )
        return
    expires_at = now + timedelta(days=1)
    cost = PROTECT_COIN_COST
    if cost:
        ok, balance = await deduct_coins(db_session, db_user.id, cost, "protection", "Protection for 24 hours")
        if not ok:
            await message.reply(
                f"Not enough coins. Need {format_money(cost)}; wallet balance: {format_money(balance)}.\n"
                "You can also choose a Telegram Stars shield below.",
                reply_markup=_protect_keyboard(),
            )
            return
    row.protection_until = expires_at
    await message.reply(
        '<tg-emoji emoji-id="6086672466132865380">🛡</tg-emoji> '
        + f"Protection enabled for 24 hours. Cost: {format_money(cost)}."
        + "\n\nUpgrade your shield with Telegram Stars:",
        parse_mode="HTML", reply_markup=_protect_keyboard(),
    )
    try:
        await message.bot.send_message(
            db_user.id,
            "🛡 Your game shield has been activated for 24 hours. "
            "It will protect your profile until the shield expires.",
        )
    except Exception:
        # Telegram cannot DM users who have not started the bot in private chat.
        pass


@router.callback_query(F.data.in_({"game_protect:7", "game_protect:30"}))
async def buy_stars_protection(callback: CallbackQuery):
    try:
        days = int(callback.data.rsplit(":", 1)[1])
        price = PROTECT_STARS_PRICES[days]
        payload = f"game_protect_{callback.from_user.id}_{days}_{price}_{secrets.token_hex(5)}"
        await callback.bot.send_invoice(
            chat_id=callback.from_user.id,
            title=f"{days}-Day Protection Shield",
            description=f"Protect your virtual game profile for {days} days.",
            payload=payload,
            currency="XTR",
            prices=[LabeledPrice(label=f"{days}-Day Shield", amount=price)],
            provider_token="",
        )
        await callback.answer("Stars checkout sent in your private chat.")
    except Exception:
        await callback.answer("Open a private chat with Alexa and press /start before buying a Stars shield.", show_alert=True)


@router.pre_checkout_query(F.invoice_payload.startswith("game_protect_"))
async def protection_pre_checkout(query: PreCheckoutQuery):
    parts = (query.invoice_payload or "").split("_")
    valid = (
        len(parts) == 6 and parts[0] == "game" and parts[1] == "protect"
        and parts[2].isdigit() and int(parts[2]) == query.from_user.id
        and parts[3].isdigit() and int(parts[3]) in PROTECT_STARS_PRICES
        and parts[4].isdigit() and int(parts[4]) == PROTECT_STARS_PRICES[int(parts[3])]
        and query.currency == "XTR" and query.total_amount == int(parts[4])
    )
    await query.answer(ok=valid, error_message=None if valid else "This shield invoice is invalid or has expired.")


@router.message(F.successful_payment.invoice_payload.startswith("game_protect_"))
async def protection_payment_success(message: Message, db_session: AsyncSession, **kwargs):
    payment = message.successful_payment
    parts = (payment.invoice_payload or "").split("_")
    valid = (
        len(parts) == 6 and parts[0] == "game" and parts[1] == "protect"
        and parts[2].isdigit() and int(parts[2]) == message.from_user.id
        and parts[3].isdigit() and int(parts[3]) in PROTECT_STARS_PRICES
        and parts[4].isdigit() and int(parts[4]) == PROTECT_STARS_PRICES[int(parts[3])]
        and payment.currency == "XTR" and payment.total_amount == int(parts[4])
    )
    if not valid:
        await message.answer("Shield payment could not be verified. Contact the bot owner.")
        return
    wallet = await get_or_create_wallet(db_session, message.from_user.id)
    duplicate = await db_session.scalar(select(Transaction.id).where(
        Transaction.wallet_id == wallet.id,
        Transaction.reference_id == payment.telegram_payment_charge_id,
    ).limit(1))
    if duplicate:
        await message.answer("This shield payment was already applied.")
        return
    row = await profile(db_session, message.from_user.id)
    now = datetime.now(timezone.utc)
    current_until = _active_until(row.protection_until, now) or now
    days = int(parts[3])
    row.protection_until = current_until + timedelta(days=days)
    db_session.add(Transaction(
        wallet_id=wallet.id, amount=0, type="protection_stars",
        description=f"{days}-day protection purchased for {payment.total_amount} Stars",
        reference_id=payment.telegram_payment_charge_id,
    ))
    await message.answer(
        f"🛡 <b>Shield activated for {days} days!</b>\n"
        f"Protection is now active for {_remaining_text(row.protection_until, now)}.",
        parse_mode="HTML",
    )

@router.callback_query(F.data.startswith("check_shield:"))
async def check_shield_time(callback: CallbackQuery, db_session: AsyncSession, db_user=None, **kwargs):
    try:
        target_user_id = int((callback.data or "").split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Invalid shield request.", show_alert=True)
        return
    if not _game_premium_active(db_user):
        prompt = (
            "🔒 Game Premium Required!\n"
            "You need Game Premium to check any player's remaining shield time.\n"
            "💎 3 Days: 12,000 Coins\n"
            "👑 7 Days (Weekly): 25,000 Coins"
        )
        try:
            await callback.bot.send_message(callback.from_user.id, prompt, reply_markup=_game_premium_keyboard())
            await callback.answer("Game Premium purchase options were sent to your private chat.", show_alert=True)
        except Exception:
            await callback.answer(
                prompt + "\n\nOpen Alexa in DM and send /start to get purchase buttons.",
                show_alert=True,
            )
        return
    target_profile = await profile(db_session, target_user_id)
    shield_until = _active_until(target_profile.protection_until)
    if not shield_until:
        await callback.answer("Shield is no longer active.", show_alert=True)
        return
    seconds = max(0, int((shield_until - datetime.now(timezone.utc)).total_seconds()))
    total_minutes = seconds // 60
    hours, minutes = divmod(total_minutes, 60)
    await callback.answer(f"⏳ Shield Time Left: {hours}h {minutes}m", show_alert=True)


@router.callback_query(F.data.in_({"buy_game_prem:3", "buy_game_prem:7"}))
async def buy_game_premium(callback: CallbackQuery, db_session: AsyncSession, db_user=None, **kwargs):
    try:
        days = int((callback.data or "").rsplit(":", 1)[1])
        price = {3: 12000, 7: 25000}[days]
    except (ValueError, KeyError, IndexError):
        await callback.answer("Invalid Game Premium plan.", show_alert=True)
        return
    buyer = db_user or await db_session.get(User, callback.from_user.id)
    if buyer is None or buyer.id != callback.from_user.id:
        await callback.answer("Your player account could not be found. Send /start and try again.", show_alert=True)
        return
    ok, balance = await deduct_coins(db_session, buyer.id, price, "game_premium_purchase", f"Game Premium for {days} days")
    if not ok:
        await callback.answer("❌ Insufficient coins in your wallet!", show_alert=True)
        return
    now = datetime.now(timezone.utc)
    current_until = _active_until(buyer.game_premium_until, now) or now
    buyer.game_premium_until = current_until + timedelta(days=days)
    await db_session.flush()
    await callback.answer(
        '✅ Game Premium Activated! Tap "Check Time" again to view the shield timer.',
        show_alert=True,
    )


@router.message(Command("unprotect"))
async def unprotect(message: Message, db_session: AsyncSession, db_user, **kwargs):
    row = await profile(db_session, db_user.id)
    row.protection_until = None
    await message.reply('<tg-emoji emoji-id="6086672466132865380">🛡</tg-emoji> Protection disabled.', parse_mode="HTML")

@router.message(Command("kill"))
async def kill(message: Message, db_session: AsyncSession, db_user, **kwargs):
    killer = await profile(db_session, db_user.id)
    if await _refresh_life(killer):
        await message.reply("💀 You are dead! Wait for your death timer to expire before attacking or robbing.")
        return
    target = await target_from_reply(message, db_session)
    if not target:
        await message.reply("Reply to a user's message with /kill. This is a virtual £ game action only.")
        return
    if target.id == db_user.id or target.is_bot:
        await message.reply("Choose another human player.")
        return
    victim = await profile(db_session, target.id)
    if await _refresh_life(victim):
        await message.reply("This user is already killed. They must use /revive first.")
        return
    now = datetime.now(timezone.utc)
    if _active_until(victim.protection_until, now):
        await message.reply(
            '<tg-emoji emoji-id="6086672466132865380">🛡</tg-emoji> '
            "<b>SHIELD BLOCKED!</b> Their protection stopped your attack.",
            parse_mode="HTML", reply_markup=_shield_keyboard(target.id),
        )
        return
    if int(getattr(victim, "phoenix_feathers", 0) or 0) > 0:
        victim.phoenix_feathers -= 1
        victim.deaths = 0
        victim.dead_until = None
        await message.reply(f"🔥 <b>Phoenix Feather activated!</b> {format_display_name(target, victim)} was saved and remains alive.", parse_mode="HTML")
        return
    killer.kills = (killer.kills or 0) + 1
    victim.deaths = 1
    victim.dead_until = now + DEATH_DURATION
    await add_coins(db_session, db_user.id, 125, "kill_reward", f"Virtual kill reward for defeating user {target.id}")
    await add_xp(db_session, db_user.id, 7)
    masked = int(getattr(killer, "ghost_cloak_charges", 0) or 0) > 0
    if masked:
        killer.ghost_cloak_charges -= 1
        action_text = f"🎭 A masked shadow assassinated {format_display_name(target, victim)}!"
    else:
        action_text = f"{format_display_name(db_user, killer)} killed {format_display_name(target, victim)} 🤭!"
    await message.reply(
        f'<tg-emoji emoji-id="5974048815789903111">👤</tg-emoji> <b>{action_text}</b>\n'
        f'<tg-emoji emoji-id="6325444137797554944">💰</tg-emoji> <b>Earned:</b> {format_money(125)}, '
        f'<tg-emoji emoji-id="5264923082128127803">⚪</tg-emoji> <b>+7 XP</b>',
        parse_mode="HTML",
    )


@router.message(Command("rob"))
async def rob(message: Message, db_session: AsyncSession, db_user, **kwargs):
    parts = (message.text or "").split()
    requested_amount = None
    if len(parts) > 2:
        await message.reply(f"Usage: reply to a player's message with /rob [amount]. Maximum exact amount: {format_money(ROB_AMOUNT_MAX)}.")
        return
    if len(parts) == 2:
        try:
            requested_amount = int(parts[1].replace(",", "").replace("_", ""))
        except (TypeError, ValueError):
            await message.reply("Enter a valid whole-coin amount. Example: /rob 500")
            return
        if requested_amount <= 0:
            await message.reply("The robbery amount must be greater than zero.")
            return
        if requested_amount > ROB_AMOUNT_MAX:
            await message.reply(f"The maximum exact robbery amount is {format_money(ROB_AMOUNT_MAX)}.")
            return
    robber = await profile(db_session, db_user.id)
    if await _refresh_life(robber):
        await message.reply("💀 You are dead! Wait for your death timer to expire before attacking or robbing.")
        return
    target = await target_from_reply(message, db_session) if message.reply_to_message else None
    if not target:
        await message.reply("Reply to a user's message with /rob or /rob <amount>. Only virtual wallet coins are involved.")
        return
    if target.id == db_user.id or target.is_bot:
        await message.reply("Choose another human player.")
        return
    victim_profile = await profile(db_session, target.id)
    global_top_three = await get_top_spenders(db_session, 3)
    protected_rank = next((rank for rank, spender in enumerate(global_top_three, 1) if spender.id == target.id), None)
    if protected_rank is not None:
        target_name = format_display_name(target, victim_profile, link=False)
        await message.reply(
            f"🛡 <b>Rob Blocked!</b> You are too poor to touch <b>👑 {target_name} (GLOBAL #{protected_rank})</b> — Enter /topspend first!",
            parse_mode="HTML",
        )
        return
    if not await _refresh_life(victim_profile):
        await message.reply("⚔️ You must kill this user before you can rob them!")
        return
    now = datetime.now(timezone.utc)
    if _active_until(victim_profile.protection_until, now):
        await message.reply(
            '<tg-emoji emoji-id="6086672466132865380">🛡</tg-emoji> '
            "<b>SHIELD BLOCKED!</b> Their protection blocked the robbery.",
            parse_mode="HTML",
        )
        return
    robber_wallet = await get_or_create_wallet(db_session, db_user.id)
    victim_wallet = await get_or_create_wallet(db_session, target.id)
    target_balance = max(0, int(victim_wallet.balance or 0))
    if target_balance <= 0 or (requested_amount is not None and requested_amount > target_balance) or random.random() >= 0.65:
        fine = min(ROB_FINE, max(0, int(robber_wallet.balance or 0)))
        if fine:
            await deduct_coins(db_session, db_user.id, fine, "rob_fine", "Failed robbery fine")
        robber_name = format_display_name(db_user, robber, link=False)
        victim_name = format_display_name(target, victim_profile, link=False)
        scene = random.choice(_ROB_FAIL_SCENES).format(robber=robber_name, victim=victim_name)
        reason = "The requested amount exceeds their wallet balance. " if requested_amount is not None and requested_amount > target_balance else ""
        await message.reply(
            f"{scene}\n{reason}💸 <b>Fine:</b> {format_money(fine)}\n"
            "Your target's bank remains untouched and safe.",
            parse_mode="HTML",
        )
        return
    if requested_amount is None:
        amount = _robbery_amount(target_balance, random.randint(10, 30))
    else:
        amount = requested_amount
    if amount <= 0:
        await message.reply("Their wallet is too empty for a successful robbery.")
        return
    if int(getattr(robber, "shadow_blade_charges", 0) or 0) > 0:
        amount = min(target_balance, amount * 2)
        robber.shadow_blade_charges -= 1
    ok, _ = await deduct_coins(db_session, target.id, amount, "robbed", f"Robbed by {db_user.id}; wallet-only robbery")
    if not ok:
        await message.reply("The target's wallet changed during the attempt. The robbery failed; try later.")
        return
    tax = amount // 10
    gained = amount - tax
    await add_coins(db_session, db_user.id, gained, "rob_success", f"Robbed user {target.id}; {format_money(tax)} game fee")
    robber.successful_robs = (robber.successful_robs or 0) + 1
    await message.reply(
        f"👤 <b>{format_display_name(db_user, robber)} robbed {format_money(amount)} from {format_display_name(target, victim_profile)}.</b>\n"
        f"💰 Gained {format_money(gained)} after the 10% game fee.",
        parse_mode="HTML",
    )


@router.message(Command("revive"))
async def revive(message: Message, db_session: AsyncSession, db_user, **kwargs):
    target = await target_from_reply(message, db_session) if message.reply_to_message else None
    if message.reply_to_message and target is None:
        await message.reply("I couldn't identify that player. Reply to a dead player's message with /revive.")
        return
    player = target or db_user
    row = await profile(db_session, player.id)
    if not await _refresh_life(row):
        await message.reply("✨ That player is already alive. No revival needed!")
        return
    ok, balance = await deduct_coins(
        db_session, db_user.id, REVIVE_COIN_COST, "revive",
        f"Revived game profile {player.id}",
    )
    if not ok:
        await message.reply(
            f"Revival costs {format_money(REVIVE_COIN_COST)}. Your wallet balance: {format_money(balance)}."
        )
        return
    row.deaths = 0
    row.dead_until = None
    row.revives = (row.revives or 0) + 1
    if player.id == db_user.id:
        scene = "✨ <b>THE COMEBACK!</b> The revival lights flash… you're back in the game!"
    else:
        scene = f"🌟 <b>REVIVAL SUCCESS!</b> {format_display_name(player, row)} has returned to the arena!"
    await message.reply(
        f"{scene}\n💰 Revival fee: {format_money(REVIVE_COIN_COST)}",
        parse_mode="HTML",
    )

@router.message(Command("rank"))
async def rank(message: Message, db_session: AsyncSession, db_user, **kwargs):
    eco = await get_or_create_economy(db_session, db_user.id)
    wallet = await get_or_create_wallet(db_session, db_user.id)
    gp = await profile(db_session, db_user.id)
    await message.reply(f"🏅 <b>Your Rank</b>\nLevel: {eco.level or 1}\nXP: {eco.total_xp or 0}\nBalance: {format_money(wallet.balance or 0)}\nVirtual kills: {gp.kills or 0}\nSuccessful robs: {gp.successful_robs or 0}\nDefeats: {gp.deaths or 0}", parse_mode="HTML")

@router.message(Command("leaders"))
async def leaders(message: Message, db_session: AsyncSession, **kwargs):
    total_wealth = func.coalesce(Wallet.balance, 0) + func.coalesce(Wallet.bank_balance, 0)
    rows = (await db_session.execute(
        select(User, Wallet)
        .join(Wallet, Wallet.user_id == User.id)
        .order_by(desc(total_wealth), User.id.asc())
        .limit(10)
    )).all()

    medal_ids = {
        1: "6265004494719816749",
        2: "5447203607294265305",
        3: "5453902265922376865",
    }
    entries = []
    coin = '<tg-emoji emoji-id="6267068789146260253">💰</tg-emoji>'

    for i, (u, w) in enumerate(rows, 1):
        name = escape(u.first_name or "Player")
        amount = format_money((w.balance or 0) + (w.bank_balance or 0))

        if i in medal_ids:
            fallback = {1: "🥇", 2: "🥈", 3: "🥉"}[i]
            position = f'<tg-emoji emoji-id="{medal_ids[i]}">{fallback}</tg-emoji>'
            entries.append(f'{position} ㅤ{name}' + (' <tg-emoji emoji-id="6093786598422353987">👑</tg-emoji>' if i == 1 else '') + f' _ {amount} {coin}')
        else:
            entries.append(f'{i:02d}. ㅤ{name} _ {amount} {coin}')

    heading = (
        '<b>ㅤㅤ<tg-emoji emoji-id="6095957657145840116">👑</tg-emoji> 𝗪𝗘𝗔𝗟𝗧𝗛 𝗟𝗘𝗚𝗘𝗡𝗗𝗦 <tg-emoji emoji-id="6095957657145840116">👑</tg-emoji>ㅤㅤ</b>\n'
        '<b>ㅤㅤㅤㅤ𝗧𝗢𝗣 𝟭𝟬 𝗣𝗟𝗔𝗬𝗘𝗥𝗦ㅤㅤㅤㅤ</b>'
    )
    body = "\n\n".join(entries) if entries else "No players yet."
    await message.reply(f"{heading}\n\n{body}", parse_mode="HTML")

@router.message(Command("toprich"))
async def toprich(message: Message, db_session: AsyncSession, **kwargs):
    await leaders(message, db_session, **kwargs)

@router.message(Command("topkill"))
async def topkill(message: Message, db_session: AsyncSession, **kwargs):
    rows = (await db_session.execute(
        select(User, GameProfile)
        .join(GameProfile, GameProfile.user_id == User.id)
        .where(GameProfile.kills > 0)
        .order_by(desc(GameProfile.kills), User.id.asc())
        .limit(10)
    )).all()
    text = "⚔️ <b>Top Virtual Kill Scores</b>\n\n" + ("\n".join(f"{i}. {escape(u.first_name or 'Player')} — {g.kills or 0}" for i,(u,g) in enumerate(rows,1)) if rows else "No scores yet.")
    await message.reply(text, parse_mode="HTML")

@router.message(Command("toprob"))
async def toprob(message: Message, db_session: AsyncSession, **kwargs):
    rows = (await db_session.execute(
        select(User, GameProfile)
        .join(GameProfile, GameProfile.user_id == User.id)
        .where(GameProfile.successful_robs > 0)
        .order_by(desc(GameProfile.successful_robs), User.id.asc())
        .limit(10)
    )).all()
    text = "💰 <b>Top Successful Robs</b>\n\n" + ("\n".join(f"{i}. {escape(u.first_name or 'Player')} — {g.successful_robs or 0}" for i,(u,g) in enumerate(rows,1)) if rows else "No scores yet.")
    await message.reply(text, parse_mode="HTML")

@router.message(Command("top", "leaderboard"))
async def player_leaderboard(message: Message, db_session: AsyncSession, **kwargs):
    await _render_player_top(message, db_session, "rich")

def _top_keyboard(selected):
    labels = [("rich", "💰 Top Rich"), ("killers", "⚔️ Top Killers"), ("robbers", "🦹 Top Robbers")]
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=("✓ " if key == selected else "") + label, callback_data=f"top_tab:{key}")
        for key, label in labels
    ]])

async def _render_player_top(message, db_session, tab):
    if tab == "rich":
        metric = func.coalesce(Wallet.balance, 0) + func.coalesce(Wallet.bank_balance, 0)
        rows = (await db_session.execute(select(User, Wallet, GameProfile).join(Wallet, Wallet.user_id == User.id).outerjoin(GameProfile, GameProfile.user_id == User.id).order_by(desc(metric), User.id.asc()).limit(10))).all()
        heading = "💰 <b>Top Rich Players</b>"
    else:
        metric = GameProfile.kills if tab == "killers" else GameProfile.successful_robs
        rows = (await db_session.execute(select(User, Wallet, GameProfile).join(GameProfile, GameProfile.user_id == User.id).outerjoin(Wallet, Wallet.user_id == User.id).where(metric > 0).order_by(desc(metric), User.id.asc()).limit(10))).all()
        heading = "⚔️ <b>Top Killers</b>" if tab == "killers" else "🦹 <b>Top Robbers</b>"
    lines = [heading, ""]
    for index, (user, wallet, gp) in enumerate(rows, 1):
        gp = gp or GameProfile(user_id=user.id)
        if tab == "rich": amount = format_money((wallet.balance or 0) + (wallet.bank_balance or 0))
        elif tab == "killers": amount = str(gp.kills or 0)
        else: amount = str(gp.successful_robs or 0)
        lines.append(f"{index}. {format_display_name(user, gp)}{format_active_title(gp)} — <b>{amount}</b>")
    if not rows: lines.append("No scores yet.")
    await message.answer("\n".join(lines), parse_mode="HTML", reply_markup=_top_keyboard(tab))

@router.callback_query(F.data.startswith("top_tab:"))
async def player_top_tab(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    tab = (callback.data or "").split(":", 1)[1]
    if tab not in {"rich", "killers", "robbers"}:
        await callback.answer("Unknown leaderboard tab.", show_alert=True); return
    if not callback.message:
        await callback.answer("Leaderboard message is unavailable.", show_alert=True); return
    if tab == "rich":
        metric = func.coalesce(Wallet.balance, 0) + func.coalesce(Wallet.bank_balance, 0)
        rows = (await db_session.execute(select(User, Wallet, GameProfile).join(Wallet, Wallet.user_id == User.id).outerjoin(GameProfile, GameProfile.user_id == User.id).order_by(desc(metric), User.id.asc()).limit(10))).all()
        heading = "💰 <b>Top Rich Players</b>"
    else:
        metric = GameProfile.kills if tab == "killers" else GameProfile.successful_robs
        rows = (await db_session.execute(select(User, Wallet, GameProfile).join(GameProfile, GameProfile.user_id == User.id).outerjoin(Wallet, Wallet.user_id == User.id).where(metric > 0).order_by(desc(metric), User.id.asc()).limit(10))).all()
        heading = "⚔️ <b>Top Killers</b>" if tab == "killers" else "🦹 <b>Top Robbers</b>"
    lines = [heading, ""]
    for index, (user, wallet, gp) in enumerate(rows, 1):
        gp = gp or GameProfile(user_id=user.id)
        amount = format_money((wallet.balance or 0) + (wallet.bank_balance or 0)) if tab == "rich" else str((gp.kills if tab == "killers" else gp.successful_robs) or 0)
        lines.append(f"{index}. {format_display_name(user, gp)}{format_active_title(gp)} — <b>{amount}</b>")
    if not rows: lines.append("No scores yet.")
    await callback.message.edit_text("\n".join(lines), parse_mode="HTML", reply_markup=_top_keyboard(tab))
    await callback.answer()

@router.message(Command("task"))
async def task(message: Message, _: callable, **kwargs):
    await message.reply("🎯 <b>Tasks</b>\n/daily — claim daily Coins\n/weekly — claim weekly Coins\n/monthly — claim monthly Coins\n/games — open games menu\n/mission buttons show configured missions.", parse_mode="HTML")

@router.message(Command("items"))
async def items(message: Message, db_session: AsyncSession, db_user, **kwargs):
    rows = (await db_session.execute(select(UserShopItem, ShopItem).join(ShopItem, ShopItem.id == UserShopItem.item_id).where(UserShopItem.user_id == db_user.id).order_by(UserShopItem.purchased_at.desc()).limit(30))).all()
    text = "🎒 <b>Your Items</b>\n\n" + ("\n".join(
        f"{'✅ ' if owned.is_equipped else ''}{item.icon or '🎁'} {escape(item.name_key)} × {owned.quantity}"
        for owned,item in rows
    ) if rows else "You have no items yet. Open /menu → Economy → Shop to buy items.")
    text += "\n\nUse <code>/equip item_code</code> to display a cosmetic on /profile."
    await message.reply(text, parse_mode="HTML")


@router.message(Command("equip"))
async def equip_shop_item(message: Message, db_session: AsyncSession, db_user, **kwargs):
    """Equip one owned cosmetic per category for the animated game profile."""
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.reply(
            "Usage: /equip item_code\nExample: /equip neon_frame\n"
            "Use /items to see your collection."
        )
        return
    item_key = parts[1].strip().strip('"').strip("'")
    owned_item = await db_session.execute(
        select(UserShopItem, ShopItem)
        .join(ShopItem, ShopItem.id == UserShopItem.item_id)
        .where(
            UserShopItem.user_id == db_user.id,
            (func.lower(ShopItem.code) == item_key.lower())
            | (func.lower(ShopItem.name_key) == item_key.lower()),
        )
    )
    match = owned_item.first()
    if not match:
        await message.reply("You don't own that item. Buy it from the Shop first.")
        return
    owned, item = match
    category = (item.category or "").lower()
    if category not in {"frames", "pets", "avatars", "badges", "titles", "backgrounds", "effects", "emotes"}:
        await message.reply("This item is not an equipable profile cosmetic.")
        return
    current = (await db_session.execute(
        select(UserShopItem, ShopItem)
        .join(ShopItem, ShopItem.id == UserShopItem.item_id)
        .where(
            UserShopItem.user_id == db_user.id,
            ShopItem.category == item.category,
            UserShopItem.is_equipped.is_(True),
        )
    )).all()
    for current_owned, _current_item in current:
        current_owned.is_equipped = False
    owned.is_equipped = True
    await db_session.flush()
    await message.reply(
        f"✅ Equipped <b>{escape(item.name_key)}</b>. It will appear on your animated /profile.",
        parse_mode="HTML",
    )


@router.message(Command("unequip"))
async def unequip_shop_item(message: Message, db_session: AsyncSession, db_user, **kwargs):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.reply("Usage: /unequip frames|pets|avatars|badges|titles|backgrounds|effects|emotes")
        return
    category = parts[1].strip().lower()
    if category not in {"frames", "pets", "avatars", "badges", "titles", "backgrounds", "effects", "emotes"}:
        await message.reply("Choose a valid cosmetic category.")
        return
    rows = (await db_session.execute(
        select(UserShopItem)
        .join(ShopItem, ShopItem.id == UserShopItem.item_id)
        .where(
            UserShopItem.user_id == db_user.id,
            ShopItem.category == category,
            UserShopItem.is_equipped.is_(True),
        )
    )).scalars().all()
    for row in rows:
        row.is_equipped = False
    await db_session.flush()
    await message.reply(f"Removed equipped {category} from your animated /profile.")


@router.message(Command("pfp"))
async def pfp(message: Message, **kwargs):
    target = message.reply_to_message.from_user if message.reply_to_message and message.reply_to_message.from_user else message.from_user
    photos = await message.bot.get_user_profile_photos(target.id, limit=1)
    if not photos.total_count:
        await message.reply("No public profile photo found.")
        return
    await message.answer_photo(photos.photos[0][-1].file_id, caption=f"🖼 Profile photo: {escape(target.full_name or target.first_name)}")

@router.message(Command("bluff"))
async def bluff(message: Message, db_session: AsyncSession, db_user, **kwargs):
    wallet = await get_or_create_wallet(db_session, db_user.id)
    wager = 50
    if (wallet.balance or 0) < wager:
        await message.reply(f"Bluff game costs {format_money(50)} to play.")
        return
    await deduct_coins(db_session, db_user.id, wager, "bluff_bet", "Bluff game wager")
    if random.random() < 0.45:
        reward = wager * 2
        await add_coins(db_session, db_user.id, reward, "bluff_win", "Bluff game win")
        await message.reply(f"🃏 Bluff successful! You won {format_money(reward)}.")
    else:
        await message.reply(f"🃏 Your bluff was called. You lost {format_money(50)}.")

@router.message(Command("hack"))
async def hack(message: Message, db_session: AsyncSession, db_user, **kwargs):
    wallet = await get_or_create_wallet(db_session, db_user.id)
    wager = 25
    if (wallet.balance or 0) < wager:
        await message.reply(f"Hack mini-game costs {format_money(25)} to play.")
        return
    await deduct_coins(db_session, db_user.id, wager, "hack_bet", "Hack mini-game wager")
    if random.random() < 0.35:
        reward = 100
        await add_coins(db_session, db_user.id, reward, "hack_win", "Hack mini-game win")
        await message.reply(f"💻 Simulation solved! You won {format_money(reward)} (virtual currency).")
    else:
        await message.reply(f"💻 Simulation failed. You lost {format_money(25)} (virtual currency).")


@router.message(Command("bomb"))
async def bomb_game(message: Message, db_session: AsyncSession, db_user, **kwargs):
    """Simple virtual-coin bomb game."""
    wager = 20
    ok, balance = await deduct_coins(
        db_session, db_user.id, wager, "bomb_bet", "Virtual bomb game entry"
    )
    if not ok:
        await message.reply(f"💣 Bomb game costs {format_money(wager)}. Your balance: {format_money(balance)}.")
        return
    if random.random() < 0.55:
        reward = wager * 2
        await add_coins(db_session, db_user.id, reward, "bomb_win", "Virtual bomb game win")
        await message.reply(f"💣 You found the safe path! Reward: {format_money(reward)}.")
    else:
        await message.reply(f"💥 Boom! You lost {format_money(wager)} (virtual currency). Try again later.")


@router.message(Command("card"))
async def card_game(message: Message, db_session: AsyncSession, db_user, **kwargs):
    """Draw a virtual card against the bot; no real-money value."""
    wager = 25
    ok, balance = await deduct_coins(
        db_session, db_user.id, wager, "card_bet", "Virtual card game entry"
    )
    if not ok:
        await message.reply(f"🃏 Card game costs {format_money(wager)}. Your balance: {format_money(balance)}.")
        return
    player_card = random.randint(1, 13)
    bot_card = random.randint(1, 13)
    if player_card > bot_card:
        reward = wager * 2
        await add_coins(db_session, db_user.id, reward, "card_win", "Virtual card game win")
        result = f"🏆 You win! Reward: {format_money(reward)}."
    elif player_card == bot_card:
        await add_coins(db_session, db_user.id, wager, "card_draw", "Virtual card game refund")
        result = f"🤝 Draw — {format_money(wager)} returned."
    else:
        result = f"❌ Bot wins. You lost {format_money(wager)} (virtual currency)."
    ranks = {1: "A", 11: "J", 12: "Q", 13: "K"}
    player_label = ranks.get(player_card, str(player_card))
    bot_label = ranks.get(bot_card, str(bot_card))
    await message.reply(
        f"🃏 <b>Card Duel</b>\nYour card: <b>{player_label}</b> · Bot card: <b>{bot_label}</b>\n\n{result}",
        parse_mode="HTML",
    )
