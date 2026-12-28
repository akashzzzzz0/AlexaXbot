"""Owner controls for the one welcome template and optional URL button shared by all groups."""
from urllib.parse import urlparse
from html import escape

from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, MessageEntity
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import select

from bot.config import settings
from bot.database.models import GlobalWelcomeConfig

router = Router()


class GlobalWelcomeStates(StatesGroup):
    waiting_message = State()
    waiting_button = State()


def _is_owner(user_id: int) -> bool:
    return bool(settings.effective_owner_id) and user_id == settings.effective_owner_id


def _menu_markup():
    builder = InlineKeyboardBuilder()
    builder.button(text="✉️ Set Welcome Message", callback_data="owner:global_welcome:set_message")
    builder.button(text="🔗 Set Custom Button", callback_data="owner:global_welcome:set_button")
    builder.button(text="🗑️ Remove Custom Button", callback_data="owner:global_welcome:remove_button")
    builder.button(text="◀️ Owner Panel", callback_data="owner:menu")
    builder.adjust(1)
    return builder.as_markup()


async def _get_config(session):
    config = await session.get(GlobalWelcomeConfig, 1)
    if config is None:
        config = GlobalWelcomeConfig(id=1)
        session.add(config)
        await session.flush()
    return config


@router.callback_query(F.data == "owner:global_welcome")
async def global_welcome_menu(callback: CallbackQuery, db_session):
    if not _is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    config = await db_session.get(GlobalWelcomeConfig, 1)
    message_status = "Set" if config and config.message_text else "Not set"
    button_status = (
        f"{escape(config.button_text)} → {escape(config.button_url)}"
        if config and config.button_text and config.button_url else "Not set"
    )
    await callback.message.edit_text(
        "🌍 <b>GLOBAL WELCOME MESSAGE</b>\n\n"
        f"Welcome template: <b>{message_status}</b>\n"
        f"Custom button: <b>{button_status}</b>\n\n"
        "The same saved message and button are used for new members in every group. "
        "Telegram formatting and premium custom emojis are preserved. "
        "Placeholders: {{group_name}}, {{group_id}}, {{name}}, {{first_name}}, {{last_name}}, "
        "{{username}}, {{id}}, {{user_id}}, {{mention}}.",
        parse_mode="HTML", reply_markup=_menu_markup(),
    )
    await callback.answer()


@router.callback_query(F.data == "owner:global_welcome:set_message")
async def global_welcome_set_message_start(callback: CallbackQuery, state: FSMContext):
    if not _is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    await state.set_state(GlobalWelcomeStates.waiting_message)
    await callback.message.answer(
        "Send the exact welcome text you want used in every group. "
        "Telegram formatting and premium custom emojis will be saved as sent.\n"
        "Placeholders: {{group_name}}, {{group_id}}, {{name}}, {{first_name}}, {{last_name}}, "
        "{{username}}, {{id}}, {{user_id}}, {{mention}}.\n"
        "Send /cancel to stop."
    )
    await callback.answer()


@router.message(GlobalWelcomeStates.waiting_message)
async def global_welcome_save_message(message: Message, state: FSMContext, db_session):
    if not message.from_user or not _is_owner(message.from_user.id) or message.chat.type != "private":
        await state.clear()
        return
    if (message.text or "").strip().lower() == "/cancel":
        await state.clear()
        await message.answer("Global welcome setup cancelled.")
        return
    if not message.text:
        await message.answer("Please send a text message. Custom emoji and text formatting are supported. Send /cancel to stop.")
        return
    config = await _get_config(db_session)
    config.message_text = message.text
    config.message_entities = [
        entity.model_dump(mode="json", exclude_none=True)
        for entity in (message.entities or [])
    ]
    await db_session.commit()
    await state.clear()
    await message.answer("✅ Global welcome message saved. It will be used for new members in every group.", reply_markup=_menu_markup())


@router.callback_query(F.data == "owner:global_welcome:set_button")
async def global_welcome_set_button_start(callback: CallbackQuery, state: FSMContext):
    if not _is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    await state.set_state(GlobalWelcomeStates.waiting_button)
    await callback.message.answer(
        "Send the custom button in this format:\n<code>Button Title | https://example.com</code>\n"
        "The button will appear with the existing sponsor and Add Alexa buttons.\nSend /cancel to stop.",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(GlobalWelcomeStates.waiting_button)
async def global_welcome_save_button(message: Message, state: FSMContext, db_session):
    if not message.from_user or not _is_owner(message.from_user.id) or message.chat.type != "private":
        await state.clear()
        return
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        await message.answer("Custom welcome button setup cancelled.")
        return
    if "|" not in raw:
        await message.answer("Use: <code>Button Title | https://example.com</code>", parse_mode="HTML")
        return
    title, url = (part.strip() for part in raw.split("|", 1))
    parsed = urlparse(url)
    if not title or len(title) > 64 or parsed.scheme != "https" or not parsed.netloc or len(url) > 512:
        await message.answer("Invalid button. Title must be 1–64 characters and URL must be a valid HTTPS link.")
        return
    config = await _get_config(db_session)
    config.button_text = title
    config.button_url = url
    await db_session.commit()
    await state.clear()
    await message.answer("✅ Custom welcome button saved. Existing sponsor and Add Alexa buttons remain unchanged.", reply_markup=_menu_markup())


@router.callback_query(F.data == "owner:global_welcome:remove_button")
async def global_welcome_remove_button(callback: CallbackQuery, db_session):
    if not _is_owner(callback.from_user.id) or not callback.message or callback.message.chat.type != "private":
        await callback.answer("Not available.", show_alert=True)
        return
    config = await db_session.get(GlobalWelcomeConfig, 1)
    if config:
        config.button_text = None
        config.button_url = None
        await db_session.commit()
    await callback.message.edit_text(
        "🗑️ Custom welcome button removed. The existing sponsor and Add Alexa buttons are unchanged.",
        reply_markup=_menu_markup(),
    )
    await callback.answer("Custom button removed.")
