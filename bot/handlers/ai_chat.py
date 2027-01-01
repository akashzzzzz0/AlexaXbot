"""Telegram integration for the supplied Alexa AI chat package.

All conversation generation, persona, memory, emotion and provider fallback live
inside the supplied alexa_ai package. This module only adapts Telegram updates.
"""
import asyncio
import html
import logging
import random
import re
import time
from datetime import datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.exceptions import TelegramBadRequest as BadRequest
from aiogram.enums import ChatType
from aiogram.types import Message, MessageEntity, ReplyParameters
from sqlalchemy import case, or_, update
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import settings
from bot.database.models import DailyAIUsage, GlobalSetting, User
from bot.handlers.vip import vip_plans_keyboard
from bot.services.alexa_chat_switch import is_chat_enabled
from bot.services.alexa_ai_runtime import get_brain

router = Router(name="alexa_ai_chat")
logger = logging.getLogger(__name__)
_bot_username = None
_bot_id = None

# Public Telegram packs supplied by the owner. Telegram resolves current file IDs
# at runtime, avoiding hard-coded sticker file IDs and extra runtime secrets.
_EMOJI_PACK_NAME = "fotidiki_by_fStikBot"
_STICKER_PACK_NAME = "video6104468803_by_vzrobot"
_EMOJI_PACK_LOADED = False
_EMOJI_PACK_LAST_ATTEMPT = 0.0
_EMOJI_PACK_RETRY_SECONDS = 60.0
_STICKER_PACK_LOADED = False
_PACK_STICKERS = []
_EMOJI_PACK_CUSTOM_IDS: dict[str, list[str]] = {}
_GROUP_GREETING_RE = re.compile(
    r"^(?:"
    r"(?:hi+|hello+|helo+|hey+|hui(?:\s+hui)+|hii+|alexa)"
    r"(?:\s+(?:how\s+are\s+you|how\s+r\s+u|how\s+are\s+u|hru|"
    r"how\s+you\s+doing|what\s+s\s+up|wassup|sup|kya\s+haal(?:\s+hai)?|"
    r"kaise\s+ho|kaisi\s+ho|kese\s+ho))?"
    r"|good\s*morning|good\s*night|good\s*evening|good\s*afternoon|gm|gn"
    r"|how\s+(?:are\s+you|r\s+u|are\s+u|you\s+doing)|hru"
    r"|what\s+s\s+up|wassup|sup|kya\s+haal(?:\s+hai)?|kaise\s+ho|kaisi\s+ho|kese\s+ho"
    r")$",
    re.IGNORECASE,
)
_GROUP_CHAT_REPLY_CHANCE = 0.35
_GROUP_REPLY_COOLDOWN_SECONDS = 30.0
_GROUP_LAST_RANDOM_REPLY_AT: dict[int, float] = {}
_GROUP_ADMIN_STATUS_CACHE: dict[int, tuple[bool, float]] = {}

# These process-local caches only affect short-lived lookup/rotation optimizations.
# Bound them so long-running bots do not retain one entry for every historical chat.
_GROUP_ADMIN_STATUS_CACHE_MAX_ENTRIES = 2048
_CUSTOM_EMOJI_ROTATION_MAX_ENTRIES = 4096


def _set_bounded_cache_value(cache, key, value, max_entries: int) -> None:
    """Store a cache value while evicting the oldest key only when adding a new one."""
    if key not in cache and len(cache) >= max_entries:
        cache.pop(next(iter(cache)))
    cache[key] = value


def _prune_group_admin_status_cache(now: float | None = None) -> int:
    """Remove expired admin-status entries and return the number removed."""
    current = time.monotonic() if now is None else now
    expired = [
        chat_id for chat_id, (_is_admin, expires_at)
        in _GROUP_ADMIN_STATUS_CACHE.items()
        if expires_at <= current
    ]
    for chat_id in expired:
        _GROUP_ADMIN_STATUS_CACHE.pop(chat_id, None)
    return len(expired)


def _remember_group_admin_status(chat_id: int, is_admin: bool, now: float | None = None) -> None:
    """Cache Telegram's admin result for 30 seconds with a strict entry bound."""
    current = time.monotonic() if now is None else now
    _prune_group_admin_status_cache(current)
    _set_bounded_cache_value(
        _GROUP_ADMIN_STATUS_CACHE,
        int(chat_id),
        (bool(is_admin), current + 30.0),
        _GROUP_ADMIN_STATUS_CACHE_MAX_ENTRIES,
    )


def _remember_custom_emoji_rotation(key: tuple[int, str], index: int) -> None:
    """Keep per-chat emoji rotation state bounded without changing approved IDs."""
    _set_bounded_cache_value(
        _CUSTOM_EMOJI_ROTATION,
        key,
        index,
        _CUSTOM_EMOJI_ROTATION_MAX_ENTRIES,
    )

CUSTOM_EMOJIS = {
    # Funny / Laughing
    "😂": ["6212795516514736394"],
    "🤣": ["6212990628289058865"],
    # Happy / Cute / Playful / Dancing
    "😁": ["5431902597323713199"],
    "☺️": ["5431811449527757792"],
    "😋": ["5431477051964025198"],
    "😜": ["5431825189128139554"],
    "🕺": ["6213158226502883526"],
    "🦕": ["5429213136047597208"],
    # Love / Affection / Blushing
    "😍": ["5431534123489456787"],
    "🥰": ["5431864183136217360", "5431730863056382465"],
    "💜": ["5434027768616614311"],
    "💝": ["5244542568955402041"],
    "🫀": ["5244841228096263454"],
    "🌼": ["5431724064123152798"],
    # Emotional / Sad / Pleading
    "🥺": ["6215471298320013406"],
    "🥹": ["5247034955657135950"],
    "😞": ["6213078189787322843", "5431525928691854014"],
    "😔": ["5431361998380100160"],
    "😥": ["5431498526800507104"],
    "🙏": ["6213025619387619728"],
    # Attitude / Smirk / Eye-roll
    "😎": ["6215334340402878120", "5431737571795302117"],
    "😏": ["5431708834169123919"],
    "😒": ["6212943168900438820"],
    "🙄": ["5431494631265169545"],
    "🤨": ["6215298228317853353"],
    "😐": ["5431794853774128339"],
    # Shocked / Shy / Sleepy
    "😮": ["6212735331138017114"],
    "😳": ["5431854227402026738"],
    "😪": ["5431368737183791045"],
    "🥱": ["5431642571413681487"],
    # Excited / Cute Reactions
    "🤩": ["5433825067635077339", "5436039896370279685", "5436147536840648902"],
    "⭐": ["6235720114910533330"],
    "🌟": ["5429508080041751441", "5431408036134547695", "5431350041191151583", "5246973606344281822", "5247191206567365077", "5247093633500335055", "5244887098346982163"],
    "🦦": ["5431666722014786155", "5431856267511494171"],
}
_CUSTOM_EMOJI_ROTATION: dict[tuple[int, str], int] = {}


def apply_custom_emojis(text: str, is_private: bool, chat_id: int | None = None) -> str:
    """Escape AI text for Telegram HTML and animate at most two private-chat emojis."""
    raw_text = str(text or "")
    escaped = html.escape(raw_text, quote=False)
    if not is_private:
        return escaped

    pattern = re.compile("|".join(
        re.escape(emoji) for emoji in sorted(CUSTOM_EMOJIS, key=len, reverse=True)
    ))
    chat_key = int(chat_id or 0)
    replacements = 0

    def replace(match: re.Match) -> str:
        nonlocal replacements
        emoji = match.group(0)
        if replacements >= 2:
            return emoji
        ids = CUSTOM_EMOJIS[emoji]
        rotation_key = (chat_key, emoji)
        index = _CUSTOM_EMOJI_ROTATION.get(rotation_key, 0)
        custom_id = ids[index % len(ids)]
        _remember_custom_emoji_rotation(rotation_key, (index + 1) % len(ids))
        replacements += 1
        return f'<tg-emoji emoji-id="{custom_id}">{emoji}</tg-emoji>'

    return pattern.sub(replace, escaped)


_PRIVATE_COMPANION_GATE = (
    "💔 Aaj ke aapke 10 free messages khatam ho gaye hain!\n\n"
    "Unlimited private chat aur full conversation memory jari rakhne ke liye VIP unlock karein 👑"
)
_NORMAL_PROVIDER_ORDER = ("gemini", "openai", "cloudflare")
_VIP_PROVIDER_ORDER = ("groq", "cloudflare")
_FLIRTY_MESSAGE_RE = re.compile(
    r"\b(?:i\s+love\s+you|love\s+you|miss\s+you|kiss(?:\s+me)?|hug\s+me|"
    r"date\s+me|be\s+my|girlfriend|boyfriend|sweetheart|darling|babe|baby|cutie|"
    r"meri\s+jaan|jaan(?:u)?|tumse\s+pyaar|tum\s+se\s+pyaar|"
    r"pyaar\s+kart[ae]\s+hoon|mujhse\s+shaadi|marry\s+me|flirt|romantic)\b",
    re.IGNORECASE,
)


def _is_bot_owner(user_id: int) -> bool:
    """Recognize either configured owner ID without relying on a database VIP row."""
    owner_ids = {
        int(owner_id)
        for owner_id in (settings.OWNER_ID, settings.BOT_OWNER_ID)
        if owner_id
    }
    return int(user_id) in owner_ids


def _is_active_vip(db_user) -> bool:
    if not db_user or not getattr(db_user, "is_vip", False):
        return False
    expiry = getattr(db_user, "vip_expiry", None)
    if expiry is None:
        # Keep compatibility with deployments that expose the alternate column name.
        expiry = getattr(db_user, "vip_expires_at", None)
    if expiry is None:
        return False
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    return expiry > datetime.now(timezone.utc)


def _has_private_chat_access(user_id: int, db_user) -> bool:
    """Owner bypass and active VIP are evaluated before the free-message gate."""
    return _is_bot_owner(user_id) or _is_active_vip(db_user)


def _is_flirty_message(text: str) -> bool:
    return bool(_FLIRTY_MESSAGE_RE.search(str(text or "")))


async def _consume_free_companion_message(db_session, db_user) -> int | None:
    """Atomically consume one of ten free DM messages in a rolling 24-hour window."""
    if db_session is None or db_user is None:
        return None
    now = datetime.now(timezone.utc)
    reset_before = now - timedelta(hours=24)
    dialect = db_session.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as dialect_insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as dialect_insert
    else:
        # The supported production/test databases are PostgreSQL and SQLite.
        raise RuntimeError(f"Unsupported daily AI usage database dialect: {dialect}")

    expired = DailyAIUsage.window_started_at <= reset_before
    statement = dialect_insert(DailyAIUsage).values(
        user_id=db_user.id, used_count=1, window_started_at=now
    )
    statement = statement.on_conflict_do_update(
        index_elements=[DailyAIUsage.user_id],
        set_={
            "used_count": case(
                (expired, 1), else_=DailyAIUsage.used_count + 1
            ),
            "window_started_at": case(
                (expired, now), else_=DailyAIUsage.window_started_at
            ),
        },
        where=or_(expired, DailyAIUsage.used_count < 10),
    ).returning(DailyAIUsage.used_count)
    result = await db_session.execute(statement)
    used = result.scalar_one_or_none()
    if used is None:
        return None
    return int(used)


async def _reply_with_provider_profile(brain, chat_id, user_id, display_name, text, *, is_group, vip_mode):
    """Apply request-local provider and prompt settings without mutating shared pool state."""
    from alexa_ai.providers import reset_request_profile, set_request_profile

    provider_order = _VIP_PROVIDER_ORDER if vip_mode else _NORMAL_PROVIDER_ORDER
    system_prompt = None
    if vip_mode:
        configured_prompt = str(getattr(settings, "VIP_COMPANION_PROMPT", "") or "")
        system_prompt = configured_prompt.replace("\\n", "\n")
    token = set_request_profile(provider_order=provider_order, system_prompt=system_prompt)
    try:
        return await brain.reply_rich(
            chat_id, user_id, display_name, text, is_group=is_group
        )
    finally:
        reset_request_profile(token)


def _is_group_greeting(text: str) -> bool:
    normalized = re.sub(r"[\W_]+", " ", str(text or "").casefold()).strip()
    return bool(_GROUP_GREETING_RE.fullmatch(normalized))


def _should_process_chat_message(text: str, chat_enabled: bool) -> bool:
    """Allow deterministic local greetings even while provider-backed AI chat is off."""
    return bool(chat_enabled or _is_group_greeting(text))


async def _is_bot_group_admin(message: Message) -> bool:
    """Fail closed: group AI chat is available only while Alexa is an admin."""
    chat_id = int(message.chat.id)
    now = time.monotonic()
    cached = _GROUP_ADMIN_STATUS_CACHE.get(chat_id)
    if cached and cached[1] > now:
        return cached[0]

    try:
        member = await message.bot.get_chat_member(
            chat_id=chat_id, user_id=message.bot.id
        )
    except Exception:
        # If Telegram cannot confirm the bot's role, do not start group AI chat.
        logger.debug(
            "Could not verify Alexa admin status for group %s; keeping AI chat silent",
            chat_id,
            exc_info=True,
        )
        _GROUP_ADMIN_STATUS_CACHE.pop(chat_id, None)
        return False

    status = getattr(member.status, "value", member.status)
    is_admin = status in {"administrator", "creator"}
    _remember_group_admin_status(chat_id, is_admin, now)
    return is_admin


@router.my_chat_member()
async def refresh_group_admin_status(event) -> None:
    """Update the AI-chat gate immediately when Alexa is promoted or demoted."""
    if event.chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
        return
    status = getattr(
        event.new_chat_member.status,
        "value",
        event.new_chat_member.status,
    )
    _remember_group_admin_status(
        int(event.chat.id), status in {"administrator", "creator"}
    )


def _message_is_addressed_to_another_member(message: Message, text: str) -> bool:
    """Do not answer greetings that belong to another member's conversation."""
    if message.chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
        return False
    replied = message.reply_to_message
    if replied and replied.from_user and replied.from_user.id != message.bot.id:
        return True
    entities = getattr(message, "entities", None) or getattr(message, "caption_entities", None) or []
    for entity in entities:
        entity_type = getattr(entity.type, "value", entity.type)
        if entity_type == "text_mention":
            if entity.user and entity.user.id != message.bot.id:
                return True
        elif entity_type == "mention":
            mention = text[entity.offset:entity.offset + entity.length].casefold()
            if not (_bot_username and mention == "@" + _bot_username):
                return True
    return False


def _local_greeting_reply(text: str, now=None) -> str | None:
    """Choose a varied, natural greeting using Mumbai-local time."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    normalized = re.sub(r"[\W_]+", " ", str(text or "").casefold()).strip()
    if not _is_group_greeting(normalized):
        return None
    current = now or datetime.now(ZoneInfo("Asia/Kolkata"))
    hour = current.hour

    # Five distinct greeting replies per time window (20 total). Random selection
    # avoids Alexa sounding like a fixed auto-responder in repeated conversations.
    if 5 <= hour < 12:
        greeting_replies = (
            "Hey! Subah kaisi ja rahi hai?",
            "Hi! Aaj ka din kaisa shuru hua?",
            "Hello! Aaj kya plan hai?",
            "Arey hey, nashta ho gaya ya abhi baaki hai?",
            "Hii! Aaj ka mood kaisa hai?",
        )
        checkin_replies = (
            "Main theek hoon, tum batao subah kaisi ja rahi hai?",
            "Sab badhiya! Tumhara din kaisa start hua?",
            "Main mast, tum sunao aaj kya scene hai?",
        )
    elif 12 <= hour < 17:
        greeting_replies = (
            "Hey! Din kaisa ja raha hai?",
            "Hi! Abhi kya chal raha hai?",
            "Hello! Aaj ka din kaisa guzar raha?",
            "Arey hey, lunch ho gaya?",
            "Hii! Aaj kuch interesting hua?",
        )
        checkin_replies = (
            "Main badhiya hoon, tumhara din kaisa ja raha hai?",
            "Sab theek! Tum sunao, kya chal raha hai?",
            "Main mast, tumhara afternoon kaisa ja raha?",
        )
    elif 17 <= hour < 21:
        greeting_replies = (
            "Hey! Kaisa tha aaj ka din?",
            "Hi! Shaam kaisi guzar rahi hai?",
            "Hello! Aaj kya kya hua?",
            "Arey hey, din bhar kya busy rahe?",
            "Hii! Ab tak ka din kaisa raha?",
        )
        checkin_replies = (
            "Main theek hoon, tum batao aaj ka din kaisa raha?",
            "Sab badhiya! Tumhari shaam kaisi ja rahi hai?",
            "Main mast, aaj kya interesting hua tumhare saath?",
        )
    else:
        greeting_replies = (
            "Hey! Abhi tak jaag rahe ho, sab khairiyat?",
            "Hi! Raat kaisi guzar rahi hai?",
            "Hello! Aaj ka din kaisa raha?",
            "Arey hey, sone se pehle kya haal chaal?",
            "Hii! Aaj ka din theek guzra?",
        )
        checkin_replies = (
            "Main theek hoon, tum batao raat kaisi ja rahi hai?",
            "Sab badhiya! Tumhara din kaisa guzra?",
            "Main mast, ab tum sunao sab kaisa hai?",
        )

    if any(phrase in normalized for phrase in (
        "how are you", "how r u", "how are u", "hru", "how you doing",
        "what s up", "wassup", "sup", "kya haal", "kaise ho", "kaisi ho", "kese ho",
    )):
        return random.choice(checkin_replies)
    if normalized in {"good morning", "gm"}:
        if 5 <= hour < 12:
            return "Good morning! Aaj ka din acha guzre."
        if hour < 12:
            return "Abhi to subah hai."
        return "Abhi " + ("raat" if hour >= 21 or hour < 5 else "din ka doosra hissa") + " hai."
    if normalized == "good afternoon":
        if 12 <= hour < 17:
            return "Good afternoon! Din kaisa ja raha hai?"
        if hour < 12:
            return "Abhi subah hai, afternoon thodi der mein hoga."
        return "Abhi afternoon guzar chuki hai."
    if normalized == "good evening":
        if 17 <= hour < 21:
            return "Good evening! Sab theek chal raha?"
        return "Abhi evening nahi hui."
    if normalized in {"good night", "gn"}:
        if hour >= 21 or hour < 5:
            return "Good night! Aaram se sona."
        if hour < 12:
            return "Abhi to subah hai, itni jaldi good night?"
        return "Abhi to din hai, itni jaldi good night?"
    if normalized == "alexa":
        return "Haan, bolo?"
    return random.choice(greeting_replies)

def _should_reply_to_group_message(chat_id: int, user_id: int, text: str) -> bool:
    """Always answer standalone greetings; occasionally join other group conversations."""
    if _is_group_greeting(text):
        return True
    if _group_random_reply_on_cooldown(chat_id):
        return False
    return random.random() < _GROUP_CHAT_REPLY_CHANCE


def _group_random_reply_on_cooldown(chat_id: int, now: float | None = None) -> bool:
    """Return whether this group is still inside its random-reply cooldown."""
    last_reply = _GROUP_LAST_RANDOM_REPLY_AT.get(int(chat_id))
    if last_reply is None:
        return False
    current = time.monotonic() if now is None else now
    if current - last_reply >= _GROUP_REPLY_COOLDOWN_SECONDS:
        _GROUP_LAST_RANDOM_REPLY_AT.pop(int(chat_id), None)
        return False
    return True


def _record_group_random_reply(chat_id: int, now: float | None = None) -> None:
    """Start the per-group cooldown after Alexa actually sends a random reply."""
    current = time.monotonic() if now is None else now
    # Bound memory use on long-running, low-memory bot containers.
    if len(_GROUP_LAST_RANDOM_REPLY_AT) > 2048:
        cutoff = current - _GROUP_REPLY_COOLDOWN_SECONDS
        expired = [
            group_id for group_id, replied_at in _GROUP_LAST_RANDOM_REPLY_AT.items()
            if replied_at <= cutoff
        ]
        for group_id in expired:
            _GROUP_LAST_RANDOM_REPLY_AT.pop(group_id, None)
    _GROUP_LAST_RANDOM_REPLY_AT[int(chat_id)] = current

def _is_single_word_group_message(text: str) -> bool:
    """Identify one-word group posts, such as the entries sent during word games."""
    words = re.findall(r"[^\W_]+(?:['’-][^\W_]+)*", str(text or ""), flags=re.UNICODE)
    return len(words) == 1


async def _load_reaction_packs(bot) -> None:
    """Load the owner's packs; retry failed/empty custom-emoji loads without hammering Telegram."""
    global _EMOJI_PACK_LOADED, _EMOJI_PACK_LAST_ATTEMPT
    global _STICKER_PACK_LOADED, _PACK_STICKERS, _EMOJI_PACK_CUSTOM_IDS
    now = time.monotonic()
    if not _EMOJI_PACK_LOADED and now - _EMOJI_PACK_LAST_ATTEMPT >= _EMOJI_PACK_RETRY_SECONDS:
        _EMOJI_PACK_LAST_ATTEMPT = now
        try:
            emoji_set = await bot.get_sticker_set(name=_EMOJI_PACK_NAME)
            loaded_ids: dict[str, list[str]] = {}
            for sticker in getattr(emoji_set, "stickers", ()) or ():
                emoji = getattr(sticker, "emoji", None)
                custom_id = getattr(sticker, "custom_emoji_id", None)
                is_animated = (
                    getattr(sticker, "is_animated", False)
                    or getattr(sticker, "is_video", False)
                )
                if emoji and custom_id and is_animated:
                    ids = loaded_ids.setdefault(emoji, [])
                    custom_id = str(custom_id)
                    if custom_id not in ids:
                        ids.append(custom_id)
            if loaded_ids:
                _EMOJI_PACK_CUSTOM_IDS = loaded_ids
                _EMOJI_PACK_LOADED = True
                logger.info(
                    "Loaded %d animated custom emoji from Telegram pack %s",
                    sum(len(ids) for ids in loaded_ids.values()),
                    _EMOJI_PACK_NAME,
                )
            else:
                # Do not mark an empty/incorrect pack as loaded. A transient Telegram
                # response or a static-only set must not permanently disable chat emoji.
                logger.warning(
                    "Telegram pack %s returned no animated custom-emoji IDs; will retry",
                    _EMOJI_PACK_NAME,
                )
        except Exception:
            logger.warning(
                "Could not load Telegram animated emoji pack %s; will retry",
                _EMOJI_PACK_NAME,
                exc_info=True,
            )
    if not _STICKER_PACK_LOADED:
        try:
            sticker_set = await bot.get_sticker_set(name=_STICKER_PACK_NAME)
            _PACK_STICKERS = list(sticker_set.stickers or [])
            _STICKER_PACK_LOADED = True
        except Exception:
            logger.debug("Could not load Alexa video sticker pack", exc_info=True)


def _sticker_reaction_emoji(text: str) -> set[str]:
    """Return emoji themes that fit the current exchange, if any."""
    value = (text or "").casefold()
    themes = (
        (("😂", "🤣", "😆", "😹", "😜"), ("haha", "hehe", "lol", "lmao", "joke", "funny", "😂", "🤣")),
        (("❤️", "😍", "🥰", "😘", "🫶"), ("thanks", "thank you", "love", "cute", "sweet", "❤️", "🥰", "😘")),
        (("😭", "😢", "🥺", "😔"), ("sad", "miss", "sorry", "cry", "upset", "😭", "😢", "🥺")),
        (("🎉", "🥳", "👏", "✨"), ("congrats", "congratulations", "happy birthday", "well done", "yay", "🎉", "🥳")),
        (("😮", "😳", "😱"), ("really?", "seriously", "shocked", "surprise", "omg", "😮", "😳", "😱")),
        (("😡", "😠", "🙄"), ("angry", "annoyed", "irritated", "ugh", "😡", "😠", "🙄")),
    )
    for emojis, words in themes:
        if any(word in value for word in words):
            return set(emojis)
    return set()


def _emoji_id_map() -> dict[str, list[str]]:
    """Legacy owner-provided mappings retained for non-chat features such as welcome messages."""
    return _EMOJI_PACK_CUSTOM_IDS if _EMOJI_PACK_LOADED else _CUSTOM_EMOJI_IDS


def _chat_emoji_id_map() -> dict[str, list[str]]:
    """Return only the 50 exact custom-emoji IDs supplied by the owner.

    Live sticker-set lookup is deliberately not merged into chat output: it can
    return IDs outside the approved list and make Telegram rendering inconsistent.
    """
    return {emoji: list(ids) for emoji, ids in _CUSTOM_EMOJI_IDS.items()}


def _pack_emoji_for_context(text: str, emoji_map=None) -> str | None:
    """Choose an animated custom emoji only from the exact configured Telegram pack."""
    value = (text or "").casefold()
    available_ids = _chat_emoji_id_map() if emoji_map is None else emoji_map
    themes = (
        (("namaste", "salaam", "hello", "hi ", "hey", "good morning", "good night"), ("🙂", "🌸", "✨", "🌼", "🌟")),
        (("thank", "shukriya", "thanks", "appreciate"), ("🫶", "❤️", "🥹", "😘")),
        (("congrat", "well done", "yay", "celebrat", "birthday"), ("🎊", "✨", "🌟")),
        (("haha", "hehe", "lol", "funny", "joke"), ("😆", "😜", "😁")),
        (("sad", "sorry", "miss you", "upset"), ("😭", "😔", "🥹")),
    )
    for triggers, candidates in themes:
        if any(trigger in value for trigger in triggers):
            available = [
                emoji for emoji in candidates
                if available_ids.get(emoji)
            ]
            return random.choice(available) if available else None
    return None


def _random_pack_emoji(emoji_map=None) -> str | None:
    """Choose an emoji glyph only from the configured animated custom-emoji pack."""
    mapping = _chat_emoji_id_map() if emoji_map is None else emoji_map
    available = [emoji for emoji, ids in mapping.items() if ids]
    return random.choice(available) if available else None


# Restore the original Alexa mood categories and owner-supplied animated IDs.
# Selection is based on Alexa's generated reply first, then the user's message.
_MOOD_EMOJI_CANDIDATES = {
    "funny": ("😆", "😋", "😜", "😛", "😁"),
    "happy": ("🌟", "🤩", "🎊", "✨"),
    "sad": ("😔", "😥", "😪", "😭", "🥹"),
    "angry": ("🙄", "😠", "😏"),
    "love": ("😍", "🥰", "😘", "🫶", "❤️", "💜", "🖤"),
    "surprise": ("😳", "🤩", "😨", "😰"),
    "greeting": ("☺️", "🌼", "😁", "🌸", "🙂"),
    "attitude": ("😎", "😏", "🦕", "🦦", "🥱"),
}


def _emotion_category(text: str) -> str | None:
    value = (text or "").casefold()
    rules = (
        ("funny", r"haha|hehe|lol|lmao|rofl|mazak|mazaak|funny|😂|🤣|😹|😆|😜"),
        ("sad", r"sad|cry|dukhi|udaas|udas|mood off|miss you|bura lag|😢|😭|🥺|💔|😔|😞"),
        ("angry", r"angry|gussa|ghussa|naraz|irritated|🙄|😡|🤬|😠|😤"),
        ("love", r"thanks|thank you|shukriya|pyaar|pyar|cute|beautiful|love|😍|🥰|😘|💕|💜|🖤"),
        ("surprise", r"wow|omg|shocked|surprised|seriously|really|no way|😮|😱|🤯|😳"),
        ("happy", r"congrats|congratulations|mubarak|well done|shabash|zabardast|amazing|awesome|great|maza|mazza|khushi|khush|enjoy|fun|🎉|🥳|🏆|💯|😊|😄|😁"),
        ("greeting", r"^\s*(?:hi+|hello+|helo+|hey+|salam|assalamualaikum|aoa|bye+|good\s+(?:morning|afternoon|evening|night)|good day|gm|gn|morning|afternoon|evening)\b"),
        ("attitude", r"attitude|boss|savage|swag|😎|😏|🗿"),
    )
    for category, pattern in rules:
        if re.search(pattern, value, re.IGNORECASE):
            return category
    return None


def _mood_custom_emoji(reply_text: str, user_text: str = "", emoji_map=None) -> str | None:
    """Return one owner-mapped animated emoji for a clear reply/user mood; neutral stays clean."""
    mapping = _chat_emoji_id_map() if emoji_map is None else emoji_map
    category = _emotion_category(reply_text) or _emotion_category(user_text)
    candidates = _MOOD_EMOJI_CANDIDATES.get(category or "", ())
    available = [emoji for emoji in candidates if mapping.get(emoji)]
    return random.choice(available) if available else None


def _polish_alexa_reply(text: str) -> str:
    """Normalize common masculine first-person forms in Alexa's Roman Urdu replies."""
    polished = str(text or "")
    replacements = (
        (r"\bdunga\b", "dungi"),
        (r"\bkarunga\b", "karungi"),
        (r"\bbolunga\b", "bolungi"),
        (r"\bbataunga\b", "bataungi"),
        (r"\bjaunga\b", "jaungi"),
        (r"\baaunga\b", "aaungi"),
        (r"\brahunga\b", "rahungi"),
        (r"\blunga\b", "lungi"),
        (r"\bsamajh\s+gaya\b", "samajh gayi"),
        (r"\bgaya\s+hoon\b", "gayi hoon"),
        (r"\braha\s+hoon\b", "rahi hoon"),
        (r"\b(main\s+)tha\b", r"\1thi"),
    )
    for pattern, replacement in replacements:
        polished = re.sub(pattern, replacement, polished, flags=re.IGNORECASE)

    polished = re.sub(
        r"(^|[.!?]\s+)maaf\s+kar(?:o)?\b",
        lambda match: match.group(1) + "Sorry yaar",
        polished,
        flags=re.IGNORECASE,
    )
    return polished


def _prepare_chat_text_emojis(text: str, user_text: str = "", emoji_map=None):
    """Remove ordinary emoji and append exactly one approved animated emoji at the end."""
    mapping = _chat_emoji_id_map() if emoji_map is None else emoji_map
    raw_text = str(text or "")
    # Strip every emoji glyph, including mapped glyphs emitted by the model, so
    # the only visible emoji is the custom-emoji entity appended below.
    cleaned = re.sub(
        r"[\U0001F000-\U0001FAFF\U0001FC00-\U0001FFFF"
        r"\U00002600-\U000027BF\U00002300-\U000023FF"
        r"\U0001F1E6-\U0001F1FF\U0001F3FB-\U0001F3FF"
        r"\u20E3\uFE0E\uFE0F\u200D]",
        "",
        raw_text,
    )
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+([,.;!?])", r"\1", cleaned).rstrip()
    replacement = (
        _mood_custom_emoji(raw_text, user_text, emoji_map=mapping)
        or _pack_emoji_for_context(raw_text + " " + user_text, emoji_map=mapping)
        or _random_pack_emoji(emoji_map=mapping)
    )
    if replacement and mapping.get(replacement):
        # Telegram entity offsets and message limits use UTF-16 code units.
        # Reserve one unit for the separating space and two for the emoji.
        def _truncate_utf16(value: str, limit: int) -> str:
            encoded = value.encode("utf-16-le")[: limit * 2]
            # Drop a dangling high surrogate if the boundary splits a pair.
            return encoded.decode("utf-16-le", errors="ignore")

        cleaned = _truncate_utf16(cleaned, 3997).rstrip()
        cleaned = f"{cleaned} {replacement}".strip()
    else:
        cleaned = cleaned[:4000]
    entities = _custom_emoji_entities(cleaned, emoji_map=mapping)
    return cleaned, entities


async def _maybe_send_pack_emoji(message: Message, items) -> bool:
    """Ensure replies without inline text/custom emoji still receive one pack emoji."""
    if any(getattr(item, "kind", None) == "text" and str(getattr(item, "value", "")).strip() for item in items):
        return False
    if any(
        getattr(item, "kind", None) == "emoji"
        and _custom_emoji_id(str(getattr(item, "value", "")))
        for item in items
    ):
        return False
    combined = " ".join(
        str(getattr(item, "value", "")) for item in items
        if getattr(item, "kind", None) in {"text", "emoji"}
    )
    emoji = _pack_emoji_for_context(combined) or _random_pack_emoji()
    emoji_id = _custom_emoji_id(emoji, emoji_map=_chat_emoji_id_map()) if emoji else None
    if not emoji_id:
        return False
    try:
        await message.bot.send_message(
            message.chat.id,
            emoji,
            entities=[MessageEntity(
                type="custom_emoji", offset=0,
                length=len(emoji.encode("utf-16-le")) // 2,
                custom_emoji_id=emoji_id,
            )],
            reply_parameters=ReplyParameters(message_id=message.message_id),
        )
        return True
    except Exception:
        logger.debug("Could not send Alexa premium pack emoji", exc_info=True)
        return False


async def _maybe_send_pack_sticker(message: Message, items) -> bool:
    """Occasionally add one context-matched pack sticker, never on every reply."""
    import random

    if not _PACK_STICKERS or not items:
        return False
    if any(getattr(item, "kind", None) == "sticker" for item in items):
        return False
    reply_text = " ".join(
        str(getattr(item, "value", "")) for item in items
        if getattr(item, "kind", None) == "text"
    )
    theme = _sticker_reaction_emoji(
        (message.text or message.caption or "") + " " + reply_text
    )
    if not theme or random.random() >= 0.16:
        return False
    candidates = [
        sticker for sticker in _PACK_STICKERS
        if getattr(sticker, "emoji", None) in theme
    ]
    if not candidates:
        return False
    sticker = random.choice(candidates)
    try:
        await message.bot.send_sticker(
            message.chat.id,
            sticker.file_id,
            reply_parameters=ReplyParameters(message_id=message.message_id),
        )
        return True
    except Exception:
        logger.debug("Could not send Alexa pack sticker", exc_info=True)
        return False



async def _is_direct_call(message: Message, text: str) -> bool:
    global _bot_username, _bot_id
    if message.chat.type == ChatType.PRIVATE:
        return True
    if message.reply_to_message and message.reply_to_message.from_user:
        if message.reply_to_message.from_user.id == message.bot.id:
            return True
    if _bot_username is None or _bot_id is None:
        try:
            me = await message.bot.get_me()
            _bot_username = (me.username or "").casefold()
            _bot_id = me.id
        except Exception:
            _bot_username, _bot_id = "", message.bot.id
    entities = getattr(message, "entities", None) or getattr(message, "caption_entities", None) or []
    for entity in entities:
        entity_type = getattr(entity.type, "value", entity.type)
        if entity_type == "text_mention" and entity.user and entity.user.id == message.bot.id:
            return True
        if entity_type == "mention" and _bot_username:
            mention = text[entity.offset:entity.offset + entity.length].casefold()
            if mention == "@" + _bot_username:
                return True
    return bool(
        re.search(r"(?i)(?<![\w@])alexa(?![\w])", text)
        or (_bot_username and re.search(
            rf"(?i)(?<![\w@])@{re.escape(_bot_username)}(?![\w])", text
        ))
    )


def _clean_direct_text(text: str, username: str) -> str:
    value = text or ""
    if username:
        value = re.sub(rf"(?i)(?<![\w@])@{re.escape(username)}(?![\w])", "", value)
    value = re.sub(r"(?i)^\s*alexa\b[\s,:;.!?—-]*", "", value)
    return value.strip() or "Alexa"


async def _owner_chat_enabled(db_session: AsyncSession | None) -> bool:
    if not is_chat_enabled():
        return False
    if db_session is None:
        return True
    try:
        setting = await db_session.get(GlobalSetting, "owner_ai_chat_enabled")
        return setting is None or setting.value != "0"
    except Exception:
        logger.warning("Could not read owner AI chat switch; allowing chat", exc_info=True)
        return True


async def _keep_typing(bot, chat_id: int) -> None:
    """Refresh Telegram's short-lived typing status until generation ends."""
    while True:
        try:
            await bot.send_chat_action(chat_id=chat_id, action="typing")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("Could not refresh Alexa typing status", exc_info=True)
        await asyncio.sleep(4)



_CUSTOM_EMOJI_IDS = {
    "🌟": ["5429329916208379953", "5429508080041751441", "5431408036134547695", "5431350041191151583", "5431690206895959579", "5435945896716037784"],
    "🦕": ["5429213136047597208"],
    "🖤": ["5431506068763076885"],
    "🙄": ["5431494631265169545"],
    "😋": ["5431477051964025198"],
    "😞": ["5431525928691854014"],
    "😎": ["5431737571795302117"],
    "😏": ["5431708834169123919"],
    "😆": ["5431667752806934873"],
    "😍": ["5431534123489456787"],
    "😔": ["5431361998380100160"],
    "😥": ["5431498526800507104"],
    "🦦": ["5431856267511494171"],
    "😁": ["5431902597323713199"],
    "😪": ["5431368737183791045"],
    "🥰": ["5431864183136217360", "5431730863056382465"],
    "🥱": ["5431642571413681487"],
    "😐": ["5431794853774128339"],
    "😳": ["5431854227402026738"],
    "😜": ["5431825189128139554"],
    "☺️": ["5431811449527757792", "5436151505390434632", "5436017223237923905"],
    "✋": ["5431640806182123285"],
    "🌼": ["5431724064123152798"],
    "💜": ["5434027768616614311"],
    "🤩": ["5436147536840648902", "5436039896370279685", "5433825067635077339", "5433870383835018558", "5435918340205863147", "5435920650898275023", "5435976378098939314", "5436015857438321155", "5434144321144127338", "5435907366564424575", "5436073989820674364", "5435977761078409152"],
    "🌧": ["5436055912303324345", "5436077193866276079", "5433646787837590169"],
    "😛": ["5433660888215221686"],
    "🗿": ["5436048907211666885"],
    "😶": ["5436017532475567354"],
}

def _strip_unmapped_emoji(text: str, emoji_map: dict[str, list[str]] | None = None) -> str:
    """Keep only emoji mapped to the selected set; never leak ordinary Unicode emoji."""
    value = text or ""
    emoji_map = _emoji_id_map() if emoji_map is None else emoji_map
    variants = set()
    for emoji in emoji_map:
        variants.add(emoji)
        variants.add(emoji.replace(chr(0xFE0F), "").replace(chr(0xFE0E), ""))
        variants.add(emoji + chr(0xFE0F))
        variants.add(emoji + chr(0xFE0E))
    mapped_pattern = re.compile("|".join(
        re.escape(item) for item in sorted(variants, key=len, reverse=True)
    )) if variants else re.compile(r"(?!)")
    protected = []

    def protect(match):
        protected.append(match.group())
        return f"\uE000{len(protected) - 1}\uE001"

    value = mapped_pattern.sub(protect, value)
    # Emoji presentation blocks, regional flags, keycap marks, skin tones,
    # joiners and variation selectors. Mapped glyphs are protected above.
    value = re.sub(
        r"[\U0001F000-\U0001FAFF\U0001FC00-\U0001FFFF"
        r"\U00002600-\U000027BF\U00002300-\U000023FF"
        r"\U0001F1E6-\U0001F1FF\U0001F3FB-\U0001F3FF"
        r"\u20E3\uFE0E\uFE0F\u200D]",
        "",
        value,
    )
    for index, emoji in enumerate(protected):
        value = value.replace(f"\uE000{index}\uE001", emoji)
    value = re.sub(r"[ \t]{2,}", " ", value)
    value = re.sub(r"\s+([,.;!?])", r"\1", value)
    return value.strip()


def _custom_emoji_id(value: str, emoji_map: dict[str, list[str]] | None = None) -> str | None:
    normalized = value.replace(chr(0xFE0F), "").replace(chr(0xFE0E), "")
    emoji_ids = _emoji_id_map() if emoji_map is None else emoji_map
    ids = (
        emoji_ids.get(value)
        or emoji_ids.get(normalized)
        or next(
            (candidate_ids for candidate, candidate_ids in emoji_ids.items()
             if candidate.replace(chr(0xFE0F), "").replace(chr(0xFE0E), "") == normalized),
            None,
        )
    )
    if not ids:
        return None
    import random
    return random.choice(ids)


def _custom_emoji_entities(
    text: str, emoji_map: dict[str, list[str]] | None = None
) -> list[MessageEntity]:
    """Create Telegram custom-emoji entities for mapped emoji anywhere in a text reply."""
    emoji_map = _emoji_id_map() if emoji_map is None else emoji_map
    variants = set()
    for emoji in emoji_map:
        variants.add(emoji)
        variants.add(emoji.replace(chr(0xFE0F), "").replace(chr(0xFE0E), ""))
        variants.add(emoji + chr(0xFE0F))
        variants.add(emoji + chr(0xFE0E))
    pattern = re.compile("|".join(re.escape(item) for item in sorted(variants, key=len, reverse=True))) if variants else re.compile(r"(?!)")
    entities = []
    for match in pattern.finditer(text or ""):
        emoji_id = _custom_emoji_id(match.group(), emoji_map=emoji_map)
        if not emoji_id:
            continue
        prefix = (text or "")[:match.start()]
        value = match.group()
        entities.append(MessageEntity(
            type="custom_emoji",
            offset=len(prefix.encode("utf-16-le")) // 2,
            length=len(value.encode("utf-16-le")) // 2,
            custom_emoji_id=emoji_id,
        ))
    return entities


async def _send_items(message: Message, items, placeholder: Message | None = None) -> None:
    await _load_reaction_packs(message.bot)
    first = True
    for item in items:
        if item.kind == "text" and item.value.strip():
            raw_text = str(item.value)[:4000]
            if not raw_text.strip():
                continue
            raw_text = _polish_alexa_reply(raw_text)
            clean_text, emoji_entities = _prepare_chat_text_emojis(
                raw_text, user_text=message.text or message.caption or ""
            )
            try:
                if first and placeholder is not None:
                    await placeholder.edit_text(
                        clean_text, entities=emoji_entities or None
                    )
                elif first:
                    # Anchor Alexa's first visible answer to the exact user message.
                    await message.reply(clean_text, entities=emoji_entities or None)
                else:
                    await message.bot.send_message(
                        message.chat.id,
                        clean_text,
                        entities=emoji_entities or None,
                        reply_parameters=ReplyParameters(message_id=message.message_id),
                    )
            except BadRequest:
                logger.warning("Custom emoji entity rejected by Telegram", exc_info=True)
                # A stale custom-emoji ID must not prevent delivery of clean text.
                if first and placeholder is not None:
                    await placeholder.edit_text(clean_text, entities=None)
                elif first:
                    await message.reply(clean_text, entities=None)
                else:
                    await message.bot.send_message(
                        message.chat.id,
                        clean_text,
                        entities=None,
                        reply_parameters=ReplyParameters(message_id=message.message_id),
                    )
            first = False
        elif item.kind == "emoji" and item.value:
            if first and placeholder is not None:
                try:
                    await placeholder.delete()
                except Exception:
                    logger.debug("Could not remove temporary chat placeholder", exc_info=True)
            emoji_text, emoji_entities = _prepare_chat_text_emojis(
                str(item.value), user_text=message.text or message.caption or ""
            )
            try:
                await message.bot.send_message(
                    message.chat.id,
                    emoji_text,
                    entities=emoji_entities or None,
                    reply_parameters=ReplyParameters(message_id=message.message_id),
                )
            except BadRequest:
                logger.warning("Custom emoji entity rejected by Telegram", exc_info=True)
                await message.bot.send_message(
                    message.chat.id,
                    emoji_text,
                    entities=None,
                    reply_parameters=ReplyParameters(message_id=message.message_id),
                )
            first = False
        elif item.kind == "sticker" and item.value:
            if first and placeholder is not None:
                try:
                    await placeholder.delete()
                except Exception:
                    logger.debug("Could not remove temporary chat placeholder", exc_info=True)
            await message.bot.send_sticker(
                message.chat.id, item.value,
                reply_parameters=ReplyParameters(message_id=message.message_id),
            )
            first = False
    if first and placeholder is not None:
        try:
            await placeholder.delete()
        except Exception:
            logger.debug("Could not remove empty chat placeholder", exc_info=True)


@router.message(Command("companion"))
async def companion_command(message: Message, db_user: User = None) -> None:
    if message.chat.type != ChatType.PRIVATE:
        return
    if _is_active_vip(db_user):
        await message.answer("💎 VIP Companion active hai. Baat shuru karo.")
        return
    await message.answer(
        "✨ You have 10 free private chat messages every 24 hours. Send a message to begin."
    )


@router.message(
    StateFilter(None),
    F.chat.type.in_({ChatType.PRIVATE, ChatType.GROUP, ChatType.SUPERGROUP}),
    F.text | F.caption,
)
async def alexa_ai_chat(
    message: Message,
    db_session: AsyncSession = None,
    db_user: User = None,
) -> None:
    user = message.from_user
    if not user or user.is_bot:
        return
    text = (message.text or message.caption or "").strip()
    if not text or text.startswith("/"):
        return

    is_group = message.chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}
    is_group_admin = True
    if is_group:
        is_group_admin = await _is_bot_group_admin(message)
        # Non-admin groups get only short, deterministic greeting replies.
        # Provider-backed AI and all other group participation stay disabled.
        if not is_group_admin and not _is_group_greeting(text):
            return
    # Resolve privileged access before any free-message accounting/paywall check.
    # The owner bypass must work even if their DB row has no VIP flag or is stale.
    vip_mode = (not is_group) and _has_private_chat_access(user.id, db_user)
    chat_enabled = await _owner_chat_enabled(db_session)
    if not _should_process_chat_message(text, chat_enabled):
        return

    if not is_group and not vip_mode:
        free_used = await _consume_free_companion_message(db_session, db_user)
        if free_used is None:
            await message.answer(_PRIVATE_COMPANION_GATE, reply_markup=vip_plans_keyboard())
            return

    # Explicit Alexa calls always get a reply. For other group messages, avoid
    # interrupting a conversation clearly addressed to another member, then let
    # greetings through every time and occasionally join ordinary group chat.
    direct = await _is_direct_call(message, text) if is_group else False
    random_group_reply = False
    if is_group and not direct:
        if _message_is_addressed_to_another_member(message, text):
            return
        # Greetings remain responsive. The cooldown only limits occasional,
        # non-directed participation in ordinary group conversation.
        if not _should_reply_to_group_message(message.chat.id, user.id, text):
            return
        random_group_reply = not _is_group_greeting(text)
    if is_group and _is_flirty_message(text):
        await message.reply(
            "Yahan sab ke samne nahi 😄 private baatein karni hain to mere DM mein aao.",
        )
        if random_group_reply:
            _record_group_random_reply(message.chat.id)
        return

    placeholder = None
    typing_task = None
    try:
        # Group messages reaching here were either addressed to Alexa or selected
        # by the occasional group-participation rule. VIP private messages always
        # use the VIP Groq/Cloudflare route, including greetings.
        local_greeting = (
            _local_greeting_reply(text)
            if not vip_mode and (not is_group or not is_group_admin)
            else None
        )
        if local_greeting:
            items = [type("ChatItem", (), {"kind": "text", "value": local_greeting})()]
        else:
            if is_group:
                typing_task = asyncio.create_task(_keep_typing(message.bot, message.chat.id))
                brain = get_brain()
                items = await _reply_with_provider_profile(
                    brain, message.chat.id, user.id,
                    user.full_name or user.username or "Member", text,
                    is_group=True, vip_mode=False,
                )
            else:
                clean = _clean_direct_text(text, _bot_username or "")
                if message.reply_to_message and not clean and message.reply_to_message.text:
                    clean = message.reply_to_message.text
                typing_task = asyncio.create_task(_keep_typing(message.bot, message.chat.id))
                brain = get_brain()
                items = await _reply_with_provider_profile(
                    brain, message.chat.id, user.id,
                    user.full_name or user.username or "Member", clean,
                    is_group=is_group, vip_mode=vip_mode,
                )
        if items:
            await _send_items(message, items, placeholder=placeholder)
            if random_group_reply:
                _record_group_random_reply(message.chat.id)
            # Keep non-admin fallback strictly to one greeting text reply.
            if not is_group or is_group_admin:
                await _maybe_send_pack_sticker(message, items)
                await _maybe_send_pack_emoji(message, items)
        elif placeholder is not None:
            await placeholder.delete()
    except Exception:
        if placeholder is not None:
            try:
                await placeholder.delete()
            except Exception:
                logger.debug("Could not remove failed chat placeholder", exc_info=True)
        logger.exception("Alexa AI package failed for chat_id=%s; staying silent", message.chat.id)
    finally:
        if typing_task is not None:
            typing_task.cancel()
            try:
                await typing_task
            except asyncio.CancelledError:
                pass