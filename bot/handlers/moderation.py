from aiogram import Router, F, Bot
from aiogram.types import CallbackQuery, Message, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.filters import Command
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_, delete, func
from sqlalchemy.exc import IntegrityError
from bot.database.models import User, GroupMember, GroupSettings, Warning, SecuritySettings, BioLinkProtectionSetting, BioLinkProtectionConfig
from bot.keyboards.moderation import moderation_menu_kb, bio_link_protection_kb, bio_link_mute_duration_kb, bio_link_action_kb, mute_duration_kb, warn_actions_kb
from bot.keyboards.main_menu import back_button_kb
from bot.services.moderation_service import (
    ban_user, unban_user, kick_user, mute_user, unmute_user,
    warn_user, unwarn_user, get_user_warnings, get_user_history, add_note, get_notes
)
from bot.utils.helpers import format_duration, mention_user, safe_username
import structlog
from html import escape
from datetime import datetime, timedelta, timezone
from bot.middlewares.admin_actions import AdminActionMiddleware

logger = structlog.get_logger()
router = Router()

async def _insert_or_get(session: AsyncSession, candidate, model, *conditions):
    """Insert inside a savepoint and recover the row if a concurrent update wins."""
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




async def _delete_moderation_command(message: Message) -> bool:
    """Delete a moderation command only after its action succeeded."""
    try:
        await message.bot.delete_message(chat_id=message.chat.id, message_id=message.message_id)
        return True
    except Exception as exc:
        logger.warning("Could not delete successful moderation command", chat_id=message.chat.id, message_id=message.message_id, error=str(exc))
        return False


_bio_link_settings_drafts = {}
_anonymous_pending_actions = {}


def _is_anonymous_group_admin(message: Message) -> bool:
    return bool(message.sender_chat and message.chat and message.sender_chat.id == message.chat.id and message.chat.type in ("group", "supergroup"))

async def _target_is_group_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
    """Return whether the target is a Telegram group admin/owner."""
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        status = str(getattr(member.status, "value", member.status))
        return status in {"administrator", "creator"}
    except Exception as exc:
        logger.debug("Could not check target admin status", chat_id=chat_id, user_id=user_id, error=str(exc))
        return False


async def _queue_anonymous_confirmation(message: Message, action: str, target, reason: str = "", duration=None, silent: bool = False):
    if not _is_anonymous_group_admin(message):
        return False
    import secrets
    token = secrets.token_urlsafe(9)
    _anonymous_pending_actions[token] = {"chat_id": message.chat.id, "action": action, "target_id": target.id, "reason": reason, "duration": duration, "silent": silent, "command_message_id": message.message_id}
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✅ Confirm action", callback_data=f"anon_confirm:{token}"), InlineKeyboardButton(text="❌ Cancel", callback_data=f"anon_cancel:{token}")]])
    await message.reply(f"🛡️ Anonymous admin requested: <b>{escape(action.upper())}</b> for <code>{target.id}</code>.\nA group admin can confirm this action below.", reply_markup=keyboard, parse_mode="HTML")
    return True


@router.callback_query(F.data.startswith("anon_cancel:"))
async def cancel_anonymous_action(callback: CallbackQuery):
    token = (callback.data or "").split(":", 1)[1]
    pending = _anonymous_pending_actions.get(token)
    if not pending or pending["chat_id"] != callback.message.chat.id:
        await callback.answer("This request expired or was already handled.", show_alert=True)
        return
    del _anonymous_pending_actions[token]
    await callback.message.edit_text("❌ Anonymous admin action cancelled.")
    await callback.answer("Cancelled")


@router.callback_query(F.data.startswith("anon_confirm:"))
async def confirm_anonymous_action(callback: CallbackQuery, bot: Bot, db_session: AsyncSession):
    token = (callback.data or "").split(":", 1)[1]
    pending = _anonymous_pending_actions.get(token)
    if not pending or pending["chat_id"] != callback.message.chat.id:
        await callback.answer("This request expired or was already handled.", show_alert=True)
        return
    try:
        actor = await bot.get_chat_member(pending["chat_id"], callback.from_user.id)
        if actor.status not in ("administrator", "creator"):
            await callback.answer("Only a group admin can confirm this action.", show_alert=True)
            return
    except Exception:
        await callback.answer("Could not verify your admin status.", show_alert=True)
        return
    action, target_id = pending["action"], pending["target_id"]
    reason, duration = pending.get("reason", ""), pending.get("duration")
    try:
        if action == "ban":
            ok = await ban_user(bot, db_session, pending["chat_id"], target_id, callback.from_user.id, reason, pending.get("until"))
        elif action == "kick":
            ok = await kick_user(bot, db_session, pending["chat_id"], target_id, callback.from_user.id, reason)
        elif action == "mute":
            ok = await mute_user(bot, db_session, pending["chat_id"], target_id, callback.from_user.id, duration, reason)
        elif action == "unban":
            ok = await unban_user(bot, db_session, pending["chat_id"], target_id, callback.from_user.id)
        elif action == "unmute":
            ok = await unmute_user(bot, db_session, pending["chat_id"], target_id, callback.from_user.id)
        elif action in ("promote", "demote"):
            if action == "promote":
                bot_me = await bot.get_me()
                bot_member = await bot.get_chat_member(pending["chat_id"], bot_me.id)
                if bot_member.status != "administrator" or not getattr(bot_member, "can_promote_members", False):
                    raise RuntimeError("Alexa needs Add New Admins permission.")
                await bot.promote_chat_member(chat_id=pending["chat_id"], user_id=target_id, can_manage_chat=True, can_delete_messages=True, can_manage_video_chats=True, can_restrict_members=True, can_promote_members=False, can_change_info=False, can_invite_users=True, can_pin_messages=True, can_post_messages=False, can_edit_messages=False, can_manage_topics=True)
            else:
                await bot.promote_chat_member(pending["chat_id"], target_id, can_manage_chat=False, can_delete_messages=False, can_manage_video_chats=False, can_restrict_members=False, can_promote_members=False, can_change_info=False, can_invite_users=False, can_pin_messages=False, can_post_messages=False, can_edit_messages=False, can_manage_topics=False)
            ok = True
        else:
            ok = False
        if ok:
            del _anonymous_pending_actions[token]
            try:
                await bot.delete_message(chat_id=pending["chat_id"], message_id=pending.get("command_message_id"))
            except Exception as exc:
                logger.debug("Could not delete confirmed moderation command", error=str(exc))
            if pending.get("silent"):
                try:
                    await callback.message.delete()
                except Exception as exc:
                    logger.debug("Could not remove silent-action confirmation prompt", error=str(exc))
                await callback.answer()
            else:
                await callback.message.edit_text(f"✅ <b>{escape(action.title())} confirmed and completed.</b>\nTarget ID: <code>{target_id}</code>", parse_mode="HTML")
                await callback.answer("Action completed")
        else:
            await callback.answer("Action failed; check Alexa's permissions and target status.", show_alert=True)
    except Exception as exc:
        logger.exception("Anonymous admin confirmation failed", action=action, chat_id=pending["chat_id"], target_id=target_id, error=str(exc))
        await callback.answer(f"Action failed: {str(exc)[:150]}", show_alert=True)

router.message.outer_middleware(AdminActionMiddleware(
    commands={"ban", "sban", "dban", "tban", "unban", "kick", "mute", "smute", "unmute", "warn", "unwarn", "warns", "warnings", "history", "note", "del", "purg", "pin", "unpin", "ro", "setrole", "clearrole", "role", "resetwarn", "resetwarns", "approvebio", "biowhitelist", "unapprovebio", "channelguard", "promote", "demote"}
))
router.callback_query.outer_middleware(AdminActionMiddleware(prefixes=("mod:", "mute_duration:", "ban_duration:", "warn_action:", "ban_confirm:", "anon_confirm:", "anon_cancel:")))


async def get_target_user(message: Message, session: AsyncSession) -> tuple:
    """Resolve moderation targets consistently from replies, numeric IDs, or known usernames."""
    target = None
    text = message.text or ""
    parts = text.split(None, 2)
    identifier = parts[1].strip() if len(parts) > 1 else ""
    reason = parts[2] if len(parts) > 2 else ""

    # A real replied-to Telegram user is the most reliable target. Some messages
    # (anonymous admins/channel posts) have no from_user, so fall back to args.
    replied = getattr(message, "reply_to_message", None)
    tg_user = getattr(replied, "from_user", None) if replied else None
    logger.info(
        "Moderation target resolution",
        command=(text.split(None, 1)[0] if text else ""),
        chat_id=getattr(getattr(message, "chat", None), "id", None),
        message_id=getattr(message, "message_id", None),
        has_reply=bool(replied),
        reply_message_id=getattr(replied, "message_id", None) if replied else None,
        reply_from_user_id=getattr(tg_user, "id", None) if tg_user else None,
    )
    if tg_user is not None:
        # On reply commands, preserve every argument after the command (for
        # example, /mute 1h spam) so duration/reason parsing still works.
        reason = " ".join(text.split()[1:])
        target = await session.get(User, tg_user.id)
        if target is None:
            target = await _insert_or_get(
                session,
                User(
                    id=tg_user.id, telegram_id=tg_user.id,
                    first_name=tg_user.first_name or "User",
                    last_name=tg_user.last_name, username=tg_user.username,
                    is_bot=tg_user.is_bot,
                ),
                User, User.id == tg_user.id,
            )
        return target, reason

    # Telegram clickable text mentions contain the actual user ID.
    for entity in (message.entities or []):
        if entity.type == "text_mention" and entity.user:
            mentioned = entity.user
            target = await session.get(User, mentioned.id)
            if target is None:
                target = await _insert_or_get(
                    session,
                    User(
                        id=mentioned.id, telegram_id=mentioned.id,
                        first_name=mentioned.first_name or "User",
                        last_name=mentioned.last_name, username=mentioned.username,
                        is_bot=mentioned.is_bot,
                    ),
                    User, User.id == mentioned.id,
                )
            return target, reason

    if not identifier:
        return None, reason
    if identifier.startswith("@"):
        username = identifier.lstrip("@").strip().lower()
        if username:
            # Older rows may store usernames with a leading @; normalize both forms.
            target = await session.scalar(
                select(User).where(
                    func.lower(func.replace(User.username, "@", "")) == username
                )
            )
    else:
        try:
            uid = int(identifier)
        except ValueError:
            username = identifier.lstrip("@").lower()
            target = await session.scalar(
                select(User).where(
                    func.lower(func.replace(User.username, "@", "")) == username
                )
            )
        else:
            if uid > 0:
                target = await session.get(User, uid)
                if target is None:
                    target = await _insert_or_get(
                        session, User(id=uid, telegram_id=uid, first_name=f"User {uid}", is_bot=False),
                        User, User.id == uid,
                    )
    return target, reason


async def _bio_link_protection_enabled(db_session: AsyncSession, chat_id: int) -> bool:
    setting = await db_session.scalar(
        select(BioLinkProtectionSetting).where(BioLinkProtectionSetting.group_id == chat_id)
    )
    if setting is not None:
        return bool(setting.enabled)
    # Keep the previous behavior until an admin makes an explicit choice.
    return False


@router.message(Command("channelguard"))
async def cmd_channelguard(message: Message, db_session: AsyncSession, **kwargs):
    """Manage ChannelGuard: bio URLs and profile-connected personal channels."""
    if message.chat.type not in ("group", "supergroup") or not message.from_user:
        await message.reply("Use /channelguard inside a group.")
        return
    try:
        actor = await message.bot.get_chat_member(message.chat.id, message.from_user.id)
        status = str(getattr(actor.status, "value", actor.status))
        if status not in ("administrator", "creator", "owner"):
            await message.reply("Only group admins can manage ChannelGuard.")
            return
    except Exception:
        await message.reply("Could not verify your group-admin permissions.")
        return

    parts = (message.text or "").split()
    requested = parts[1].lower() if len(parts) > 1 else ""
    if requested not in ("", "on", "off"):
        await message.reply("Usage: /channelguard on, /channelguard off, or /channelguard for status.")
        return

    setting = await db_session.scalar(
        select(BioLinkProtectionSetting).where(
            BioLinkProtectionSetting.group_id == message.chat.id
        )
    )
    if requested:
        enabled = requested == "on"
        if setting is None:
            setting, _created = await _insert_or_get(
                db_session,
                BioLinkProtectionSetting(group_id=message.chat.id, enabled=enabled),
                BioLinkProtectionSetting,
                BioLinkProtectionSetting.group_id == message.chat.id,
            )
        setting.enabled = enabled
        try:
            await db_session.commit()
        except Exception as exc:
            await db_session.rollback()
            logger.warning("Could not save ChannelGuard switch", group_id=message.chat.id, error=str(exc))
            await message.reply("Could not save ChannelGuard right now. Try again.")
            return
    else:
        enabled = bool(setting and setting.enabled)

    state = "🟢 ON" if enabled else "🔴 OFF"
    await message.reply(
        f"🛡️ <b>ChannelGuard: {state}</b>\n\n"
        "Checks member bio links and flags any profile-connected personal channel, including its exposed description/posts. "
        "A profile-connected personal channel is itself a violation.\n"
        "Warnings 1–2 mute until clean verification; warning 3 applies the saved permanent Ban or Mute action.",
        parse_mode="HTML",
    )


@router.callback_query(F.data == "menu:moderation")
async def moderation_menu(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    enabled = await _bio_link_protection_enabled(db_session, callback.message.chat.id)
    await callback.message.edit_text(
        _("moderation_menu"),
        reply_markup=moderation_menu_kb(_, bio_link_enabled=enabled),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data == "mod:menu")
async def moderation_menu_back(callback: CallbackQuery, _: callable, db_session: AsyncSession, **kwargs):
    enabled = await _bio_link_protection_enabled(db_session, callback.message.chat.id)
    await callback.message.edit_text(
        _("moderation_menu"),
        reply_markup=moderation_menu_kb(_, bio_link_enabled=enabled),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data == "mod:bio_link_protection")
async def open_bio_link_protection(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    chat = callback.message.chat
    if chat.type not in ("group", "supergroup"):
        await callback.answer("Open Moderation inside the group you want to configure.", show_alert=True)
        return
    try:
        actor = await callback.bot.get_chat_member(chat.id, callback.from_user.id)
        if actor.status not in ("administrator", "creator"):
            await callback.answer("Only group admins can change this protection.", show_alert=True)
            return
    except Exception:
        await callback.answer("Could not verify your group-admin permissions.", show_alert=True)
        return
    enabled = await _bio_link_protection_enabled(db_session, chat.id)
    config = await db_session.scalar(
        select(BioLinkProtectionConfig).where(BioLinkProtectionConfig.group_id == chat.id)
    )
    action = config.action if config and config.action in {"warn_mute", "warn_ban", "mute", "ban"} else "warn_mute"
    duration = int(config.mute_duration) if config and config.mute_duration is not None else 86400
    if duration == 0:
        duration = 86400  # Legacy value written by the old final-action toggle; new default is one day.
    await callback.message.edit_text(
        "🛡️ <b>Bio+Channel Analyser</b>\n\n"
        "Checks member bio links and profile-connected personal channels, including exposed links. "
        "The first violating message is deleted immediately. Warnings 1–2 apply the selected mute duration. "
        "The selected permanent action applies on warning 3.\n\n"
        f"Analyser: <b>{'ON' if enabled else 'OFF'}</b>\n"
        f"Warning mute: <b>{'Permanent Mute' if duration == -1 else '1 Hour' if duration == 3600 else '1 Day'}</b>\n"
        f"After 3 warnings: <b>{'Ban' if action in {'warn_ban', 'ban'} else 'Permanent Mute'}</b>",
        parse_mode="HTML",
        reply_markup=bio_link_protection_kb(enabled, action, duration),
    )
    await callback.answer()


@router.callback_query(F.data == "mod:bio_toggle")
async def toggle_bio_link_analyser(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    currently_enabled = await _bio_link_protection_enabled(db_session, callback.message.chat.id)
    await _set_bio_link_protection(callback, db_session, not currently_enabled)


@router.callback_query(F.data == "mod:bio_action_toggle")
async def toggle_bio_link_final_action(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    chat = callback.message.chat
    if chat.type not in ("group", "supergroup"):
        await callback.answer("Open this menu inside the group you want to configure.", show_alert=True)
        return
    try:
        actor = await callback.bot.get_chat_member(chat.id, callback.from_user.id)
        status = str(getattr(actor.status, "value", actor.status))
        if status not in {"administrator", "creator", "owner"}:
            await callback.answer("Only group admins can change these settings.", show_alert=True)
            return
    except Exception:
        await callback.answer("Could not verify your group-admin permissions.", show_alert=True)
        return
    config = await db_session.scalar(
        select(BioLinkProtectionConfig).where(BioLinkProtectionConfig.group_id == chat.id)
    )
    if config is None:
        config = await _insert_or_get(
            db_session,
            BioLinkProtectionConfig(group_id=chat.id, action="warn_mute", mute_duration=86400),
            BioLinkProtectionConfig,
            BioLinkProtectionConfig.group_id == chat.id,
        )
    config.action = "warn_mute" if config.action in {"warn_ban", "ban"} else "warn_ban"
    try:
        await db_session.commit()
    except Exception as exc:
        await db_session.rollback()
        logger.warning("Could not save Bio+Channel final action", group_id=chat.id, error=str(exc))
        await callback.answer("Could not save this setting. Try again.", show_alert=True)
        return
    enabled = await _bio_link_protection_enabled(db_session, chat.id)
    duration = int(config.mute_duration) if config.mute_duration is not None else 86400
    if duration == 0:
        duration = 86400
    await callback.message.edit_reply_markup(reply_markup=bio_link_protection_kb(enabled, config.action, duration))
    await callback.answer("After 3 warnings: " + ("Ban" if config.action == "warn_ban" else "Permanent Mute"))


@router.callback_query(F.data == "mod:bio_mute_duration")
async def open_bio_mute_duration(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    chat = callback.message.chat
    if chat.type not in ("group", "supergroup"):
        await callback.answer("Open this setting inside the group.", show_alert=True)
        return
    try:
        actor = await callback.bot.get_chat_member(chat.id, callback.from_user.id)
        status = str(getattr(actor.status, "value", actor.status))
        if status not in {"administrator", "creator", "owner"}:
            await callback.answer("Only group admins can change this setting.", show_alert=True)
            return
    except Exception:
        await callback.answer("Could not verify your group-admin permissions.", show_alert=True)
        return
    config = await db_session.scalar(
        select(BioLinkProtectionConfig).where(BioLinkProtectionConfig.group_id == chat.id)
    )
    duration = int(config.mute_duration) if config and config.mute_duration is not None else 86400
    if duration == 0:
        duration = 86400
    await callback.message.edit_text(
        "⏱️ <b>Bio+Channel Warning Mute</b>\n\n"
        "Choose how long warnings 1–2 mute the member. A clean profile verification can unmute them earlier. "
        "Warning 3 still uses the separate permanent Ban/Mute setting.",
        parse_mode="HTML",
        reply_markup=bio_link_mute_duration_kb(duration),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("mod:bio_mute_duration_set:"))
async def set_bio_mute_duration(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    chat = callback.message.chat
    if chat.type not in ("group", "supergroup"):
        await callback.answer("Open this setting inside the group.", show_alert=True)
        return
    try:
        actor = await callback.bot.get_chat_member(chat.id, callback.from_user.id)
        status = str(getattr(actor.status, "value", actor.status))
        if status not in {"administrator", "creator", "owner"}:
            await callback.answer("Only group admins can change this setting.", show_alert=True)
            return
        duration = int(callback.data.rsplit(":", 1)[-1])
    except (ValueError, TypeError):
        await callback.answer("Invalid mute duration.", show_alert=True)
        return
    except Exception:
        await callback.answer("Could not verify your group-admin permissions.", show_alert=True)
        return
    if duration not in {3600, 86400, -1}:
        await callback.answer("Invalid mute duration.", show_alert=True)
        return
    config = await db_session.scalar(
        select(BioLinkProtectionConfig).where(BioLinkProtectionConfig.group_id == chat.id)
    )
    if config is None:
        config = await _insert_or_get(
            db_session,
            BioLinkProtectionConfig(group_id=chat.id, action="warn_mute", mute_duration=86400),
            BioLinkProtectionConfig,
            BioLinkProtectionConfig.group_id == chat.id,
        )
    config.mute_duration = duration
    try:
        await db_session.commit()
    except Exception as exc:
        await db_session.rollback()
        logger.warning("Could not save Bio+Channel warning mute duration", group_id=chat.id, error=str(exc))
        await callback.answer("Could not save this setting. Try again.", show_alert=True)
        return
    enabled = await _bio_link_protection_enabled(db_session, chat.id)
    action = config.action if config.action in {"warn_mute", "warn_ban", "mute", "ban"} else "warn_mute"
    await callback.message.edit_text(
        "🛡️ <b>Bio+Channel Analyser</b>\n\n"
        "The first violating message is deleted immediately. Warnings 1–2 use the selected mute duration. "
        "The selected permanent action applies on warning 3.\n\n"
        f"Analyser: <b>{'ON' if enabled else 'OFF'}</b>\n"
        f"Warning mute: <b>{'Permanent Mute' if duration == -1 else '1 Hour' if duration == 3600 else '1 Day'}</b>\n"
        f"After 3 warnings: <b>{'Ban' if action in {'warn_ban', 'ban'} else 'Permanent Mute'}</b>",
        parse_mode="HTML",
        reply_markup=bio_link_protection_kb(enabled, action, duration),
    )
    await callback.answer("Warning mute duration saved.")


@router.callback_query(F.data == "mod:bio_link_settings")
async def open_bio_link_settings(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    chat = callback.message.chat
    if chat.type not in ("group", "supergroup"):
        await callback.answer("Open this menu inside the group you want to configure.", show_alert=True)
        return
    try:
        actor = await callback.bot.get_chat_member(chat.id, callback.from_user.id)
        if actor.status not in ("administrator", "creator"):
            await callback.answer("Only group admins can change these settings.", show_alert=True)
            return
    except Exception:
        await callback.answer("Could not verify your group-admin permissions.", show_alert=True)
        return
    config = await db_session.scalar(select(BioLinkProtectionConfig).where(BioLinkProtectionConfig.group_id == chat.id))
    action = config.action if config and config.action in {"warn_mute", "warn_ban"} else "warn_mute"
    duration = 3600
    _bio_link_settings_drafts[(chat.id, callback.from_user.id)] = {"action": action, "duration": duration}
    await callback.message.edit_text(
        "⚙️ <b>ChannelGuard Settings</b>\n\n"
        "Choose what happens after 3 Bio+Channel warnings. "
        "Choose a permanent mute or permanent ban after the third warning. Save Settings to apply.\n\n"
        f"Selected action: <b>{'3 WARNINGS → PERMANENT BAN' if action == 'warn_ban' else '3 WARNINGS → PERMANENT MUTE'}</b>",
        parse_mode="HTML",
        reply_markup=bio_link_action_kb(action, duration),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("mod:bio_action:"))
async def select_bio_link_action(callback: CallbackQuery, **kwargs):
    action = callback.data.rsplit(":", 1)[-1]
    if action not in {"warn_mute", "warn_ban"}:
        await callback.answer("Invalid action.", show_alert=True)
        return
    key = (callback.message.chat.id, callback.from_user.id)
    draft = _bio_link_settings_drafts.setdefault(key, {"action": "warn_mute", "duration": 3600})
    draft["action"] = action
    draft["duration"] = 3600
    await callback.message.edit_reply_markup(reply_markup=bio_link_action_kb(action, 3600))
    await callback.answer("Action selected. Save to apply.")


@router.callback_query(F.data.startswith("mod:bio_duration:"))
async def select_bio_link_duration(callback: CallbackQuery, **kwargs):
    try:
        duration = int(callback.data.rsplit(":", 1)[-1])
    except ValueError:
        await callback.answer("Invalid duration.", show_alert=True)
        return
    if duration != 3600:
        await callback.answer("Invalid duration.", show_alert=True)
        return
    key = (callback.message.chat.id, callback.from_user.id)
    draft = _bio_link_settings_drafts.setdefault(key, {"action": "warn_mute", "duration": 3600})
    draft["action"] = "warn_mute"
    draft["duration"] = 3600
    await callback.message.edit_reply_markup(reply_markup=bio_link_action_kb("warn_mute", 3600))
    await callback.answer("Mute duration selected. Save to apply.")


@router.callback_query(F.data == "mod:bio_settings_save")
async def save_bio_link_settings(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    chat = callback.message.chat
    if chat.type not in ("group", "supergroup"):
        await callback.answer("Open this menu inside the group you want to configure.", show_alert=True)
        return
    try:
        actor = await callback.bot.get_chat_member(chat.id, callback.from_user.id)
        if actor.status not in ("administrator", "creator"):
            await callback.answer("Only group admins can save these settings.", show_alert=True)
            return
    except Exception:
        await callback.answer("Could not verify your group-admin permissions.", show_alert=True)
        return
    key = (chat.id, callback.from_user.id)
    draft = _bio_link_settings_drafts.get(key, {"action": "warn_mute", "duration": 3600})
    config = await db_session.scalar(select(BioLinkProtectionConfig).where(BioLinkProtectionConfig.group_id == chat.id))
    if config is None:
        config = await _insert_or_get(
            db_session,
            BioLinkProtectionConfig(group_id=chat.id, action="warn_mute", mute_duration=3600),
            BioLinkProtectionConfig, BioLinkProtectionConfig.group_id == chat.id,
        )
    config.action = draft.get("action", "warn_mute")
    config.mute_duration = 3600
    try:
        await db_session.commit()
    except Exception as exc:
        await db_session.rollback()
        logger.warning("Failed to save bio-link protection configuration", group_id=chat.id, error=str(exc))
        await callback.answer("Could not save settings. Try again.", show_alert=True)
        return
    _bio_link_settings_drafts.pop(key, None)
    await callback.message.edit_text(
        "✅ <b>ChannelGuard settings saved</b>\n\n"
        f"Action: <b>{'3 WARNINGS → PERMANENT BAN' if config.action == 'warn_ban' else '3 WARNINGS → PERMANENT MUTE'}</b>\n\n"
        "These settings apply only to this group.",
        parse_mode="HTML",
        reply_markup=bio_link_protection_kb(await _bio_link_protection_enabled(db_session, chat.id)),
    )
    await callback.answer("Settings saved.")


@router.callback_query(F.data == "mod:bio_link_status")
async def bio_link_status(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    enabled = await _bio_link_protection_enabled(db_session, callback.message.chat.id)
    await callback.answer("ChannelGuard is " + ("ON." if enabled else "OFF."), show_alert=True)


async def _set_bio_link_protection(callback: CallbackQuery, db_session: AsyncSession, enabled: bool):
    chat = callback.message.chat
    if chat.type not in ("group", "supergroup"):
        await callback.answer("Open Moderation inside the group you want to configure.", show_alert=True)
        return
    try:
        actor = await callback.bot.get_chat_member(chat.id, callback.from_user.id)
        if actor.status not in ("administrator", "creator"):
            await callback.answer("Only group admins can change this protection.", show_alert=True)
            return
    except Exception:
        await callback.answer("Could not verify your group-admin permissions.", show_alert=True)
        return

    setting = await db_session.scalar(
        select(BioLinkProtectionSetting).where(BioLinkProtectionSetting.group_id == chat.id)
    )
    if setting is None:
        setting = await _insert_or_get(
            db_session, BioLinkProtectionSetting(group_id=chat.id, enabled=enabled),
            BioLinkProtectionSetting, BioLinkProtectionSetting.group_id == chat.id,
        )
    setting.enabled = enabled
    try:
        await db_session.commit()
    except Exception as exc:
        await db_session.rollback()
        logger.warning("Failed to save bio-link protection setting", group_id=chat.id, error=str(exc))
        await callback.answer("Could not save this setting. Try again.", show_alert=True)
        return

    config = await db_session.scalar(
        select(BioLinkProtectionConfig).where(BioLinkProtectionConfig.group_id == chat.id)
    )
    action = config.action if config and config.action in {"warn_mute", "warn_ban", "mute", "ban"} else "warn_mute"
    duration = int(config.mute_duration) if config and config.mute_duration is not None else 86400
    if duration == 0:
        duration = 86400
    await callback.message.edit_text(
        "🛡️ <b>Bio+Channel Analyser</b>\n\n"
        f"Analyser: <b>{'ON' if enabled else 'OFF'}</b>\n"
        f"Warning mute: <b>{'Permanent Mute' if duration == -1 else '1 Hour' if duration == 3600 else '1 Day'}</b>\n"
        f"After 3 warnings: <b>{'Ban' if action in {'warn_ban', 'ban'} else 'Permanent Mute'}</b>",
        parse_mode="HTML",
        reply_markup=bio_link_protection_kb(enabled, action, duration),
    )
    await callback.answer("Bio+Channel Analyser " + ("enabled." if enabled else "disabled."))


@router.callback_query(F.data == "mod:bio_link_on")
async def enable_bio_link_protection(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    await _set_bio_link_protection(callback, db_session, True)


@router.callback_query(F.data == "mod:bio_link_off")
async def disable_bio_link_protection(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    await _set_bio_link_protection(callback, db_session, False)


@router.message(Command("approvebio", "biowhitelist"))
async def cmd_approvebio(message: Message, db_session: AsyncSession, **kwargs):
    """Whitelist a member from bio-link protection; group admins only via AdminActionMiddleware."""
    if message.chat.type not in ("group", "supergroup"):
        await message.reply("Use /biowhitelist in a group.")
        return
    target, _ = await get_target_user(message, db_session)
    if not target:
        await message.reply("Reply to the member's message or use /biowhitelist @username (or user ID).")
        return
    member = await db_session.scalar(
        select(GroupMember).where(
            GroupMember.group_id == message.chat.id,
            GroupMember.user_id == target.id,
        )
    )
    if member is None:
        member = await _insert_or_get(
            db_session,
            GroupMember(group_id=message.chat.id, user_id=target.id, is_whitelisted=True),
            GroupMember,
            GroupMember.group_id == message.chat.id,
            GroupMember.user_id == target.id,
        )
    member.is_whitelisted = True
    from bot.services.channelguard import clear_channelguard_warning_records, clear_channelguard_redis_counter
    try:
        await clear_channelguard_warning_records(db_session, message.chat.id, target.id)
        await db_session.commit()
        await clear_channelguard_redis_counter(getattr(message.bot, "_redis_client", None), message.chat.id, target.id)
    except Exception as exc:
        await db_session.rollback()
        logger.exception("Failed to approve bio-link exemption", group_id=message.chat.id, user_id=target.id, error=str(exc))
        await message.reply("❌ Could not save this approval. Please check the database logs.")
        return
    await message.reply(
        f"✅ {escape(safe_username(target))} is approved for ChannelGuard and can keep links in their bio.",
        parse_mode="HTML",
    )


@router.message(Command("unapprovebio"))
async def cmd_unapprovebio(message: Message, db_session: AsyncSession, **kwargs):
    """Remove a member from the Bio+Channel Analyser whitelist."""
    if message.chat.type not in ("group", "supergroup"):
        await message.reply("Use /unapprovebio in a group.")
        return
    target, _ = await get_target_user(message, db_session)
    if not target:
        await message.reply("Reply to the member or use /unapprovebio @username (or user ID).")
        return
    member = await db_session.scalar(select(GroupMember).where(
        GroupMember.group_id == message.chat.id, GroupMember.user_id == target.id
    ))
    if member is None or not member.is_whitelisted:
        await message.reply("ℹ️ This member is not on the Bio+Channel whitelist.")
        return
    member.is_whitelisted = False
    try:
        await db_session.commit()
    except Exception as exc:
        await db_session.rollback()
        logger.warning("Could not remove Bio+Channel whitelist entry", group_id=message.chat.id, user_id=target.id, error=str(exc))
        await message.reply("❌ Could not remove this whitelist entry. Try again.")
        return
    await message.reply(f"✅ {escape(safe_username(target))} has been removed from the Bio+Channel whitelist. Protection applies again.", parse_mode="HTML")


@router.message(Command("ban"))
async def cmd_ban(message: Message, bot: Bot, _: callable, db_session: AsyncSession, db_group=None, db_user=None, **kwargs):
    if message.chat.type == "private":
        await message.reply(_("error_group_only"))
        return
    target, reason = await get_target_user(message, db_session)
    if not target:
        await message.reply(_("provide_user"))
        return
    if await _queue_anonymous_confirmation(message, "ban", target, reason):
        return
    success = await ban_user(bot, db_session, message.chat.id, target.id, message.from_user.id if message.from_user else 0, reason)
    if success:
        await _delete_moderation_command(message)
        name = mention_user(target.id, safe_username(target))
        await message.answer(_("user_banned").format(name=name, reason=reason or _("no_reason")), parse_mode="HTML")
    else:
        if await _target_is_group_admin(bot, message.chat.id, target.id):
            await message.reply("🚫 You can't ban a group admin.")
        else:
            await message.reply("⚠️ I couldn't ban this member. Please check that ALEXA has Ban Users permission.")


@router.message(Command("sban"))
async def cmd_sban(message: Message, bot: Bot, db_session: AsyncSession, **kwargs):
    """Silently ban a member; the command is removed only after success."""
    if message.chat.type not in ("group", "supergroup"):
        await message.answer("This command only works in groups.")
        return
    target, reason = await get_target_user(message, db_session)
    if not target:
        await message.reply("Reply to a member's message or use /sban @username (or user ID).")
        return
    if await _queue_anonymous_confirmation(message, "ban", target, reason, silent=True):
        return
    success = await ban_user(bot, db_session, message.chat.id, target.id, message.from_user.id if message.from_user else 0, reason)
    if success:
        await _delete_moderation_command(message)
    else:
        if await _target_is_group_admin(bot, message.chat.id, target.id):
            await message.answer("🚫 You can't ban a group admin.")
        else:
            await message.answer("⚠️ I couldn't ban this member. Please check ALEXA's Ban Users permission.")


@router.message(Command("tban"))
async def cmd_tban(message: Message, bot: Bot, db_session: AsyncSession, **kwargs):
    """Temporarily ban a member for the duration supplied by an admin."""
    if message.chat.type not in ("group", "supergroup"):
        await message.answer("This command only works in groups.")
        return
    target, args = await get_target_user(message, db_session)
    if not target:
        await message.reply("Usage: /tban @username 1h [reason], or reply with /tban 1h [reason].")
        return
    from bot.utils.helpers import parse_duration
    parts = args.split(None, 1) if args else []
    duration = parse_duration(parts[0]) if parts else None
    if not duration or duration <= 0:
        await message.reply("Please provide a valid duration, e.g. /tban @username 1h spam or reply with /tban 1h spam.")
        return
    reason = parts[1] if len(parts) > 1 else ""
    until = datetime.now(timezone.utc) + timedelta(seconds=duration)
    if await _queue_anonymous_confirmation(message, "ban", target, reason):
        token = next((k for k, v in _anonymous_pending_actions.items() if v.get("command_message_id") == message.message_id), None)
        if token:
            _anonymous_pending_actions[token]["until"] = until
        return
    success = await ban_user(bot, db_session, message.chat.id, target.id, message.from_user.id if message.from_user else 0, reason, until)
    if success:
        await _delete_moderation_command(message)
        await message.answer(f"✅ {mention_user(target.id, safe_username(target))} has been temporarily banned for {escape(format_duration(duration))}.\nReason: {escape(reason or 'No reason provided')}", parse_mode="HTML")
    else:
        await message.answer("❌ Temporary ban failed. Check Alexa's Ban Users permission and the target's status.")


@router.message(Command("dban"))
async def cmd_dban(message: Message, bot: Bot, db_session: AsyncSession, **kwargs):
    """Ban a member for one day (24 hours)."""
    if message.chat.type not in ("group", "supergroup"):
        await message.answer("This command only works in groups.")
        return
    target, reason = await get_target_user(message, db_session)
    if not target:
        await message.reply("Reply to a member's message or use /dban @username (or user ID).")
        return
    until = datetime.now(timezone.utc) + timedelta(days=1)
    if await _queue_anonymous_confirmation(message, "ban", target, reason):
        token = next((k for k, v in _anonymous_pending_actions.items() if v.get("command_message_id") == message.message_id), None)
        if token:
            _anonymous_pending_actions[token]["until"] = until
        return
    success = await ban_user(bot, db_session, message.chat.id, target.id, message.from_user.id if message.from_user else 0, reason, until)
    if success:
        await _delete_moderation_command(message)
        await message.answer(f"✅ {mention_user(target.id, safe_username(target))} has been banned for 1 day (24 hours).\nReason: {escape(reason or 'No reason provided')}", parse_mode="HTML")
    else:
        await message.answer("❌ 1-day ban failed. Check Alexa's Ban Users permission and the target's status.")


@router.message(Command("unban"))
async def cmd_unban(message: Message, bot: Bot, _: callable, db_session: AsyncSession, **kwargs):
    if message.chat.type == "private":
        return
    target, _ = await get_target_user(message, db_session)
    if not target:
        await message.reply(_("provide_user"))
        return
    if await _queue_anonymous_confirmation(message, "unban", target):
        return
    success = await unban_user(bot, db_session, message.chat.id, target.id, message.from_user.id if message.from_user else 0)
    if success:
        await message.reply(_("user_unbanned").format(name=mention_user(target.id, safe_username(target))), parse_mode="HTML")
    else:
        await message.reply("❌ Unban failed. Check ALEXA's Ban Users permission and the target ID.")


@router.message(Command("kickme"))
async def cmd_kickme(message: Message, bot: Bot, db_session: AsyncSession, **kwargs):
    """Let a member voluntarily leave the group through Alexa."""
    if message.chat.type not in ("group", "supergroup"):
        return
    if not message.from_user:
        await message.reply("I couldn't identify who wants to leave.")
        return

    user = message.from_user
    if await _target_is_group_admin(bot, message.chat.id, user.id):
        await message.reply("👑 Admins can't use /kickme. Please leave the group manually.")
        return

    success = await kick_user(
        bot, db_session, message.chat.id, user.id, user.id,
        "Self-requested via /kickme",
    )
    if success:
        name = mention_user(user.id, safe_username(user))
        await message.answer(f"😂 As your wish, {name}!\n🚪 <b>GET OUT!</b>", parse_mode="HTML")
    else:
        await message.reply("❌ Couldn't remove you. Alexa may need Ban Users permission.")


@router.message(Command("kick"))
async def cmd_kick(message: Message, bot: Bot, _: callable, db_session: AsyncSession, **kwargs):
    if message.chat.type == "private":
        return
    target, reason = await get_target_user(message, db_session)
    if not target:
        await message.reply(_("provide_user"))
        return
    if await _queue_anonymous_confirmation(message, "kick", target, reason):
        return
    success = await kick_user(bot, db_session, message.chat.id, target.id, message.from_user.id if message.from_user else 0, reason)
    if success:
        name = mention_user(target.id, safe_username(target))
        await message.reply(_("user_kicked").format(name=name, reason=reason or _("no_reason")), parse_mode="HTML")
    else:
        await message.reply("❌ Kick failed. Check ALEXA's Ban Users permission and the target's admin status.")


@router.message(Command("mute"))
async def cmd_mute(message: Message, bot: Bot, _: callable, db_session: AsyncSession, **kwargs):
    if message.chat.type == "private":
        return
    target, args = await get_target_user(message, db_session)
    if not target:
        await message.reply(_("provide_user"))
        return

    from bot.utils.helpers import parse_duration
    duration = None
    reason = args
    if args:
        parts = args.split(None, 1)
        dur = parse_duration(parts[0])
        if dur:
            duration = dur
            reason = parts[1] if len(parts) > 1 else ""

    if await _queue_anonymous_confirmation(message, "mute", target, reason, duration):
        return
    success = await mute_user(bot, db_session, message.chat.id, target.id, message.from_user.id if message.from_user else 0, duration, reason)
    if success:
        await _delete_moderation_command(message)
        name = mention_user(target.id, safe_username(target))
        dur_str = format_duration(duration) if duration else "Forever"
        await message.answer(
            _("user_muted").format(name=name, duration=dur_str, reason=reason or _("no_reason")),
            parse_mode="HTML",
        )
    else:
        if await _target_is_group_admin(bot, message.chat.id, target.id):
            await message.reply("🚫 You can't mute a group admin.")
        else:
            await message.reply("⚠️ I couldn't mute this member. Please check that ALEXA is an admin with Restrict Members permission.")


@router.message(Command("smute"))
async def cmd_smute(message: Message, bot: Bot, db_session: AsyncSession, **kwargs):
    """Silently mute a member; duration is optional and defaults to indefinite."""
    if message.chat.type not in ("group", "supergroup"):
        await message.answer("This command only works in groups.")
        return
    target, args = await get_target_user(message, db_session)
    if not target:
        await message.reply("Reply to a member's message or use /smute @username (or user ID).")
        return
    from bot.utils.helpers import parse_duration
    duration = None
    reason = args
    if args:
        parts = args.split(None, 1)
        parsed = parse_duration(parts[0])
        if parsed:
            duration = parsed
            reason = parts[1] if len(parts) > 1 else ""
    if await _queue_anonymous_confirmation(message, "mute", target, reason, duration, silent=True):
        return
    success = await mute_user(bot, db_session, message.chat.id, target.id, message.from_user.id if message.from_user else 0, duration, reason)
    if success:
        await _delete_moderation_command(message)
    else:
        if await _target_is_group_admin(bot, message.chat.id, target.id):
            await message.answer("🚫 You can't mute a group admin.")
        else:
            await message.answer("⚠️ I couldn't mute this member. Please check ALEXA's Restrict Members permission.")


@router.message(Command("unmute"))
async def cmd_unmute(message: Message, bot: Bot, _: callable, db_session: AsyncSession, **kwargs):
    if message.chat.type == "private":
        await message.answer("This command only works in groups.")
        return
    target, _reason = await get_target_user(message, db_session)
    # Bare /unmute is a member self-service action; targeted unmute stays admin-only.
    if not target and message.from_user:
        target_id = message.from_user.id
        try:
            success = await unmute_user(bot, db_session, message.chat.id, target_id, target_id)
            if success:
                await db_session.commit()
                await message.answer("✅ You have been unmuted.")
            else:
                await db_session.rollback()
                await message.answer("❌ Self-unmute failed. You may not be muted, or Alexa may lack Restrict Members permission.")
        except Exception as exc:
            await db_session.rollback()
            logger.warning("Self-unmute failed", chat_id=message.chat.id, user_id=target_id, error=str(exc))
            await message.answer("❌ Could not unmute you right now. Please ask a group admin.")
        return
    if not target:
        await message.answer("Reply to the muted member's message with /unmute, or use /unmute <user ID>.")
        return
    try:
        if await _queue_anonymous_confirmation(message, "unmute", target):
            return
        success = await unmute_user(
            bot, db_session, message.chat.id, target.id,
            message.from_user.id if message.from_user else 0,
        )
        if success:
            response = f"✅ {mention_user(target.id, safe_username(target))} has been unmuted."
        else:
            response = (
                "❌ Unmute failed. Check ALEXA's admin status + Restrict Members permission, "
                "and make sure the target is not an admin and is still in this group."
            )
    except Exception as exc:
        logger.exception("Unexpected /unmute handler failure", chat_id=message.chat.id, user_id=target.id, error=str(exc))
        response = "❌ Unmute hit an internal error. Please check the bot logs and permissions."
    try:
        await message.answer(response, parse_mode="HTML")
    except Exception as exc:
        logger.warning("Could not send /unmute result", chat_id=message.chat.id, user_id=target.id, error=str(exc))


@router.message(Command("warn"))
async def cmd_warn(message: Message, bot: Bot, _: callable, db_session: AsyncSession, db_group=None, **kwargs):
    if message.chat.type == "private":
        return
    target, reason = await get_target_user(message, db_session)
    if not target:
        await message.reply(_("provide_user"))
        return

    gs = await db_session.scalar(select(GroupSettings).where(GroupSettings.group_id == message.chat.id))
    max_warns = gs.max_warns if gs else 3
    warn_action = gs.warn_action if gs else "mute"

    count, reached_max = await warn_user(db_session, message.chat.id, target.id, message.from_user.id, reason, max_warns)
    name = mention_user(target.id, safe_username(target))
    await message.reply(
        _("user_warned").format(name=name, count=count, max=max_warns, reason=reason or _("no_reason")),
        parse_mode="HTML",
    )

    if reached_max:
        await message.reply(
            _("max_warns_reached").format(name=mention_user(target.id, safe_username(target)), action=warn_action),
            parse_mode="HTML",
        )
        if warn_action == "ban":
            await ban_user(bot, db_session, message.chat.id, target.id, message.from_user.id, "Max warnings reached")
        elif warn_action == "kick":
            await kick_user(bot, db_session, message.chat.id, target.id, message.from_user.id, "Max warnings reached")
        elif warn_action == "mute":
            await mute_user(bot, db_session, message.chat.id, target.id, message.from_user.id, 3600, "Max warnings reached")


@router.message(Command("unwarn"))
async def cmd_unwarn(message: Message, _: callable, db_session: AsyncSession, **kwargs):
    if message.chat.type == "private":
        return
    target, _ = await get_target_user(message, db_session)
    if not target:
        await message.reply(_("provide_user"))
        return
    success = await unwarn_user(db_session, message.chat.id, target.id)
    if success:
        await message.reply(_("user_unwarned").format(name=mention_user(target.id, safe_username(target))), parse_mode="HTML")
    else:
        await message.reply("No warning found for this member.")


@router.message(Command("warns", "warnings"))
async def cmd_warns(message: Message, _: callable, db_session: AsyncSession, **kwargs):
    if message.chat.type == "private":
        return
    target, _ = await get_target_user(message, db_session)
    if not target:
        if message.reply_to_message:
            target_id = message.reply_to_message.from_user.id
        else:
            target_id = message.from_user.id
        target = await db_session.get(User, target_id)

    if not target:
        return
    warnings = await get_user_warnings(db_session, message.chat.id, target.id)
    text = f"⚠️ <b>Warnings for {mention_user(target.id, safe_username(target))}</b>\n\n"
    if not warnings:
        text += "No warnings."
    else:
        for i, w in enumerate(warnings, 1):
            text += f"{i}. {w.reason or 'No reason'} — {w.created_at.strftime('%Y-%m-%d')}\n"
    await message.reply(text, parse_mode="HTML")


@router.message(Command("note"))
async def cmd_note(message: Message, _: callable, db_session: AsyncSession, **kwargs):
    if message.chat.type == "private":
        return
    if not message.reply_to_message:
        await message.reply("Reply to a user's message to add a note.")
        return
    parts = message.text.split(None, 1)
    if len(parts) < 2:
        await message.reply("Usage: /note <text>")
        return
    note_text = parts[1]
    await add_note(db_session, message.chat.id, message.reply_to_message.from_user.id, message.from_user.id, note_text)
    await message.reply(f"📝 Note added for {mention_user(message.reply_to_message.from_user.id, safe_username(message.reply_to_message.from_user))}", parse_mode="HTML")


@router.callback_query(F.data.startswith("mute_duration:"))
async def apply_mute_duration(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    parts = callback.data.split(":", 2)
    try:
        user_id = int(parts[1]); duration_text = parts[2]
    except (ValueError, IndexError):
        await callback.answer("Invalid mute request.", show_alert=True); return
    from bot.utils.helpers import parse_duration
    from bot.services.moderation_service import mute_user
    seconds = None if duration_text == "forever" else parse_duration(duration_text)
    if duration_text != "forever" and not seconds:
        await callback.answer("Invalid duration.", show_alert=True); return
    ok = await mute_user(callback.bot, db_session, callback.message.chat.id, user_id, callback.from_user.id, seconds, "Selected from moderation menu")
    await callback.answer("Member muted." if ok else "Mute failed; check bot permissions.", show_alert=True)


@router.callback_query(F.data.startswith("ban_duration:"))
async def apply_ban_duration(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    parts = callback.data.split(":", 2)
    try:
        user_id = int(parts[1]); duration_text = parts[2]
    except (ValueError, IndexError):
        await callback.answer("Invalid ban request.", show_alert=True); return
    from datetime import datetime, timedelta, timezone
    from bot.utils.helpers import parse_duration
    seconds = None if duration_text == "forever" else parse_duration(duration_text)
    if duration_text != "forever" and not seconds:
        await callback.answer("Invalid duration.", show_alert=True); return
    until = datetime.now(timezone.utc) + timedelta(seconds=seconds) if seconds else None
    ok = await ban_user(callback.bot, db_session, callback.message.chat.id, user_id, callback.from_user.id, "Selected from moderation menu", until)
    await callback.answer("Member banned." if ok else "Ban failed; check bot permissions.", show_alert=True)


@router.callback_query(F.data.startswith("warn_action:"))
async def apply_warn_action(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    parts = callback.data.split(":", 2)
    try:
        action = parts[1]; user_id = int(parts[2])
    except (ValueError, IndexError):
        await callback.answer("Invalid warning action.", show_alert=True); return
    if action == "mute":
        ok = await mute_user(callback.bot, db_session, callback.message.chat.id, user_id, callback.from_user.id, 3600, "Warning action")
    elif action == "kick":
        ok = await kick_user(callback.bot, db_session, callback.message.chat.id, user_id, callback.from_user.id, "Warning action")
    elif action == "ban":
        ok = await ban_user(callback.bot, db_session, callback.message.chat.id, user_id, callback.from_user.id, "Warning action")
    else:
        await callback.answer("Unknown action.", show_alert=True); return
    await callback.answer("Action applied." if ok else "Action failed; check bot permissions.", show_alert=True)


@router.callback_query(F.data.startswith("ban_confirm:"))
async def apply_ban_confirm(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    try: user_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Invalid user.", show_alert=True); return
    ok = await ban_user(callback.bot, db_session, callback.message.chat.id, user_id, callback.from_user.id, "Confirmed ban")
    await callback.answer("Member banned." if ok else "Ban failed; check bot permissions.", show_alert=True)


@router.callback_query(F.data.in_({"mod:ban", "mod:unban", "mod:kick", "mod:mute", "mod:unmute", "mod:warn", "mod:unwarn", "mod:tban", "mod:tmute"}))
async def cb_mod_command_hint(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    """Turn moderation menu buttons into a target picker instead of a dead-end hint."""
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from bot.database.models import User
    if callback.message.chat.type not in ("group", "supergroup"):
        await callback.answer("Open this menu in the group you want to moderate.", show_alert=True)
        return
    try:
        actor = await callback.bot.get_chat_member(callback.message.chat.id, callback.from_user.id)
        if actor.status not in ("administrator", "creator"):
            await callback.answer("Only group admins can use moderation actions.", show_alert=True)
            return
    except Exception:
        await callback.answer("Could not verify your admin permissions.", show_alert=True)
        return

    action = callback.data.split(":", 1)[1]
    query = select(GroupMember, User).join(User, User.id == GroupMember.user_id).where(
        GroupMember.group_id == callback.message.chat.id
    )
    if action in ("unmute", "tmute"):
        if action == "unmute":
            query = query.where(GroupMember.is_muted.is_(True))
    elif action in ("unban", "tban"):
        if action == "unban":
            query = query.where(GroupMember.is_banned.is_(True))
    query = query.order_by(GroupMember.last_activity.desc()).limit(25)
    rows = (await db_session.execute(query)).all()
    if not rows:
        message = "No tracked muted members found." if action == "unmute" else "No tracked banned members found." if action == "unban" else "No tracked members yet. Use the command by replying to a member's message, or try again after members have chatted."
        await callback.answer(message, show_alert=True)
        return
    kb = InlineKeyboardBuilder()
    for member, user in rows:
        name = (user.first_name or user.username or str(user.id)).replace("\n", " ")[:30]
        kb.button(text=f"{name} · {user.id}", callback_data=f"mod:target:{action}:{user.id}")
    kb.button(text="◀️ Back", callback_data="mod:menu")
    kb.adjust(1)
    try:
        await callback.message.edit_text(f"Select a member to {action}:", reply_markup=kb.as_markup())
    except Exception:
        await callback.message.answer(f"Select a member to {action}:", reply_markup=kb.as_markup())
    await callback.answer()


@router.callback_query(F.data == "mod:history")
async def cb_history_info(callback: CallbackQuery, **kwargs):
    await callback.answer("Use /history by replying to a member's message, or /history <user ID>.", show_alert=True)


@router.callback_query(F.data == "mod:notes")
async def cb_notes_info(callback: CallbackQuery, **kwargs):
    await callback.answer("To add a note, reply to a member's message with /note <text>. Use /history to review moderation actions.", show_alert=True)


@router.callback_query(F.data == "mod:roles")
async def cb_roles_info(callback: CallbackQuery, **kwargs):
    await callback.answer("Reply to a member with /setrole <label>. Use /role to view it or /clearrole to remove it.", show_alert=True)


@router.callback_query(F.data == "mod:strike")
async def cb_strike_info(callback: CallbackQuery, **kwargs):
    await callback.answer("Use /warn to add a strike and /unwarn to remove the latest warning. Max-warning actions are configured in group settings.", show_alert=True)


@router.callback_query(F.data.startswith("mod:target:"))
async def cb_mod_target(callback: CallbackQuery, db_session: AsyncSession, **kwargs):
    from bot.keyboards.moderation import ban_duration_kb
    try:
        _, _, action, raw_id = callback.data.split(":", 3)
        user_id = int(raw_id)
    except (ValueError, IndexError):
        await callback.answer("Invalid member selection.", show_alert=True)
        return
    if callback.message.chat.type not in ("group", "supergroup"):
        await callback.answer("Group only.", show_alert=True)
        return
    try:
        actor = await callback.bot.get_chat_member(callback.message.chat.id, callback.from_user.id)
        if actor.status not in ("administrator", "creator"):
            await callback.answer("Only group admins can use moderation actions.", show_alert=True)
            return
    except Exception:
        await callback.answer("Could not verify your admin permissions.", show_alert=True)
        return

    group_id = callback.message.chat.id
    if action in ("mute", "tmute"):
        await callback.message.edit_text("Choose mute duration:", reply_markup=mute_duration_kb(None, user_id))
        await callback.answer()
        return
    if action in ("ban", "tban"):
        await callback.message.edit_text("Choose ban duration:", reply_markup=ban_duration_kb(None, user_id))
        await callback.answer()
        return
    if action == "unmute":
        ok = await unmute_user(callback.bot, db_session, group_id, user_id, callback.from_user.id)
        message = "✅ Member unmuted." if ok else "❌ Unmute failed. Check ALEXA's Restrict Members permission and confirm the member is still in the group."
    elif action == "unban":
        ok = await unban_user(callback.bot, db_session, group_id, user_id, callback.from_user.id)
        message = "✅ Member unbanned." if ok else "❌ Unban failed. Check ALEXA's Ban Users permission."
    elif action == "kick":
        ok = await kick_user(callback.bot, db_session, group_id, user_id, callback.from_user.id, "Selected from moderation menu")
        message = "✅ Member kicked." if ok else "❌ Kick failed. Check ALEXA's Ban Users permission."
    elif action == "unwarn":
        ok = await unwarn_user(db_session, group_id, user_id)
        message = "✅ Latest warning removed." if ok else "No warning found for this member."
    elif action == "warn":
        count, reached = await warn_user(db_session, group_id, user_id, callback.from_user.id, "Selected from moderation menu")
        message = f"⚠️ Warning recorded ({count})."
        if reached:
            gs = await db_session.scalar(select(GroupSettings).where(GroupSettings.group_id == group_id))
            warn_action = gs.warn_action if gs else "mute"
            if warn_action == "mute":
                await mute_user(callback.bot, db_session, group_id, user_id, callback.from_user.id, 3600, "Warning limit reached")
            elif warn_action == "kick":
                await kick_user(callback.bot, db_session, group_id, user_id, callback.from_user.id, "Warning limit reached")
            elif warn_action == "ban":
                await ban_user(callback.bot, db_session, group_id, user_id, callback.from_user.id, "Warning limit reached")
    else:
        await callback.answer("Unknown moderation action.", show_alert=True)
        return
    try:
        await callback.message.edit_text(message, reply_markup=back_button_kb("mod:menu"))
    except Exception:
        await callback.answer(message, show_alert=True)
        return
    await callback.answer()


@router.message(Command("setrole"))
async def cmd_setrole(message: Message, _: callable, db_session: AsyncSession, **kwargs):
    if message.chat.type == "private":
        await message.reply("Groups only.")
        return
    if not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply("Reply to a member and use /setrole <role name>.")
        return
    parts = (message.text or "").split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        await message.reply("Usage: reply to a member with /setrole <role name>.")
        return
    target_tg = message.reply_to_message.from_user
    target = await db_session.get(User, target_tg.id)
    if not target:
        target = await _insert_or_get(
            db_session,
            User(id=target_tg.id, telegram_id=target_tg.id, username=target_tg.username, first_name=target_tg.first_name or "User", last_name=target_tg.last_name, is_bot=target_tg.is_bot),
            User, User.id == target_tg.id,
        )
    member = await db_session.scalar(select(GroupMember).where(GroupMember.group_id == message.chat.id, GroupMember.user_id == target_tg.id))
    if not member:
        member = await _insert_or_get(
            db_session, GroupMember(group_id=message.chat.id, user_id=target_tg.id),
            GroupMember, GroupMember.group_id == message.chat.id, GroupMember.user_id == target_tg.id,
        )
    member.custom_role = parts[1].strip()[:64]
    await db_session.flush()
    await message.reply(f"✅ Custom label set for {safe_username(target)}: <b>{escape(member.custom_role)}</b>", parse_mode="HTML")


@router.message(Command("clearrole"))
async def cmd_clearrole(message: Message, _: callable, db_session: AsyncSession, **kwargs):
    if message.chat.type == "private" or not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply("Reply to a member in a group and use /clearrole.")
        return
    target_id = message.reply_to_message.from_user.id
    member = await db_session.scalar(select(GroupMember).where(GroupMember.group_id == message.chat.id, GroupMember.user_id == target_id))
    if not member or not member.custom_role:
        await message.reply("This member has no custom label.")
        return
    member.custom_role = None
    await db_session.flush()
    await message.reply("✅ Custom label removed.")


@router.message(Command("role"))
async def cmd_role(message: Message, _: callable, db_session: AsyncSession, **kwargs):
    if message.chat.type == "private" or not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply("Reply to a member in a group and use /role.")
        return
    target_id = message.reply_to_message.from_user.id
    member = await db_session.scalar(select(GroupMember).where(GroupMember.group_id == message.chat.id, GroupMember.user_id == target_id))
    role = member.custom_role if member and member.custom_role else "No custom label"
    await message.reply(f"Custom label: <b>{escape(role)}</b>", parse_mode="HTML")


@router.message(Command("resetwarn", "resetwarns"))
async def cmd_resetwarns(message: Message, _: callable, db_session: AsyncSession, **kwargs):
    if message.chat.type == "private":
        await message.reply("Groups only."); return
    target, _reason = await get_target_user(message, db_session)
    if not target:
        await message.reply("Reply to a member or use /resetwarn <user ID>."); return
    try:
        # Clear both the warning records and the cached counter for this group/member.
        await db_session.execute(
            delete(Warning).where(
                Warning.group_id == message.chat.id,
                Warning.user_id == target.id,
            )
        )
        member = await db_session.scalar(
            select(GroupMember).where(
                GroupMember.group_id == message.chat.id,
                GroupMember.user_id == target.id,
            )
        )
        if member is not None:
            member.warn_count = 0
        await db_session.commit()
    except Exception as exc:
        await db_session.rollback()
        logger.exception("Failed to reset warnings", group_id=message.chat.id, user_id=target.id, error=str(exc))
        await message.reply("❌ Could not reset warnings. Please check the database logs.")
        return
    await message.reply(f"✅ All warnings reset for {escape(safe_username(target))}.", parse_mode="HTML")


@router.message(Command("promote"))
async def cmd_promote(message: Message, bot: Bot, db_session: AsyncSession, **kwargs):
    if message.chat.type == "private":
        await message.reply("Groups only."); return
    target, _ = await get_target_user(message, db_session)
    if not target:
        await message.reply("Reply to a member or use /promote <user ID>."); return
    try:
        if await _queue_anonymous_confirmation(message, "promote", target):
            return
        bot_identity = await bot.get_me()
        bot_member = await bot.get_chat_member(message.chat.id, bot_identity.id)
        if bot_member.status != "administrator" or not getattr(bot_member, "can_promote_members", False):
            await message.reply("❌ Alexa needs to be a group admin with the 'Add New Admins' permission to promote members.")
            return
        target_member = await bot.get_chat_member(message.chat.id, target.id)
        if target_member.status in ("administrator", "creator"):
            await message.reply("ℹ️ This member is already an admin. Use /demote first if you need to change their role.")
            return
        await bot.promote_chat_member(
            chat_id=message.chat.id,
            user_id=target.id,
            can_manage_chat=True,
            can_delete_messages=True,
            can_manage_video_chats=True,
            can_restrict_members=True,
            can_promote_members=False,
            can_change_info=False,
            can_invite_users=True,
            can_pin_messages=True,
            can_post_messages=False,
            can_edit_messages=False,
            can_manage_topics=True,
        )
        verified = await bot.get_chat_member(message.chat.id, target.id)
        if verified.status != "administrator":
            await message.reply("❌ Telegram did not apply the promotion. Check Alexa's admin rights and try again.")
            return
        await message.reply(f"✅ Promoted {escape(safe_username(target))} with moderation permissions.", parse_mode="HTML")
    except Exception as exc:
        logger.exception("Promotion failed", group_id=message.chat.id, user_id=target.id, error=str(exc))
        await message.reply(f"❌ Promotion failed: {escape(str(exc)[:220])}", parse_mode="HTML")


@router.message(Command("demote"))
async def cmd_demote(message: Message, bot: Bot, db_session: AsyncSession, **kwargs):
    if message.chat.type == "private":
        await message.reply("Groups only."); return
    target, _ = await get_target_user(message, db_session)
    if not target:
        await message.reply("Reply to an admin or use /demote <user ID>."); return
    try:
        if await _queue_anonymous_confirmation(message, "demote", target):
            return
        await bot.promote_chat_member(message.chat.id, target.id, can_manage_chat=False, can_delete_messages=False, can_manage_video_chats=False, can_restrict_members=False, can_promote_members=False, can_change_info=False, can_invite_users=False, can_pin_messages=False, can_post_messages=False, can_edit_messages=False, can_manage_topics=False)
        await message.reply(f"✅ Demoted {escape(safe_username(target))}.", parse_mode="HTML")
    except Exception as exc:
        await message.reply(f"❌ Demotion failed. Check the bot's admin rights. ({escape(str(exc)[:180])})", parse_mode="HTML")


@router.message(Command("del"))
async def cmd_delete_message(message: Message, bot: Bot, **kwargs):
    if message.chat.type == "private" or not message.reply_to_message:
        await message.reply("Reply to the message you want to delete with /del."); return
    from aiogram.exceptions import TelegramBadRequest

    try:
        await bot.delete_message(message.chat.id, message.reply_to_message.message_id)
    except TelegramBadRequest as exc:
        # Another moderator or an auto-delete rule may already have removed it.
        if "message to delete not found" not in str(exc).lower():
            await message.answer(
                f"Delete failed. Check bot admin/delete permissions. ({escape(str(exc)[:150])})",
                parse_mode="HTML",
            )
            return
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except TelegramBadRequest as exc:
        # The command may already have been removed by another cleanup task.
        if "message to delete not found" not in str(exc).lower():
            logger.warning("Could not delete /del command", chat_id=message.chat.id, error=str(exc))


@router.message(Command("purg"))
async def cmd_purg(message: Message, bot: Bot, **kwargs):
    if message.chat.type not in ("group", "supergroup"):
        return
    if not message.reply_to_message:
        await message.reply("🧹 Reply to the first message you want to delete with /purg.")
        return
    start_id = message.reply_to_message.message_id
    end_id = message.message_id
    if end_id < start_id or end_id - start_id + 1 > 1000:
        await message.reply("Purge range is too large. Select a range of up to 1000 message IDs.")
        return
    try:
        me = await bot.get_chat_member(message.chat.id, bot.id)
        status = str(getattr(me.status, "value", me.status))
        if status not in {"administrator", "creator"} or (status == "administrator" and not getattr(me, "can_delete_messages", False)):
            await message.reply("ALEXA needs admin + Delete Messages permission to purge.")
            return
    except Exception:
        await message.reply("Could not verify ALEXA's delete-message permission.")
        return
    ids = list(range(start_id, end_id + 1))
    deleted = failed = 0
    for offset in range(0, len(ids), 100):
        batch = ids[offset:offset + 100]
        try:
            await bot.delete_messages(chat_id=message.chat.id, message_ids=batch)
            deleted += len(batch)
        except Exception:
            for message_id in batch:
                try:
                    await bot.delete_message(chat_id=message.chat.id, message_id=message_id)
                    deleted += 1
                except Exception:
                    failed += 1
    await message.answer(
        f"🧹 <b>Purge finished</b>\\nDeleted: <b>{deleted}</b>\\n"
        f"Could not delete: <b>{failed}</b>\\n"
        "Telegram may not allow deleting messages older than 48 hours.",
        parse_mode="HTML",
    )


@router.message(Command("pin"))
async def cmd_pin(message: Message, bot: Bot, **kwargs):
    if message.chat.type == "private" or not message.reply_to_message:
        await message.reply("Reply to a message with /pin."); return
    try:
        await bot.pin_chat_message(message.chat.id, message.reply_to_message.message_id, disable_notification=True)
        await message.reply("📌 Message pinned.")
    except Exception as exc:
        await message.reply(f"Pin failed. Check bot permissions. ({escape(str(exc)[:150])})", parse_mode="HTML")


@router.message(Command("unpin"))
async def cmd_unpin(message: Message, bot: Bot, **kwargs):
    if message.chat.type == "private":
        await message.reply("Groups only."); return
    try:
        if message.reply_to_message:
            await bot.unpin_chat_message(message.chat.id, message.reply_to_message.message_id)
        else:
            await bot.unpin_chat_message(message.chat.id)
        await message.reply("📌 Message unpinned.")
    except Exception as exc:
        await message.reply(f"Unpin failed. Check bot permissions. ({escape(str(exc)[:150])})", parse_mode="HTML")


@router.message(Command("history"))
async def cmd_history(message: Message, _: callable, db_session: AsyncSession, **kwargs):
    if message.chat.type == "private":
        return
    target, _ = await get_target_user(message, db_session)
    if not target:
        await message.reply(_("provide_user"))
        return

    history = await get_user_history(db_session, message.chat.id, target.id)
    member = history["member"]
    logs = history["logs"]
    warnings = history["warnings"]

    text = _("user_history_title").format(name=safe_username(target)) + "\n\n"
    text += _("history_warnings").format(count=len(warnings)) + "\n"
    if member:
        text += _("history_messages").format(count=member.message_count or 0) + "\n"
        if member.joined_at:
            text += _("history_joined").format(date=member.joined_at.strftime("%Y-%m-%d")) + "\n"

    ban_count = sum(1 for l in logs if l.action == "ban")
    mute_count = sum(1 for l in logs if l.action == "mute")
    kick_count = sum(1 for l in logs if l.action == "kick")
    text += _("history_bans").format(count=ban_count) + "\n"
    text += _("history_mutes").format(count=mute_count) + "\n"
    text += _("history_kicks").format(count=kick_count) + "\n"

    await message.reply(text, parse_mode="HTML", reply_markup=back_button_kb(_, "mod:menu"))
