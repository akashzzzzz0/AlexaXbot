from aiogram import Router, F
from html import escape
from html.parser import HTMLParser
from aiogram.types import CallbackQuery, Message
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from aiogram.utils.keyboard import InlineKeyboardBuilder
from bot.database.models import GroupSettings, WelcomeSettings, GoodbyeSettings
from bot.keyboards.main_menu import nav_kb, group_main_menu_kb
from bot.config import settings as app_settings
from bot.keyboards.settings import settings_menu_kb
def _status_icon(enabled: bool) -> str:
    return "🟢" if enabled else "🔴"

import structlog
from bot.middlewares.admin_actions import AdminActionMiddleware

logger = structlog.get_logger()
router = Router()


class _WelcomePreviewParser(HTMLParser):
    """Extract safe display text from stored Telegram HTML, including custom emoji fallbacks."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag.lower() in {"br", "p", "div"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag.lower() in {"p", "div"}:
            self.parts.append("\n")


def _welcome_message_preview(message: str, limit: int = 300) -> str:
    parser = _WelcomePreviewParser()
    parser.feed(message or "")
    parser.close()
    # Escape after parsing and truncating so a cut HTML/custom-emoji tag
    # can never become an unclosed Telegram entity in edit_text().
    return escape("".join(parser.parts).strip()[:limit])

async def _get_or_create_group_setting(session: AsyncSession, model, group_id: int, **defaults):
    """Race-safe get-or-create for one-per-group settings rows."""
    row = await session.scalar(select(model).where(model.group_id == group_id))
    if row is not None:
        return row
    candidate = model(group_id=group_id, **defaults)
    try:
        async with session.begin_nested():
            session.add(candidate)
            await session.flush()
        return candidate
    except IntegrityError:
        row = await session.scalar(select(model).where(model.group_id == group_id))
        if row is None:
            raise
        return row


router.callback_query.outer_middleware(AdminActionMiddleware(prefixes=("menu:settings", "settings:", "welcome:", "goodbye:", "logs:", "log:", "gs:", "slowmode:", "autodel:")))
router.message.outer_middleware(AdminActionMiddleware(commands={"setwelcome"}))


#  /settings 
@router.message(Command('settings'))
async def cmd_settings(message: Message, _: callable, **kwargs):
    if message.chat.type == 'private':
        await message.answer(_('error_admin_only'))
        return
    if not message.from_user or message.from_user.id != app_settings.effective_owner_id:
        try:
            member = await message.bot.get_chat_member(message.chat.id, message.from_user.id)
            if member.status not in ('administrator', 'creator'):
                await message.answer(_('error_admin_only'))
                return
        except Exception:
            return
    await message.answer(_('settings_menu_title'), reply_markup=settings_menu_kb(_), parse_mode='HTML')


@router.callback_query(F.data == "menu:settings")
async def settings_menu_cb(callback: CallbackQuery, _: callable, **kwargs):
    await callback.message.edit_text(_('settings_menu_title'), reply_markup=settings_menu_kb(_), parse_mode='HTML')
    await callback.answer()


@router.callback_query(F.data == "settings:home")
async def settings_panel_home(callback: CallbackQuery, **kwargs):
    await callback.message.edit_text("🛡️ <b>ALEXA Group Menu</b>\nChoose a section:", reply_markup=group_main_menu_kb(None), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "settings:menu")
async def settings_menu_back(callback: CallbackQuery, _: callable, **kwargs):
    await callback.message.edit_text(_('settings_menu_title'), reply_markup=settings_menu_kb(_), parse_mode='HTML')
    await callback.answer()


class WelcomeStates(StatesGroup):
    waiting_message = State()
    waiting_goodbye_message = State()
    waiting_log_channel = State()


def welcome_kb(_, enabled=True):
    builder = InlineKeyboardBuilder()
    icon = _status_icon(enabled)
    label = _("btn_enabled") if enabled else _("btn_disabled")
    builder.button(text=f"{icon} ◈ {label}", callback_data="welcome:toggle")
    builder.button(text=_("btn_welcome_set"),   callback_data="welcome:set")
    builder.button(text=_("btn_welcome_vars"), callback_data="welcome:vars")
    builder.button(text=_("btn_preview"),      callback_data="welcome:preview")
    builder.button(text=_("btn_back"),         callback_data="settings:menu")
    builder.button(text=_("btn_home"),         callback_data="settings:home")
    builder.adjust(1, 2, 1, 2)
    return builder.as_markup()


def general_settings_kb(_, gs):
    builder = InlineKeyboardBuilder()
    s = lambda v: _status_icon(v)
    builder.button(text=f"{s(gs.economy_enabled)} ◈ {_('btn_economy_toggle')}", callback_data="gs:eco")
    builder.button(text=f"{s(gs.games_enabled)} ◈ {_('btn_games_toggle')}",     callback_data="gs:games")
    builder.button(text=f"{s(gs.xp_enabled)} ◈ {_('btn_xp_toggle')}",           callback_data="gs:xp")
    builder.button(text=f"{s(gs.reputation_enabled)} ◈ {_('btn_rep_toggle')}",  callback_data="gs:rep")
    builder.button(text=f"{s(gs.silent_actions)} ◈ {_('btn_silent')}",           callback_data="gs:silent")
    builder.button(text="⚠️ ◈ " + _("btn_max_warns") + f" ({gs.max_warns})",             callback_data="gs:maxwarns")
    builder.button(text="🔨 ◈ " + _("btn_warn_action") + f" ({gs.warn_action})",         callback_data="gs:warnaction")
    builder.button(text=_("btn_back"),  callback_data="settings:menu")
    builder.button(text=_("btn_home"),  callback_data="settings:home")
    builder.adjust(2, 2, 1, 2, 2)
    return builder.as_markup()


def slowmode_kb(_):
    builder = InlineKeyboardBuilder()
    builder.button(text=_("btn_off"), callback_data="slowmode:0")
    for label, secs in [("10s", 10), ("30s", 30), ("1m", 60), ("5m", 300), ("15m", 900), ("1h", 3600)]:
        builder.button(text=f"⏱ ◈ {label}", callback_data=f"slowmode:{secs}")
    builder.button(text=_("btn_back"), callback_data="settings:menu")
    builder.button(text=_("btn_home"), callback_data="settings:home")
    builder.adjust(4, 3, 2)
    return builder.as_markup()


@router.callback_query(F.data == "settings:welcome")
async def welcome_menu(callback: CallbackQuery, _: callable, db_session: AsyncSession, db_group=None, **kwargs):
    if not db_group:
        await callback.answer(_("error_group_only"), show_alert=True)
        return
    ws = await db_session.scalar(select(WelcomeSettings).where(WelcomeSettings.group_id == db_group.id))
    is_enabled = bool(ws and ws.enabled)
    text = _("welcome_menu")
    if ws and ws.message:
        text += "\n\n" + _("current_message") + ":\n" + _welcome_message_preview(ws.message, 300)
    await callback.message.edit_text(text, reply_markup=welcome_kb(_, enabled=is_enabled), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "welcome:set")
async def set_welcome_start(callback: CallbackQuery, _: callable, state: FSMContext, **kwargs):
    await callback.message.answer(_("welcome_set_prompt"))
    await state.set_state(WelcomeStates.waiting_message)
    await callback.answer()


def _welcome_payload_from_message(source: Message):
    """Extract HTML text/caption and supported Telegram media from a message."""
    text = getattr(source, "html_caption", None) or getattr(source, "html_text", None)
    text = text or getattr(source, "caption", None) or getattr(source, "text", None) or ""
    media_type = None
    media_file_id = None
    if getattr(source, "photo", None):
        media_type = "photo"
        media_file_id = source.photo[-1].file_id
    elif getattr(source, "video", None):
        media_type = "video"
        media_file_id = source.video.file_id
    return text.strip(), media_type, media_file_id


def _store_welcome_payload(ws: WelcomeSettings, welcome_text: str, media_type=None, media_file_id=None):
    """Update only the welcome payload fields; retain unrelated group settings."""
    ws.message = welcome_text
    ws.media_type = media_type
    ws.media_file_id = media_file_id
    ws.enabled = True


@router.message(Command("setwelcome"))
async def set_welcome_command(message: Message, db_session: AsyncSession, db_group=None, state: FSMContext = None, **kwargs):
    if message.chat.type not in ("group", "supergroup") or not db_group:
        await message.reply("Use /setwelcome inside a group.")
        return

    # Reply mode: /setwelcome saves the replied-to text/photo/video post as-is.
    # Existing /setwelcome <text> and the FSM setup flow remain supported.
    target = message.reply_to_message
    if target is not None:
        welcome_text, media_type, media_file_id = _welcome_payload_from_message(target)
    else:
        raw = (message.text or "").split(None, 1)
        if len(raw) < 2 or not raw[1].strip():
            await message.reply("Reply to a welcome text, photo caption, or video caption with /setwelcome. You can also use /setwelcome <text>.")
            if state:
                await state.set_state(WelcomeStates.waiting_message)
            return
        raw_html = (message.html_text or message.text or "").split(None, 1)
        if len(raw_html) < 2 or not raw_html[1].strip():
            await message.reply("Send your welcome text in the next message. Premium custom emojis are supported there too.")
            if state:
                await state.set_state(WelcomeStates.waiting_message)
            return
        welcome_text, media_type, media_file_id = raw_html[1].strip(), None, None

    if not welcome_text:
        await message.reply("The replied message needs welcome text (or a caption for its photo/video).")
        return

    ws = await _get_or_create_group_setting(db_session, WelcomeSettings, db_group.id, enabled=True, message=welcome_text)
    _store_welcome_payload(ws, welcome_text, media_type, media_file_id)
    await db_session.flush()
    if state:
        await state.clear()
    media_note = " with its photo" if media_type == "photo" else " with its video" if media_type == "video" else ""
    await message.reply(f"✅ Custom welcome{media_note} saved and enabled. Placeholders: {{name}}, {{username}}, {{id}}, {{group}}.")


@router.message(WelcomeStates.waiting_message)
async def save_welcome_message(message: Message, _: callable, db_session: AsyncSession, db_group=None, state: FSMContext = None, **kwargs):
    if not db_group:
        if state:
            await state.clear()
        return
    # html_text serializes custom_emoji entities into Telegram-supported HTML,
    # allowing arbitrary Premium emojis to animate in the eventual welcome.
    welcome_content, media_type, media_file_id = _welcome_payload_from_message(message)
    if not welcome_content:
        await message.reply("Please send welcome text, or add a caption to the photo/video.")
        return
    ws = await _get_or_create_group_setting(db_session, WelcomeSettings, db_group.id, message=welcome_content)
    _store_welcome_payload(ws, welcome_content, media_type, media_file_id)
    await db_session.flush()
    await message.reply("✅ Custom welcome saved and enabled, including its attached media and Telegram Premium custom emojis.")
    if state:
        await state.clear()


@router.callback_query(F.data == "welcome:vars")
async def welcome_variables(callback: CallbackQuery, _: callable, **kwargs):
    await callback.answer(_("welcome_variables"), show_alert=True)


@router.callback_query(F.data == "welcome:preview")
async def welcome_preview(callback: CallbackQuery, _: callable, db_session: AsyncSession, db_group=None, **kwargs):
    if not db_group:
        await callback.answer(_("error_group_only"), show_alert=True)
        return
    ws = await db_session.scalar(select(WelcomeSettings).where(WelcomeSettings.group_id == db_group.id))
    if not ws or not ws.message:
        await callback.answer(_("no_welcome_set"), show_alert=True)
        return
    preview = ws.message.replace("{name}", callback.from_user.first_name or "User")
    preview = preview.replace("{group}", callback.message.chat.title or "Group")
    await callback.answer(preview[:200], show_alert=True)


@router.callback_query(F.data == "welcome:toggle")
async def toggle_welcome(callback: CallbackQuery, _: callable, db_session: AsyncSession, db_group=None, **kwargs):
    if not db_group:
        await callback.answer(_("error_group_only"), show_alert=True)
        return
    ws = await _get_or_create_group_setting(db_session, WelcomeSettings, db_group.id, enabled=True)
    ws.enabled = not ws.enabled
    await db_session.flush()
    status = _("btn_enabled") if ws.enabled else _("btn_disabled")
    await callback.answer(f"{_('btn_welcome')}: {status}")
    text = _("welcome_menu")
    if ws.message:
        text += "\n\n" + _("current_message") + ":\n" + ws.message[:300]
    await callback.message.edit_text(text, reply_markup=welcome_kb(_, enabled=ws.enabled), parse_mode="HTML")


@router.callback_query(F.data == "settings:goodbye")
async def goodbye_menu(callback: CallbackQuery, _: callable, db_session: AsyncSession, db_group=None, **kwargs):
    if not db_group:
        await callback.answer(_("error_group_only"), show_alert=True)
        return
    gs = await db_session.scalar(select(GoodbyeSettings).where(GoodbyeSettings.group_id == db_group.id))
    builder = InlineKeyboardBuilder()
    builder.button(text=("🟢 Enabled" if gs and gs.enabled else "🔴 Disabled"), callback_data="goodbye:toggle")
    builder.button(text="✏️ Set goodbye message", callback_data="goodbye:set")
    builder.button(text=_("btn_back"), callback_data="settings:menu")
    builder.button(text=_("btn_home"), callback_data="settings:home")
    builder.adjust(2, 2)
    text = "👋 <b>Goodbye Settings</b>\n\n"
    text += (gs.message[:500] if gs and gs.message else "No goodbye message set.")
    await callback.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "goodbye:set")
async def set_goodbye_start(callback: CallbackQuery, _: callable, state: FSMContext, **kwargs):
    await callback.message.answer("Send the goodbye text. Supported placeholders: {name}, {username}, {id}, {group}.")
    await state.set_state(WelcomeStates.waiting_goodbye_message)
    await state.update_data(message_mode="goodbye")
    await callback.answer()


@router.message(WelcomeStates.waiting_goodbye_message)
async def save_goodbye_message(message: Message, _: callable, db_session: AsyncSession, db_group=None, state: FSMContext = None, **kwargs):
    if not db_group:
        if state: await state.clear()
        return
    gs = await _get_or_create_group_setting(db_session, GoodbyeSettings, db_group.id, enabled=True, message=message.text or "")
    gs.message = message.text or ""
    await db_session.flush()
    await message.reply("✅ Goodbye message saved.")
    if state: await state.clear()


@router.callback_query(F.data == "goodbye:toggle")
async def goodbye_toggle(callback: CallbackQuery, _: callable, db_session: AsyncSession, db_group=None, **kwargs):
    if not db_group:
        await callback.answer(_("error_group_only"), show_alert=True)
        return
    gs = await _get_or_create_group_setting(db_session, GoodbyeSettings, db_group.id, enabled=True)
    gs.enabled = not gs.enabled
    await db_session.flush()
    await goodbye_menu(callback, _, db_session=db_session, db_group=db_group)


@router.callback_query(F.data == "settings:logs")
async def log_channel_menu(callback: CallbackQuery, _: callable, db_session: AsyncSession, db_group=None, **kwargs):
    if not db_group:
        await callback.answer(_("error_group_only"), show_alert=True)
        return
    gs = await db_session.scalar(select(GroupSettings).where(GroupSettings.group_id == db_group.id))
    log_id = gs.log_channel_id if gs else None
    status = str(log_id) if log_id else _("not_set")
    text = _("log_channel_menu").format(channel_id=status)
    builder = InlineKeyboardBuilder()
    builder.button(text=_("btn_set_log_channel"), callback_data="logs:set")
    if log_id:
        builder.button(text=_("btn_remove_log_channel"), callback_data="logs:remove")
    builder.button(text=_("btn_log_events_list"), callback_data="logs:events")
    builder.button(text=_("btn_back"),       callback_data="settings:menu")
    builder.button(text=_("btn_home"),       callback_data="settings:home")
    builder.adjust(2, 1, 2)
    await callback.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "logs:remove")
async def remove_log_channel(callback: CallbackQuery, _: callable, db_session: AsyncSession, db_group=None, **kwargs):
    if not db_group:
        await callback.answer(_("error_group_only"), show_alert=True)
        return
    gs = await db_session.scalar(select(GroupSettings).where(GroupSettings.group_id == db_group.id))
    if gs:
        gs.log_channel_id = None
    await callback.answer(_("log_channel_removed"))


@router.callback_query(F.data == "logs:set")
async def set_log_channel(callback: CallbackQuery, _: callable, state: FSMContext, **kwargs):
    await callback.message.answer("Send the log channel username (for example @mylogs) or numeric chat ID. The bot must be able to post there.")
    await state.set_state(WelcomeStates.waiting_log_channel)
    await callback.answer()


@router.message(WelcomeStates.waiting_log_channel)
async def save_log_channel(message: Message, _: callable, db_session: AsyncSession, db_group=None, state: FSMContext = None, **kwargs):
    if not db_group or message.chat.type not in ("group", "supergroup"):
        if state: await state.clear()
        await message.reply("Set the log channel from the group settings panel.")
        return
    try:
        raw = (message.text or "").strip()
        target = int(raw) if raw.lstrip("-").isdigit() else raw
        chat = await message.bot.get_chat(target)
        # Verify the bot can access the target before saving it.
        me = await message.bot.get_me()
        bot_member = await message.bot.get_chat_member(chat.id, me.id)
        if bot_member.status not in ("administrator", "creator"):
            raise PermissionError("Bot is not an administrator in the log channel")
    except Exception:
        await message.reply("Could not access that channel. Add ALEXA to it and send a valid @username or chat ID.")
        return
    gs = await _get_or_create_group_setting(db_session, GroupSettings, db_group.id)
    gs.log_channel_id = chat.id
    await db_session.flush()
    await message.reply(f"✅ Log channel saved: <code>{chat.id}</code>", parse_mode="HTML")
    if state: await state.clear()


@router.callback_query(F.data == "logs:events")
async def log_events_menu(callback: CallbackQuery, _: callable, db_session: AsyncSession, db_group=None, **kwargs):
    if not db_group:
        await callback.answer(_("error_group_only"), show_alert=True)
        return
    gs = await _get_or_create_group_setting(db_session, GroupSettings, db_group.id)
    s = lambda v: _status_icon(v)
    builder = InlineKeyboardBuilder()
    for txt, cb, field in [
        (f"{s(gs.log_join)} ◈ {_('log_join')}",     "log:join",   "log_join"),
        (f"{s(gs.log_leave)} ◈ {_('log_leave')}",   "log:leave",  "log_leave"),
        (f"{s(gs.log_delete)} ◈ {_('log_delete')}", "log:delete", "log_delete"),
        (f"{s(gs.log_edit)} ◈ {_('log_edit')}",     "log:edit",   "log_edit"),
        (f"{s(gs.log_ban)} ◈ {_('log_ban')}",       "log:ban",    "log_ban"),
        (f"{s(gs.log_mute)} ◈ {_('log_mute')}",     "log:mute",   "log_mute"),
        (f"{s(gs.log_warn)} ◈ {_('log_warn')}",     "log:warn",   "log_warn"),
    ]:
        builder.button(text=txt, callback_data=cb)
    builder.button(text=_("btn_back"), callback_data="settings:logs")
    builder.button(text=_("btn_home"), callback_data="settings:home")
    builder.adjust(2, 2, 2, 1, 2)
    await callback.message.edit_text(_("log_events_menu"), reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("log:"))
async def toggle_log_event(callback: CallbackQuery, _: callable, db_session: AsyncSession, db_group=None, **kwargs):
    if not db_group:
        await callback.answer(_("error_group_only"), show_alert=True)
        return
    event = callback.data.split("log:")[1]
    gs = await _get_or_create_group_setting(db_session, GroupSettings, db_group.id)
    field_map = {"join": "log_join", "leave": "log_leave", "delete": "log_delete",
                 "edit": "log_edit", "ban": "log_ban", "mute": "log_mute", "warn": "log_warn"}
    field = field_map.get(event)
    if field:
        setattr(gs, field, not getattr(gs, field))
        status = _("btn_enabled") if getattr(gs, field) else _("btn_disabled")
        await callback.answer(f"{event}: {status}")
        builder = InlineKeyboardBuilder()
        for txt, cb, attr in [
            (f"{_status_icon(gs.log_join)} ◈ {_('log_join')}", "log:join", "log_join"),
            (f"{_status_icon(gs.log_leave)} ◈ {_('log_leave')}", "log:leave", "log_leave"),
            (f"{_status_icon(gs.log_delete)} ◈ {_('log_delete')}", "log:delete", "log_delete"),
            (f"{_status_icon(gs.log_edit)} ◈ {_('log_edit')}", "log:edit", "log_edit"),
            (f"{_status_icon(gs.log_ban)} ◈ {_('log_ban')}", "log:ban", "log_ban"),
            (f"{_status_icon(gs.log_mute)} ◈ {_('log_mute')}", "log:mute", "log_mute"),
            (f"{_status_icon(gs.log_warn)} ◈ {_('log_warn')}", "log:warn", "log_warn"),
        ]:
            builder.button(text=txt, callback_data=cb)
        builder.button(text=_("btn_back"), callback_data="settings:logs")
        builder.button(text=_("btn_home"), callback_data="settings:home")
        builder.adjust(2, 2, 2, 1, 2)
        await callback.message.edit_reply_markup(reply_markup=builder.as_markup())


@router.callback_query(F.data == "settings:general")
async def general_settings(callback: CallbackQuery, _: callable, db_session: AsyncSession, db_group=None, **kwargs):
    if not db_group:
        await callback.answer(_("error_group_only"), show_alert=True)
        return
    gs = await _get_or_create_group_setting(db_session, GroupSettings, db_group.id)
    await callback.message.edit_text(_("general_settings_menu"), reply_markup=general_settings_kb(_, gs), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("gs:"))
async def toggle_general_setting(callback: CallbackQuery, _: callable, db_session: AsyncSession, db_group=None, **kwargs):
    if not db_group:
        await callback.answer(_("error_group_only"), show_alert=True)
        return
    key = callback.data.split("gs:")[1]
    gs = await _get_or_create_group_setting(db_session, GroupSettings, db_group.id)
    toggle_map = {"eco": "economy_enabled", "games": "games_enabled", "xp": "xp_enabled",
                  "rep": "reputation_enabled", "silent": "silent_actions"}
    if key in toggle_map:
        field = toggle_map[key]
        setattr(gs, field, not getattr(gs, field))
        status = _("btn_enabled") if getattr(gs, field) else _("btn_disabled")
        await callback.answer(status)
        await callback.message.edit_reply_markup(reply_markup=general_settings_kb(_, gs))
    elif key == "maxwarns":
        cycle = [1, 2, 3, 5, 10]
        cur = gs.max_warns or 3
        nxt = cycle[(cycle.index(cur) + 1) % len(cycle)] if cur in cycle else 3
        gs.max_warns = nxt
        await callback.answer(f"{_('btn_max_warns')}: {nxt}")
        await callback.message.edit_reply_markup(reply_markup=general_settings_kb(_, gs))
    elif key == "warnaction":
        actions = ["mute", "kick", "ban"]
        cur = gs.warn_action or "mute"
        nxt = actions[(actions.index(cur) + 1) % len(actions)] if cur in actions else "mute"
        gs.warn_action = nxt
        await callback.answer(f"{_('btn_warn_action')}: {nxt}")
        await callback.message.edit_reply_markup(reply_markup=general_settings_kb(_, gs))


@router.callback_query(F.data == "settings:slowmode")
async def slowmode_menu(callback: CallbackQuery, _: callable, **kwargs):
    await callback.message.edit_text(_("slowmode_menu"), reply_markup=slowmode_kb(_), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("slowmode:"))
async def set_slowmode(callback: CallbackQuery, _: callable, **kwargs):
    seconds = int(callback.data.split("slowmode:")[1])
    try:
        await callback.bot.set_chat_slow_mode_delay(callback.message.chat.id, seconds)
        label = f"{seconds}s" if seconds else _("btn_off")
        await callback.answer(_("slowmode_set").format(value=label))
    except Exception:
        await callback.answer(_("error_generic"), show_alert=True)


@router.callback_query(F.data == "settings:autodel")
async def autodel_menu(callback: CallbackQuery, _: callable, **kwargs):
    builder = InlineKeyboardBuilder()
    builder.button(text=_("btn_off"), callback_data="autodel:0")
    for label, secs in [("30s", 30), ("1m", 60), ("5m", 300), ("10m", 600), ("30m", 1800)]:
        builder.button(text=f"⏱ ◈ {label}", callback_data=f"autodel:{secs}")
    builder.button(text=_("btn_back"), callback_data="settings:menu")
    builder.button(text=_("btn_home"), callback_data="settings:home")
    builder.adjust(3, 3, 2)
    await callback.message.edit_text(_("autodel_menu"), reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("autodel:"))
async def set_autodel(callback: CallbackQuery, _: callable, db_session: AsyncSession, db_group=None, **kwargs):
    if not db_group:
        await callback.answer(_("error_group_only"), show_alert=True)
        return
    seconds = int(callback.data.split("autodel:")[1])
    ws = await _get_or_create_group_setting(db_session, WelcomeSettings, db_group.id)
    ws.delete_after = seconds
    label = f"{seconds}s" if seconds else _("btn_off")
    await callback.answer(_("autodel_set").format(value=label))
