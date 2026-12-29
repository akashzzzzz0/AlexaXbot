import asyncio
import gc
import re
import random
import string
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_, update
from sqlalchemy.exc import IntegrityError
from aiogram import Bot
from aiogram.types import Message, ChatPermissions
from bot.database.models import SecuritySettings, CaptchaChallenge, GroupMember, Group
import structlog

logger = structlog.get_logger()

SCAM_PATTERNS = [
    r"(?i)(free\s+crypto|claim\s+your\s+reward|airdrop|giveaway\s+crypto)",
    r"(?i)(investment\s+opportunity|guaranteed\s+profit|passive\s+income)",
    r"(?i)(click\s+here\s+to\s+win|you\s+have\s+been\s+selected)",
    r"(?i)(send\s+\d+\s+(?:btc|eth|usdt|sol))",
    r"(?i)(double\s+your\s+(?:bitcoin|crypto|money))",
]

INVITE_PATTERN = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/(?:joinchat/|\+)[a-zA-Z0-9_-]+")
LINK_PATTERN = re.compile(
    r"(?:https?://|www\.)[^\s]+|(?<![\w])(?:t\.me|telegram\.me)/[^\s]+|(?<![\w])@[A-Za-z0-9_]{1,32}\b|(?<![\w])[A-Za-z0-9_-]{5,}\.t\.me\b|(?<![@\w.-])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}(?::\d+)?(?:/[^\s]*)?",
    re.IGNORECASE,
)
PHONE_PATTERN = re.compile(r"(?:\+?\d[\d\s\-]{7,}\d)")
# Text/caption keyword screening. Keep word boundaries so ordinary words such as
# "classic" do not trigger on fragments like "ass".
NSFW_WORDS = {
    "nsfw", "porn", "porno", "xxx", "sex", "nude", "nudes", "naked",
    "hentai", "erotic", "onlyfans", "sexual content",
}
# Common English, Hindi, and Roman Urdu abuse terms. This is a practical
# moderation list, not an exhaustive dictionary; group admins can still use
# Telegram permissions and custom blocklists for local slang.
ABUSE_WORDS = {
    "fuck", "fucking", "fucked", "motherfucker", "mf", "shit", "bullshit",
    "bitch", "bastard", "asshole", " asshole", "dickhead", "dick", "piss off",
    "son of a bitch", "cunt", "slut", "whore", "idiot", "moron",
    "madarchod", "mc", "behenchod", "bc", "bhenchod", "bhosdike", "bhosdi",
    "chutiya", "chutiye", " chut", "gaand", "gandu", "lodu", "lund",
    "randi", "harami", "kamina", "kaminey", " kutte", "saala", "saali",
    "bsdk", "bkl", "mkc", "lawde", "lavde", "jhatu", "bakchod",
    "gadha", "ullu", "kam**na",
    "حرامی", "بکواس", "کمینہ", "کمینی", "بےوقوف", "چوتیا",
    "मादरचोद", "बहनचोद", "भोसड़ी", "चूतिया", "गांडू", "हरामी",
}
def _moderation_text(text: str) -> str:
    return re.sub(r"[^\w]+", " ", (text or "").casefold(), flags=re.UNICODE).strip()

def _contains_word_set(text: str, words: set[str]) -> bool:
    normalized = _moderation_text(text)
    if not normalized:
        return False
    padded = f" {normalized} "
    for word in words:
        candidate = _moderation_text(word)
        if candidate and f" {candidate} " in padded:
            return True
    return False
AD_WORDS = {"subscribe", "follow my channel", "join my channel", "promo", "promotion", "advertisement", "buy now", "limited offer", "dm me", "earn money fast"}
CRYPTO_WORDS = {"crypto", "bitcoin", "ethereum", "usdt", "airdrop", "wallet connect", "seed phrase", "private key"}
_recent_texts = defaultdict(deque)
_message_windows = defaultdict(deque)
_join_windows = defaultdict(deque)
_leave_windows = defaultdict(deque)

# Keep anti-spam/flood windows bounded per sender and periodically discard
# inactive sender keys. Flood settings allow windows up to 3600 seconds, so
# retain those timestamps for at least that long before pruning an idle key.
_TRACKING_SWEEP_INTERVAL = 60.0
_TRACKING_GC_INTERVAL = 300.0
_TRACKING_IDLE_TTL = 3605.0
_LAST_TRACKING_SWEEP = time.monotonic()
_LAST_TRACKING_GC = _LAST_TRACKING_SWEEP


def _bounded_tracking_queue(mapping, key, maxlen: int):
    """Get a bounded deque while retaining its newest existing observations."""
    queue = mapping.get(key)
    maxlen = max(1, int(maxlen))
    if queue is None:
        queue = deque(maxlen=maxlen)
        mapping[key] = queue
    elif queue.maxlen != maxlen:
        queue = deque(queue, maxlen=maxlen)
        mapping[key] = queue
    return queue


def _maybe_cleanup_tracking_state(now: float | None = None, *, force: bool = False) -> int:
    """Prune expired per-user/group tracking keys and periodically collect garbage."""
    global _LAST_TRACKING_SWEEP, _LAST_TRACKING_GC
    now = time.monotonic() if now is None else now
    if not force and now - _LAST_TRACKING_SWEEP < _TRACKING_SWEEP_INTERVAL:
        return 0
    _LAST_TRACKING_SWEEP = now

    removed = 0
    for mapping, idle_ttl, tuple_values in (
        (_recent_texts, 60.0, True),
        (_message_windows, _TRACKING_IDLE_TTL, False),
        (_join_windows, _TRACKING_IDLE_TTL, False),
        (_leave_windows, _TRACKING_IDLE_TTL, False),
    ):
        expired = []
        for key, queue in mapping.items():
            if not queue:
                expired.append(key)
                continue
            latest = queue[-1][0] if tuple_values else queue[-1]
            if now - latest > idle_ttl:
                expired.append(key)
        for key in expired:
            mapping.pop(key, None)
        removed += len(expired)

    if force or now - _LAST_TRACKING_GC >= _TRACKING_GC_INTERVAL:
        gc.collect()
        _LAST_TRACKING_GC = now
    return removed


# Cache completed sticker decisions so the same sticker is not sent to the
# moderation API repeatedly. The cache is process-local and bounded.
_sticker_moderation_cache: dict[str, bool] = {}


async def is_nsfw_sticker(bot: Bot, sticker) -> bool:
    """Use OpenAI image moderation to identify sexual content in Telegram stickers."""
    import base64
    import io
    import os

    from PIL import Image
    import httpx
    from bot.config import settings

    sticker_key = getattr(sticker, "file_unique_id", None)
    if sticker_key and sticker_key in _sticker_moderation_cache:
        return _sticker_moderation_cache[sticker_key]

    api_key = (settings.OPENAI_API_KEY or os.getenv("OPENAI_API_KEY", "")).strip()
    if not api_key:
        logger.warning("Automatic sticker moderation skipped: OPENAI_API_KEY is not configured")
        return False

    # Telegram animated/video stickers expose a static thumbnail. Static
    # stickers are downloaded directly. If no preview exists, fail open.
    source_file = sticker
    if getattr(sticker, "is_animated", False) or getattr(sticker, "is_video", False):
        source_file = getattr(sticker, "thumbnail", None) or getattr(sticker, "thumb", None)
        if source_file is None:
            logger.info("Sticker moderation skipped: animated sticker has no thumbnail")
            return False

    if (getattr(source_file, "file_size", None) or 0) > 5 * 1024 * 1024:
        logger.info("Sticker moderation skipped: image exceeds 5 MB")
        return False

    last_error = None
    # Retry transient Telegram download/API/network failures once. Cache only
    # completed moderation decisions, never temporary failures.
    for attempt in range(2):
        raw = image = encoded = image_data = None
        try:
            telegram_file = await bot.get_file(source_file.file_id)
            raw = io.BytesIO()
            await bot.download_file(telegram_file.file_path, destination=raw)
            raw.seek(0)

            # Normalize Telegram WEBP/thumbnail data into a compact JPEG data URL.
            with Image.open(raw) as opened:
                image = opened.convert("RGB")
                image.thumbnail((768, 768))
                encoded = io.BytesIO()
                image.save(encoded, format="JPEG", quality=85, optimize=True)
            image_data = base64.b64encode(encoded.getvalue()).decode("ascii")

            async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
                response = await client.post(
                    "https://api.openai.com/v1/moderations",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={
                        "model": "omni-moderation-latest",
                        "input": [{
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{image_data}"},
                        }],
                    },
                )
                response.raise_for_status()
                result = response.json()["results"][0]
                categories = result.get("categories", {})
                detected = bool(
                    categories.get("sexual", False)
                    or categories.get("sexual/minors", False)
                )

            if sticker_key:
                if len(_sticker_moderation_cache) >= 2000:
                    _sticker_moderation_cache.pop(next(iter(_sticker_moderation_cache)))
                _sticker_moderation_cache[sticker_key] = detected
            return detected
        except Exception as exc:
            last_error = exc
        finally:
            # Drop image buffers before retrying or returning; no moderation
            # decision or Telegram feature depends on these temporary objects.
            if image is not None:
                image.close()
            if raw is not None:
                raw.close()
            if encoded is not None:
                encoded.close()
            del raw, image, encoded, image_data

        if last_error is not None and attempt == 0:
            await asyncio.sleep(0.5)

    # Fail open rather than deleting every sticker during an upstream outage;
    # the failure is visible in logs and the next message can retry the scan.
    logger.warning(
        "Automatic sticker moderation failed after retry; sticker left untouched",
        sticker_id=sticker_key,
        error=str(last_error),
    )
    return False


def contains_invite_link(text: str) -> bool:
    return bool(INVITE_PATTERN.search(text))


def contains_link(text: str) -> bool:
    return bool(LINK_PATTERN.search(text))


def contains_non_alexa_link(text: str) -> bool:
    """Bio-link protection ignores ALEXA's official bot link, but still catches any other link."""
    # Remove the official bot username/link, including referral query parameters,
    # before checking the remaining bio content for links.
    alexa_link_pattern = re.compile(
        r"(?i)(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/?AlexaSuper_Bot(?:\?[^\s]*)?|@AlexaSuper_Bot\b"
    )
    remaining = alexa_link_pattern.sub("", text)
    return contains_link(remaining)


def contains_non_invite_link(text: str) -> bool:
    """Detect ordinary links without making the Anti-Link switch duplicate Anti-Invite."""
    without_invites = INVITE_PATTERN.sub("", text)
    return contains_link(without_invites)


def contains_phone_number(text: str) -> bool:
    return bool(PHONE_PATTERN.search(text))


def contains_scam(text: str) -> bool:
    return any(re.search(p, text) for p in SCAM_PATTERNS)


def contains_nsfw(text: str) -> bool:
    return _contains_word_set(text, NSFW_WORDS)


def contains_abuse(text: str) -> bool:
    return _contains_word_set(text, ABUSE_WORDS)


def count_emojis(text: str) -> int:
    import unicodedata
    return sum(1 for c in text if unicodedata.category(c) in ("So", "Sm") or ord(c) > 0x1F300)


def count_mentions(text: str) -> int:
    return text.count("@")


def count_hashtags(text: str) -> int:
    return len(re.findall(r"#\w+", text))


def check_content_lock_violations(
    message: Message,
    security: SecuritySettings,
    approved_sticker_user: bool = False,
) -> list[str]:
    """Return only content-lock violations; do not mutate anti-spam/flood state."""
    violations = []
    text = message.text or message.caption or ""

    entities = list(getattr(message, "entities", None) or []) + list(getattr(message, "caption_entities", None) or [])
    entity_links = []
    has_hidden_mention = False
    for entity in entities:
        raw_type = getattr(entity, "type", None)
        entity_type = getattr(raw_type, "value", raw_type)
        if entity_type == "url":
            entity_links.append("url_entity")
        elif entity_type == "text_link" and getattr(entity, "url", None):
            entity_links.append(entity.url)
        elif entity_type == "text_mention":
            has_hidden_mention = True

    button_links = []
    reply_markup = getattr(message, "reply_markup", None)
    for row in (getattr(reply_markup, "inline_keyboard", None) or []):
        for button in row:
            button_url = getattr(button, "url", None)
            if button_url:
                button_links.append(button_url)
            login_url = getattr(button, "login_url", None)
            login_destination = getattr(login_url, "url", None)
            if login_destination:
                button_links.append(login_destination)
    link_scan_text = " ".join([text, *entity_links, *button_links])

    is_forwarded = any((
        getattr(message, "forward_origin", None),
        getattr(message, "forward_from", None),
        getattr(message, "forward_from_chat", None),
        getattr(message, "forward_sender_name", None),
        getattr(message, "is_automatic_forward", False),
    ))
    sender = getattr(message, "from_user", None)
    via_bot = getattr(message, "via_bot", None)

    if security.lock_text and message.text and not message.caption:
        violations.append("locked_text")
    if security.lock_links and (
        contains_link(link_scan_text) or "url_entity" in entity_links or bool(button_links)
    ):
        violations.append("locked_link")
    if security.lock_bots and ((sender is not None and getattr(sender, "is_bot", False)) or via_bot):
        violations.append("locked_bot")
    if security.lock_inline and (
        getattr(reply_markup, "inline_keyboard", None) or via_bot
    ):
        violations.append("locked_inline")
    if security.lock_mentions and (count_mentions(text) > 0 or has_hidden_mention):
        violations.append("locked_mention")
    if security.lock_hashtags and count_hashtags(text) > 0:
        violations.append("locked_hashtag")
    if security.lock_photos and getattr(message, "photo", None):
        violations.append("locked_photo")
    if security.lock_videos and (
        getattr(message, "video", None) or getattr(message, "video_note", None)
    ):
        violations.append("locked_video")
    if security.lock_gifs and getattr(message, "animation", None):
        violations.append("locked_gif")
    if security.lock_games and (
        getattr(message, "dice", None) or getattr(message, "game", None)
    ):
        violations.append("locked_game")
    if security.lock_voice and getattr(message, "voice", None):
        violations.append("locked_voice")
    if security.lock_audio and getattr(message, "audio", None):
        violations.append("locked_audio")
    if security.lock_documents and getattr(message, "document", None):
        violations.append("locked_document")
    if security.lock_stickers and getattr(message, "sticker", None) and not approved_sticker_user:
        violations.append("locked_sticker")
    if security.lock_polls and getattr(message, "poll", None):
        violations.append("locked_poll")
    if security.lock_forwards and is_forwarded:
        violations.append("locked_forward")
    if security.lock_locations and getattr(message, "location", None):
        violations.append("locked_location")
    if security.lock_contacts and getattr(message, "contact", None):
        violations.append("locked_contact")

    return list(dict.fromkeys(violations))


async def check_message_violations(
    message: Message,
    security: SecuritySettings,
    approved_sticker_user: bool = False,
) -> list[str]:
    violations = []
    text = message.text or message.caption or ""

    # Telegram can hide a destination behind clickable text (text_link).
    # Include hidden destinations and URL entities in link detection.
    entities = list(getattr(message, "entities", None) or []) + list(getattr(message, "caption_entities", None) or [])
    entity_links = []
    for entity in entities:
        raw_type = getattr(entity, "type", None)
        entity_type = getattr(raw_type, "value", raw_type)
        if entity_type == "url":
            entity_links.append("url_entity")
        elif entity_type == "text_link" and getattr(entity, "url", None):
            entity_links.append(entity.url)
    # Inline keyboard URL buttons are separate from message text/entities.
    # Include their destinations so Anti-Link also catches button-only promotions.
    button_links = []
    reply_markup = getattr(message, "reply_markup", None)
    for row in (getattr(reply_markup, "inline_keyboard", None) or []):
        for button in row:
            button_url = getattr(button, "url", None)
            if button_url:
                button_links.append(button_url)
            login_url = getattr(button, "login_url", None)
            login_destination = getattr(login_url, "url", None)
            if login_destination:
                button_links.append(login_destination)
    link_scan_text = " ".join([text, *entity_links, *button_links])

    # ALEXA must not moderate its own outbound messages (for example, its
    # official referral/promotion links). Other bots remain subject to the
    # configured group bot/content locks.
    sender = getattr(message, "from_user", None)
    bot = getattr(message, "bot", None)
    if sender is not None and bot is not None and sender.id == getattr(bot, "id", None):
        return []

    now = time.monotonic()
    _maybe_cleanup_tracking_state(now)
    # Forwarded channel posts and anonymous senders may not have from_user.
    # Use a stable per-chat fallback so optional spam checks cannot crash the
    # whole security pipeline before link/forward/NSFW rules are evaluated.
    sender_id = getattr(getattr(message, "from_user", None), "id", None) or 0
    key = (message.chat.id, sender_id)
    if security.anti_spam and text.strip():
        q = _bounded_tracking_queue(_recent_texts, key, 100)
        normalized = " ".join(text.lower().split())
        while q and now - q[0][0] > 30:
            q.popleft()
        if (len(normalized) >= 8 or contains_link(normalized)) and any(old_text == normalized for _, old_text in q):
            violations.append("duplicate_spam")
        q.append((now, normalized))
    if security.anti_flood:
        window = max(1, security.flood_window or 10)
        flood_limit = max(1, security.flood_limit or 5)
        q = _bounded_tracking_queue(_message_windows, key, flood_limit + 1)
        while q and now - q[0] > window:
            q.popleft()
        q.append(now)
        if len(q) > flood_limit:
            violations.append("flood")
    # Keep these controls independent: Anti-Invite handles Telegram group invite
    # links, while Anti-Link handles other URLs/user links. A message containing
    # both kinds is still caught by both relevant controls.
    if security.anti_invite and contains_invite_link(text):
        violations.append("invite_link")
    # Any URL-bearing inline button is a link, even when its scheme or
    # destination is not recognized by LINK_PATTERN (for example tg:// URLs).
    if security.anti_link and (
        contains_link(link_scan_text)
        or "url_entity" in entity_links
        or bool(button_links)
    ):
        violations.append("link")
    if security.anti_phone and contains_phone_number(text):
        violations.append("phone_number")
    if security.anti_scam and contains_scam(text):
        violations.append("scam")
    if security.anti_crypto_scam and any(word in text.lower() for word in CRYPTO_WORDS) and contains_scam(text):
        violations.append("crypto_scam")
    if security.anti_advertisement and any(word in text.lower() for word in AD_WORDS):
        violations.append("advertisement")
    # Invite links belong to Anti-Invite; this switch targets promotional
    # channel mentions/text and must not duplicate Anti-Invite's responsibility.
    if security.anti_channel_promo and ("@" in text and any(word in text.lower() for word in ("subscribe", "join channel", "follow channel"))):
        violations.append("channel_promotion")
    # Telegram's current Bot API uses forward_origin. Keep the legacy
    # fields as defensive fallbacks for older update payloads and test doubles.
    is_forwarded = any((
        getattr(message, "forward_origin", None),
        getattr(message, "forward_from", None),
        getattr(message, "forward_from_chat", None),
        getattr(message, "forward_sender_name", None),
        getattr(message, "is_automatic_forward", False),
    ))
    if security.anti_forward_spam and is_forwarded:
        violations.append("forward_spam")
    sender_username = getattr(getattr(message, "from_user", None), "username", None)
    if security.anti_username_spam and sender_username and re.search(r"(.)\1{5,}", sender_username.lower()):
        violations.append("suspicious_username")
    if security.anti_fake and not sender_username and re.search(r"https?://|t\.me/|\+\d{7,}", text.lower()):
        violations.append("suspicious_account")
    if security.anti_nsfw:
        if contains_nsfw(text):
            violations.append("nsfw")
        elif contains_abuse(text):
            violations.append("abuse")
    if security.anti_emoji_spam and count_emojis(text) > (security.anti_emoji_limit or 10):
        violations.append("emoji_spam")
    if security.anti_mention_spam and count_mentions(text) > (security.anti_mention_limit or 5):
        violations.append("mention_spam")
    if security.anti_hashtag_spam and count_hashtags(text) > 5:
        violations.append("hashtag_spam")
    violations.extend(check_content_lock_violations(message, security, approved_sticker_user))
    return list(dict.fromkeys(violations))


def generate_math_question() -> Tuple[str, str]:
    op = random.choice(["+", "-", "*"])
    if op == "*":
        a = random.randint(1, 10)
        b = random.randint(1, 10)
    else:
        a = random.randint(1, 20)
        b = random.randint(1, 20)
    if op == "+":
        answer = a + b
    elif op == "-":
        answer = abs(a - b)
        if a < b:
            a, b = b, a
    else:
        answer = a * b
    return f"{a} {op} {b}", str(answer)


async def create_captcha_challenge(
    session: AsyncSession,
    group_id: int,
    user_id: int,
    captcha_type: str,
    timeout: int = 60,
) -> Tuple[CaptchaChallenge, bool]:
    # Serialize challenge creation within a group. The group row already exists
    # before welcome handlers run, and PostgreSQL honors this row lock.
    await session.scalar(
        select(Group.id).where(Group.id == group_id).with_for_update()
    )
    # Invalidate any previous challenge before creating a fresh one.
    await session.execute(
        update(CaptchaChallenge)
        .where(
            CaptchaChallenge.group_id == group_id,
            CaptchaChallenge.user_id == user_id,
            CaptchaChallenge.is_solved.is_(False),
        )
        .values(is_solved=True)
    )

    answer = None
    if captcha_type == "math":
        _, answer = generate_math_question()

    expires_at = datetime.now(timezone.utc) + timedelta(seconds=max(1, timeout))
    challenge = CaptchaChallenge(
        group_id=group_id,
        user_id=user_id,
        challenge_type=captcha_type,
        answer=answer,
        expires_at=expires_at,
    )
    try:
        async with session.begin_nested():
            session.add(challenge)
            await session.flush()
        return challenge, True
    except IntegrityError:
        # A concurrent join already created the one active challenge.
        existing = await session.scalar(
            select(CaptchaChallenge).where(
                CaptchaChallenge.group_id == group_id,
                CaptchaChallenge.user_id == user_id,
                CaptchaChallenge.is_solved.is_(False),
            ).order_by(CaptchaChallenge.id.desc()).limit(1)
        )
        if existing is None:
            raise
        return existing, False


async def verify_captcha(
    session: AsyncSession,
    group_id: int,
    user_id: int,
    challenge_id: int,
    answer: Optional[str] = None,
) -> Optional[bool]:
    challenge = await session.scalar(
        select(CaptchaChallenge).where(
            CaptchaChallenge.id == challenge_id,
            CaptchaChallenge.group_id == group_id,
            CaptchaChallenge.user_id == user_id,
            CaptchaChallenge.is_solved.is_(False),
        )
    )
    if challenge is None:
        return None

    now = datetime.now(timezone.utc)
    expires_at = challenge.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if now >= expires_at:
        # Expire it atomically; a stale/expired button must not count as a wrong answer.
        await session.execute(
            update(CaptchaChallenge)
            .where(
                CaptchaChallenge.id == challenge_id,
                CaptchaChallenge.is_solved.is_(False),
            )
            .values(is_solved=True)
        )
        return None

    if challenge.challenge_type == "button":
        correct = answer == "button"
    else:
        correct = bool(answer and challenge.answer and answer.strip() == challenge.answer.strip())

    if not correct:
        return False

    # Compare-and-set: only one concurrent callback can consume this challenge.
    claimed = await session.execute(
        update(CaptchaChallenge)
        .where(
            CaptchaChallenge.id == challenge_id,
            CaptchaChallenge.group_id == group_id,
            CaptchaChallenge.user_id == user_id,
            CaptchaChallenge.is_solved.is_(False),
            CaptchaChallenge.expires_at > now,
        )
        .values(is_solved=True)
        .execution_options(synchronize_session=False)
    )
    return True if claimed.rowcount == 1 else None


async def is_raid_detected(
    redis_client,
    group_id: int,
    threshold: int = 10,
    window: int = 60,
) -> bool:
    if redis_client is not None:
        try:
            key = f"raid:{group_id}"
            count = await redis_client.incr(key)
            if count == 1:
                await redis_client.expire(key, window)
            return count >= threshold
        except Exception as exc:
            logger.warning("Redis raid counter failed; using local counter", error=str(exc))
    now = time.monotonic()
    _maybe_cleanup_tracking_state(now)
    q = _bounded_tracking_queue(_join_windows, group_id, max(1, threshold))
    while q and now - q[0] > max(1, window):
        q.popleft()
    q.append(now)
    return len(q) >= max(1, threshold)


def record_member_leave(group_id: int, threshold: int = 10, window: int = 60) -> bool:
    now = time.monotonic()
    _maybe_cleanup_tracking_state(now)
    q = _bounded_tracking_queue(_leave_windows, group_id, max(1, threshold))
    while q and now - q[0] > max(1, window):
        q.popleft()
    q.append(now)
    return len(q) >= max(1, threshold)


def clear_flood_state(group_id: int) -> int:
    """Clear in-memory flood counters for a group; return number of counters cleared."""
    keys = [key for key in _message_windows if key[0] == group_id]
    for key in keys:
        _message_windows.pop(key, None)
    return len(keys)
