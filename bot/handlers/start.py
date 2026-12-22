from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.filters import CommandStart, Command
from aiogram.fsm.context import FSMContext
from aiogram.exceptions import TelegramForbiddenError
from sqlalchemy import select
from datetime import datetime, timezone
from sqlalchemy.ext.asyncio import AsyncSession
from bot.database.models import SponsorButton
from bot.config import settings
from bot.keyboards.main_menu import main_menu_kb, group_main_menu_kb, back_button_kb
import structlog
from html import escape, unescape
import re

logger = structlog.get_logger()
router = Router()

COMMANDS_EN = (
    "👋 Hello {name}!\n\n"
    "📋 Available commands:\n\n"
    "💰 Economy:\n"
    "  /wallet — wallet and balance\n"
    "  /daily — daily reward\n"
    "  /weekly — weekly reward\n"
    "  /monthly — monthly reward\n"
    "  /transfer — transfer £\n"
    "  /referral — referral link\n\n"
    "🎮 Games:\n"
    "  /dice — dice roll\n"
    "  /rps — rock paper scissors\n"
    "  /quiz — quiz game\n"
    "  /wheel — wheel of fortune\n"
    "  /roulette — roulette\n"
    "  /ludo — Ludo race against Alexa\n"
    "  /bingo — Bingo number draw\n"
    "  /duel — duel\n\n"
    "🛡️ Group management:\n"
    "  /security — security settings\n"
    "  /settings — group settings\n"
    "  /stats — group statistics\n"
    "  /help — full command list\n\n"
    "Add ALEXA to your group and promote it to administrator for moderation and protection features."
)


def _get_commands(lang: str, name: str) -> str:
    return COMMANDS_EN.format(name=name)


def _detect_lang(tg_lang):
    return "en"


async def _active_sponsor_button(db_session):
    if db_session is None:
        return None
    now = datetime.now(timezone.utc)
    return await db_session.scalar(
        select(SponsorButton)
        .where(SponsorButton.expiry > now)
        .order_by(SponsorButton.id.desc())
        .limit(1)
    )


async def _send_add_group_prompt(message: Message, db_user=None, user=None, db_session=None):
    me = await message.bot.get_me()
    kb_rows = [
        [InlineKeyboardButton(text="➕ Add Me to Your Group", url=f"https://t.me/{me.username}?startgroup=true")],
        [
            InlineKeyboardButton(text="💬 Discussion Group", url="https://t.me/+dGq9_BqdD5hjYzk0"),
            InlineKeyboardButton(text="📢 Updates Channel", url="https://t.me/+X5aelUHksVRlODQ8"),
        ],
        [
            InlineKeyboardButton(text="💎 VIP Companion", callback_data="vip:open"),
            InlineKeyboardButton(text="📢 Paid Ads / Promote", callback_data="paid_ads_info"),
        ],
    ]
    sponsor = await _active_sponsor_button(db_session)
    if sponsor and sponsor.title and sponsor.url:
        kb_rows.append([InlineKeyboardButton(text=sponsor.title[:64], url=sponsor.url)])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
    user = user or message.from_user
    first_name = escape(user.first_name or "there") if user else "there"
    username_line = f"👤 @{escape(user.username)}\n" if user and user.username else ""
    caption = (
        "💜 ALEXA — YOUR GROUP'S VIP COMPANION\n\n"
        f"👋 Hey {first_name}!\n"
        "Welcome to ALEXA ✨\n\n"
        "🛡️ Smart Group Protection\n"
        "🎮 Fun Games & Rewards\n"
        "🤖 Smart AI Conversations\n\n"
        "🚀 FREE GROUP PROMOTION\n"
        "Want more people to discover your group?\n"
        "1️⃣ Add Alexa to your group.\n"
        "2️⃣ Make Alexa an administrator.\n"
        "3️⃣ Send your group link here for free promotion.\n\n"
        "👇 Choose an option below to get started."
    )
    # Use ordinary Unicode emoji and plain text. This avoids invalid custom-emoji
    # entities and ensures /start does not depend on a profile-photo/document ID.
    safe_caption = re.sub(r'<tg-emoji[^>]*>(.*?)</tg-emoji>', lambda match: match.group(1), caption)
    safe_caption = re.sub(r'</?b>', '', safe_caption)
    safe_caption = unescape(safe_caption)
    safe_caption = re.sub(r'<[^>]+>', '', safe_caption)

    try:
        # Reuse ALEXA's current Telegram profile photo when available.
        photos = await message.bot.get_user_profile_photos(me.id, limit=1)
        if photos.total_count and photos.photos:
            profile_photo = photos.photos[0][-1].file_id
            # Keep the interactive keyboard on a text message so all legacy
            # callback handlers continue to work with their existing behavior.
            await message.answer_photo(photo=profile_photo)
        await message.answer(safe_caption, reply_markup=kb, parse_mode=None)
        return True
    except TelegramForbiddenError as exc:
        # Telegram forbids outbound DMs when the user has not opened the bot,
        # blocked it, or the private chat is otherwise unavailable. Retrying
        # another message to the same chat cannot succeed and only creates noise.
        logger.info(
            "ALEXA welcome DM is unavailable; no retry attempted",
            user_id=getattr(user, "id", None),
            error=str(exc),
        )
        return False
    except Exception as exc:
        logger.warning("Could not send ALEXA welcome with profile photo; retrying text", error=str(exc))
        # A non-permission photo/markup failure may still allow a plain text welcome.
        try:
            await message.answer(safe_caption, reply_markup=kb, parse_mode=None)
            return True
        except TelegramForbiddenError as forbidden_exc:
            logger.info(
                "ALEXA welcome DM is unavailable; no retry attempted",
                user_id=getattr(user, "id", None),
                error=str(forbidden_exc),
            )
            return False
        except Exception as fallback_exc:
            logger.warning("Could not send ALEXA welcome with buttons; trying plain text once", error=str(fallback_exc))
            try:
                await message.answer(safe_caption, parse_mode=None)
                return True
            except TelegramForbiddenError as forbidden_exc:
                logger.info(
                    "ALEXA welcome DM is unavailable; no retry attempted",
                    user_id=getattr(user, "id", None),
                    error=str(forbidden_exc),
                )
                return False
            except Exception as final_exc:
                logger.warning("Could not send ALEXA welcome text", error=str(final_exc))
                return False

@router.message(CommandStart())
async def cmd_start(message: Message, _: callable, db_session: AsyncSession = None, db_user=None, state: FSMContext = None, **kwargs):
    if message.chat.type != "private":
        await message.answer("👋 ALEXA is active. Use /help to see available commands.")
        return
    args = message.text.split(maxsplit=1)[1] if len(message.text.split()) > 1 else ""
    # Dedicated deep link opens the member's private introduction setup.
    if args == "intro":
        if db_user:
            db_user.dm_started = True
        from bot.handlers.intro import start_intro_setup
        if state is not None:
            await start_intro_setup(message, state)
        else:
            await message.answer("Please send /setintro again to start your profile.")
        return
    # Dedicated Telegram deep link: https://t.me/<bot_username>?start=promotion
    # Opens the existing Free Group Promotion instructions directly, without
    # changing the normal /start welcome flow or any promotion verification logic.
    if args == "promotion":
        me = await message.bot.get_me()
        promotion_markup = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="➕ Add Me to Your Group", url=f"https://t.me/{me.username}?startgroup=true")],
            [InlineKeyboardButton(text="◀️ Back to Main Menu", callback_data="start:open")],
        ])
        await message.answer(
            "📣 <b>FREE GROUP PROMOTION</b>\n\n"
            "Promote your Telegram group through ALEXA.\n\n"
            "1. Add ALEXA to your Telegram group and promote her to Admin.\n"
            "2. Send your group link here by itself, or send <code>.done https://t.me/YourGroup</code>.\n"
            "3. Alexa will verify that she is an Admin in the group.\n"
            "4. After verification, your request will wait for the owner's approval.\n\n"
            "Once approved, your group will be promoted within <b>24 hours of approval</b>. 🚀",
            parse_mode="HTML",
            reply_markup=promotion_markup,
        )
        return
    if db_user:
        db_user.dm_started = True
    # The Mini App's "Open Alexa Bot" deep link must land on the real owner
    # panel, while the same payload remains harmless for every other user.
    if args == "owner" and message.from_user and message.from_user.id == settings.effective_owner_id:
        from bot.handlers.owner import owner_kb
        await message.answer(
            "👑 <b>ALEXA OWNER PANEL</b>\\n\\nOwner authentication verified. Choose a control below.",
            parse_mode="HTML",
            reply_markup=owner_kb(),
        )
        return
    if args.startswith("ref_") and db_session and db_user:
        try:
            raw_referrer_id = args[4:]
            referrer_id = int(raw_referrer_id)
            if referrer_id != db_user.id:
                from bot.database.models import User
                referrer = await db_session.get(User, referrer_id)
                if referrer and not referrer.is_bot and referrer.dm_started:
                    from bot.services.economy_service import process_referral
                    await process_referral(
                        db_session,
                        referrer_id=referrer_id,
                        new_user_id=db_user.id,
                    )
                else:
                    logger.info(
                        "Referral ignored: inviter not found or has not started DM",
                        referrer_id=referrer_id,
                    )
        except (TypeError, ValueError):
            logger.info("Referral ignored: invalid start payload")
        except Exception as exc:
            logger.warning("Could not process referral start payload", error=str(exc))
            raise
    # Always show the Alexa welcome screen on private /start.
    await _send_add_group_prompt(message, db_user, db_session=db_session)
    return



@router.callback_query(F.data == "paid_ads_info")
async def paid_ads_info(callback: CallbackQuery, **kwargs):
    text = (
        "📢 <b>PAID ADS / PROMOTE</b>\\n\\n"
        "Promote your channel, group, or service through ALEXA advertising placements.\\n"
        "For available placements and pricing, contact the ALEXA owner."
    )
    if callback.message:
        try:
            await callback.message.answer(text, parse_mode="HTML")
        except Exception:
            await callback.answer("Paid advertising information is temporarily unavailable.", show_alert=True)
            return
    await callback.answer()


@router.callback_query(F.data == "start:help")
async def start_help(callback: CallbackQuery, _: callable, **kwargs):
    try:
        from bot.handlers.help import build_help_text
        help_text = build_help_text(_)
        if callback.message.photo:
            await callback.message.delete()
            await callback.bot.send_message(
                callback.message.chat.id,
                help_text,
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="🧭 Help Sections", callback_data="menu:help")],
                    [InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu:main")],
                ]),
            )
        else:
            await callback.message.edit_text(
                help_text,
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="🧭 Help Sections", callback_data="menu:help")],
                    [InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu:main")],
                ]),
            )
    except Exception as exc:
        logger.warning("Could not open ALEXA help menu", error=str(exc))
        await callback.answer("Please use /help to see commands.", show_alert=True)
        return
    await callback.answer()


@router.callback_query(F.data == "start:promotion")
async def start_group_promotion(callback: CallbackQuery, **kwargs):
    text = (
        "📣 <b>FREE GROUP PROMOTION</b>\n\n"
        "Promote your Telegram group through ALEXA.\n\n"
        "1. Add ALEXA to your Telegram group and promote her to Admin.\n"
        "2. Send your group link here by itself, or send <code>.done https://t.me/YourGroup</code>.\n"
        "3. Alexa will verify that she is an Admin in the group.\n"
        "4. After verification, your request will wait for the owner's approval.\n\n"
        "Once approved, your group will be promoted within <b>24 hours of approval</b>. 🚀"
    )
    try:
        markup = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="➕ Add Me to Your Group", url=f"https://t.me/{(await callback.bot.get_me()).username}?startgroup=true")],
            [InlineKeyboardButton(text="◀️ Back to Commands", callback_data="start:open")],
        ])
        if callback.message.photo:
            await callback.message.edit_caption(text, parse_mode="HTML", reply_markup=markup)
        else:
            await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception as exc:
        logger.warning("Could not open group promotion instructions", error=str(exc))
        await callback.answer("Please open /start again.", show_alert=True)
        return
    await callback.answer()


@router.callback_query(F.data == "start:open")
async def start_open_menu(callback: CallbackQuery, _: callable, db_session: AsyncSession = None, **kwargs):
    if callback.message:
        chat_id = callback.message.chat.id
        try:
            await callback.message.delete()
        except Exception as exc:
            logger.info("Could not delete previous start screen", error=str(exc))
        name = callback.from_user.first_name or "User"
        await callback.bot.send_message(
            chat_id,
            _get_commands("en", name),
            reply_markup=main_menu_kb(_, is_owner=(callback.from_user.id == settings.effective_owner_id), sponsor_title=(s.title if (s := await _active_sponsor_button(db_session)) else None), sponsor_url=(s.url if s else None)),
        )
    await callback.answer()


@router.message(Command("menu"))
async def cmd_menu(message: Message, _: callable, db_user=None, **kwargs):
    if message.chat.type == "private" and db_user and not db_user.has_added_bot_to_group:
        await _send_add_group_prompt(message)
        return
    await message.answer(
        "🛡️ <b>ALEXA Menu</b>\nChoose a section:",
        reply_markup=main_menu_kb(_, is_owner=(message.from_user.id == settings.effective_owner_id)),
        parse_mode="HTML",
    )


@router.message(Command("language", "lang"))
async def cmd_language(message: Message, **kwargs):
    await message.answer("🌐 ALEXA currently supports English only.")


@router.message(F.text.startswith("/setlang_"))
async def set_language_cmd(message: Message, db_session: AsyncSession = None, db_user=None, **kwargs):
    if message.chat.type == "private" and db_user and not db_user.has_added_bot_to_group:
        await _send_add_group_prompt(message)
        return
    if db_user:
        db_user.language = "en"
        if db_session:
            try:
                await db_session.flush()
            except Exception:
                pass
    name = message.from_user.first_name or "User"
    await message.answer(
        "🌐 ALEXA uses English for all messages.\n\n" + _get_commands("en", name),
        reply_markup=main_menu_kb(None, is_owner=(message.from_user.id == settings.effective_owner_id)),
    )


@router.callback_query(F.data.startswith("lang:"))
async def lang_callback_fallback(callback: CallbackQuery, db_session: AsyncSession = None, db_user=None, **kwargs):
    if callback.message.chat.type == "private" and db_user and not db_user.has_added_bot_to_group:
        me = await callback.bot.get_me()
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="➕ Add ALEXA to Group", url=f"https://t.me/{me.username}?startgroup=true")
        ]])
        await callback.message.edit_text("👋 First, add ALEXA to your group. Then return here and use /start.", reply_markup=kb)
        await callback.answer()
        return
    if db_user:
        db_user.language = "en"
        if db_session:
            try:
                await db_session.flush()
            except Exception:
                pass
    name = callback.from_user.first_name or "User"
    await callback.message.edit_text(
        "🌐 ALEXA currently supports English only.\n\n" + _get_commands("en", name),
        reply_markup=main_menu_kb(None, is_owner=(callback.from_user.id == settings.effective_owner_id)),
    )
    await callback.answer()


@router.callback_query(F.data.in_({"menu:main", "menu:language", "menu:games", "menu:achievements"}))
async def menu_fallback(callback: CallbackQuery, _: callable, db_user=None, **kwargs):
    if callback.message.chat.type == "private" and db_user and not db_user.has_added_bot_to_group:
        me = await callback.bot.get_me()
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="➕ Add ALEXA to Group", url=f"https://t.me/{me.username}?startgroup=true")
        ]])
        await callback.message.edit_text("👋 First, add ALEXA to your group. Then return here and use /start.", reply_markup=kb)
        await callback.answer()
        return
    action = callback.data
    if action == "menu:language":
        await callback.message.edit_text(
            "🌐 ALEXA currently supports English only.",
            reply_markup=back_button_kb(_, "menu:main"),
        )
    elif action == "menu:games":
        from bot.keyboards.games import games_menu_kb
        await callback.message.edit_text("🎮 <b>Games</b>\nChoose a game:", reply_markup=games_menu_kb(_), parse_mode="HTML")
    elif action == "menu:achievements":
        from bot.keyboards.economy import rewards_menu_kb
        await callback.message.edit_text("🏅 <b>Achievements &amp; Rewards</b>", reply_markup=rewards_menu_kb(_), parse_mode="HTML")
    else:
        await callback.message.edit_text(
            _get_commands("en", callback.from_user.first_name or "User"),
            reply_markup=main_menu_kb(_, is_owner=(callback.from_user.id == settings.effective_owner_id)),
        )
    await callback.answer()


@router.callback_query(F.data == "group:main")
async def group_main_refresh(callback: CallbackQuery, **kwargs):
    if not callback.message or callback.message.chat.type not in ("group", "supergroup"):
        await callback.answer("This menu is available in groups.", show_alert=True)
        return
    await callback.message.edit_text(
        "🛡️ <b>ALEXA Group Menu</b>\nChoose a section:",
        parse_mode="HTML",
        reply_markup=group_main_menu_kb(None),
    )
    await callback.answer()
