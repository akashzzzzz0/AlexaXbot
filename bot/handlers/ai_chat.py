"""Telegram integration for the supplied Alexa AI chat package.

All conversation generation, persona, memory, emotion and provider fallback live
inside the supplied alexa_ai package. This module only adapts Telegram updates.
"""
import asyncio
import logging
import re

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import GlobalSetting
from bot.services.alexa_chat_switch import is_chat_enabled
from bot.services.alexa_ai_runtime import get_brain

router = Router(name="alexa_ai_chat")
logger = logging.getLogger(__name__)
_bot_username = None
_bot_id = None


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
    entities = message.entities or message.caption_entities or []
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


async def _send_items(message: Message, items, placeholder: Message | None = None) -> None:
    first = True
    for item in items:
        if item.kind == "text" and item.value.strip():
            if first and placeholder is not None:
                await placeholder.edit_text(item.value[:4000])
            elif first:
                await message.answer(item.value[:4000])
            else:
                await message.bot.send_message(message.chat.id, item.value[:4000])
            first = False
        elif item.kind == "emoji" and item.value:
            if first and placeholder is not None:
                try:
                    await placeholder.delete()
                except Exception:
                    logger.debug("Could not remove temporary chat placeholder", exc_info=True)
            await message.bot.send_message(message.chat.id, item.value)
            first = False
        elif item.kind == "sticker" and item.value:
            if first and placeholder is not None:
                try:
                    await placeholder.delete()
                except Exception:
                    logger.debug("Could not remove temporary chat placeholder", exc_info=True)
            await message.bot.send_sticker(message.chat.id, item.value)
            first = False
    if first and placeholder is not None:
        try:
            await placeholder.delete()
        except Exception:
            logger.debug("Could not remove empty chat placeholder", exc_info=True)


@router.message(
    F.chat.type.in_({ChatType.PRIVATE, ChatType.GROUP, ChatType.SUPERGROUP}),
    F.text | F.caption,
)
async def alexa_ai_chat(message: Message, db_session: AsyncSession = None) -> None:
    user = message.from_user
    if not user or user.is_bot:
        return
    text = (message.text or message.caption or "").strip()
    if not text or text.startswith("/") or not await _owner_chat_enabled(db_session):
        return

    is_group = message.chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}
    placeholder = None
    typing_task = None
    try:
        direct = await _is_direct_call(message, text)
        brain = get_brain()
        # Telegram typing status expires quickly; refresh it until generation ends.
        typing_task = asyncio.create_task(_keep_typing(message.bot, message.chat.id))
        # Keep Telegram's typing indicator while providers generate. Do not
        # send an ellipsis placeholder: slow/empty provider responses must not
        # look like Alexa is replying with "…" to every message.
        if is_group and not direct:
            # The supplied package observes group conversation and speaks only
            # when its own chime rules decide a natural contribution is useful.
            items = await brain.maybe_chime(
                message.chat.id, user.id, user.full_name or user.username or "Member", text
            )
        else:
            clean = _clean_direct_text(text, _bot_username or "")
            if message.reply_to_message and not clean and message.reply_to_message.text:
                clean = message.reply_to_message.text
            items = await brain.reply_rich(
                message.chat.id,
                user.id,
                user.full_name or user.username or "Member",
                clean,
                is_group=is_group,
            )
        if items:
            await _send_items(message, items, placeholder=placeholder)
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
