import asyncio
from typing import Any, Awaitable, Callable, Dict
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, Message, CallbackQuery, Update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from bot.database.models import User, Wallet, Group, GroupMember, GroupMemberJoin, SecuritySettings, GroupDisabledCommand, InboxMessage, GroupInboxMessage
import structlog

logger = structlog.get_logger()

async def _save_private_inbox_with_busy_retry(values: Dict[str, Any]) -> None:
    """Persist a private inbox row in a fresh transaction with redelivery checking."""
    from bot.database.connection import async_session_maker

    for attempt in range(6):
        try:
            async with async_session_maker() as inbox_session:
                existing = await inbox_session.scalar(select(InboxMessage.id).where(
                    InboxMessage.user_id == values["user_id"],
                    InboxMessage.telegram_message_id == values["telegram_message_id"],
                ))
                if not existing:
                    inbox_session.add(InboxMessage(**values))
                    await inbox_session.commit()
            return
        except OperationalError as exc:
            if "database is locked" not in str(exc).lower() or attempt == 5:
                raise
            await asyncio.sleep(min(0.1 * (2 ** attempt), 1.0))


async def _save_group_inbox_with_busy_retry(values: Dict[str, Any]) -> None:
    """Insert a group inbox row in a fresh transaction, deduplicating redeliveries."""
    from bot.database.connection import async_session_maker

    for attempt in range(6):
        try:
            async with async_session_maker() as inbox_session:
                dialect = inbox_session.get_bind().dialect.name
                if dialect == "sqlite":
                    from sqlalchemy.dialects.sqlite import insert
                    statement = insert(GroupInboxMessage).values(**values).on_conflict_do_nothing(
                        index_elements=[GroupInboxMessage.chat_id, GroupInboxMessage.telegram_message_id]
                    )
                    await inbox_session.execute(statement)
                elif dialect == "postgresql":
                    from sqlalchemy.dialects.postgresql import insert
                    statement = insert(GroupInboxMessage).values(**values).on_conflict_do_nothing(
                        index_elements=[GroupInboxMessage.chat_id, GroupInboxMessage.telegram_message_id]
                    )
                    await inbox_session.execute(statement)
                else:
                    existing = await inbox_session.scalar(select(GroupInboxMessage.id).where(
                        GroupInboxMessage.chat_id == values["chat_id"],
                        GroupInboxMessage.telegram_message_id == values["telegram_message_id"],
                    ))
                    if not existing:
                        inbox_session.add(GroupInboxMessage(**values))
                await inbox_session.commit()
            return
        except OperationalError as exc:
            if "database is locked" not in str(exc).lower() or attempt == 5:
                raise
            await asyncio.sleep(min(0.1 * (2 ** attempt), 1.0))
        except IntegrityError:
            # A simultaneous redelivery may have inserted the same unique key.
            return


def _owner_inbox_preview(message: Message) -> str:
    """Store a compact media reference without changing the database schema."""
    import json
    media_fields = (
        ("photo", message.photo[-1] if message.photo else None),
        ("video", message.video), ("animation", message.animation),
        ("document", message.document), ("audio", message.audio),
        ("voice", message.voice), ("video_note", message.video_note),
        ("sticker", message.sticker),
    )
    for kind, item in media_fields:
        if item:
            return "__ALEXA_MEDIA__" + json.dumps({
                "kind": kind, "file_id": item.file_id,
                "mime_type": getattr(item, "mime_type", None),
                "caption": (message.caption or "")[:500],
            }, separators=(",", ":"))
    return (message.text or message.caption or f"[{message.content_type}]")[:1000]


# SQLite has a single-writer model and this deployment uses a deliberately
# small 3+2 SQLAlchemy pool. Bound concurrent update handlers so bursts cannot
# occupy every connection while handlers await AI/Telegram network operations.
_SQLITE_UPDATE_SEMAPHORE = asyncio.Semaphore(3)


class DatabaseMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        from bot.config import settings

        if str(settings.DATABASE_URL).startswith("sqlite+"):
            async with _SQLITE_UPDATE_SEMAPHORE:
                return await self._process(handler, event, data)
        return await self._process(handler, event, data)

    async def _process(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        # Maintenance mode blocks ordinary users but always leaves the owner
        # able to operate the panel and turn maintenance back off.
        try:
            from bot.handlers.owner import get_maintenance_mode, is_owner
            from aiogram.types import Message, CallbackQuery
            actor = data.get("event_from_user")
            if get_maintenance_mode() and actor and not is_owner(actor.id):
                if isinstance(event, Update):
                    if event.callback_query:
                        await event.callback_query.answer("ALEXA is temporarily under maintenance.", show_alert=True)
                    elif event.message:
                        await event.message.answer("🛠 ALEXA is temporarily under maintenance. Please try again later.")
                elif isinstance(event, CallbackQuery):
                    await event.answer("ALEXA is temporarily under maintenance.", show_alert=True)
                elif isinstance(event, Message):
                    await event.answer("🛠 ALEXA is temporarily under maintenance. Please try again later.")
                return None
        except Exception as maintenance_error:
            logger.warning("Maintenance gate failed open", error=str(maintenance_error))

        from bot.database.connection import async_session_maker
        _db_ready = False
        _mission_event_type = None
        _mission_user_id = None
        _pending_group_inbox = None
        _pending_private_inbox = None
        try:
            async with async_session_maker() as session:
                data["db_session"] = session

                user = data.get("event_from_user")
                if user and not user.is_bot:
                    try:
                        db_user = await self._get_or_create_user(session, user)
                        data["db_user"] = db_user
                        # Any private message/callback proves the user has opened the bot DM.
                        private_interaction = False
                        if isinstance(event, Update):
                            private_interaction = bool(
                                (event.message and event.message.chat.type == "private")
                                or (event.callback_query and event.callback_query.message and event.callback_query.message.chat.type == "private")
                            )
                        elif isinstance(event, Message):
                            private_interaction = event.chat.type == "private"
                        elif isinstance(event, CallbackQuery) and event.message:
                            private_interaction = event.message.chat.type == "private"
                        if private_interaction:
                            db_user.dm_started = True
                        if isinstance(event, Update):
                            if event.message and event.message.text:
                                raw = event.message.text.strip()
                                if raw.startswith("/"):
                                    command = raw.split(None, 1)[0].split("@", 1)[0].lower().lstrip("/")
                                    game_commands = {"dice", "rps", "quiz", "wheel", "roulette", "cards", "card", "mines", "bomb", "treasure", "numwar", "bluff", "hack", "kill", "rob"}
                                    if command in game_commands:
                                        _mission_event_type = "games"
                                elif raw:
                                    _mission_event_type = "messages"
                            elif event.callback_query:
                                callback_data = event.callback_query.data or ""
                                game_callbacks = ("game:treasure", "game:wheel", "game:cards", "game:numwar", "game:mines", "dice:daily", "rps:play:", "roulette:", "quiz_ans:")
                                if any(callback_data.startswith(prefix) for prefix in game_callbacks):
                                    _mission_event_type = "games"
                            _mission_user_id = db_user.id
                    except Exception as e:
                        # A failed flush (especially SQLite SQLITE_BUSY) leaves the
                        # AsyncSession unusable until rollback. Do not let later group,
                        # inbox, or handler queries inherit PendingRollbackError.
                        try:
                            await session.rollback()
                        except Exception:
                            pass
                        logger.warning("Could not get/create user or track mission progress", error=str(e))
                        data["db_user"] = None

                chat = None
                if isinstance(event, Update):
                    if event.message:
                        chat = event.message.chat
                    elif event.callback_query and event.callback_query.message:
                        chat = event.callback_query.message.chat
                    elif event.chat_member:
                        chat = event.chat_member.chat
                    elif event.my_chat_member:
                        chat = event.my_chat_member.chat
                elif isinstance(event, Message):
                    chat = event.chat
                elif isinstance(event, CallbackQuery) and event.message:
                    chat = event.message.chat

                if chat and chat.type in ("group", "supergroup"):
                    try:
                        db_group = await self._get_or_create_group(session, chat)
                        data["db_group"] = db_group

                        # Telegram emits migration service messages on the old and
                        # new chat. Persist the replacement delivery ID immediately,
                        # without changing the internal Group primary key or touching
                        # any group-member/settings records.
                        if isinstance(event, Update) and event.message:
                            migrated_to = getattr(event.message, "migrate_to_chat_id", None)
                            migrated_from = getattr(event.message, "migrate_from_chat_id", None)
                            if migrated_to:
                                db_group.telegram_chat_id = int(migrated_to)
                            elif migrated_from:
                                previous_group = await session.get(Group, int(migrated_from))
                                if previous_group:
                                    previous_group.telegram_chat_id = int(chat.id)
                                    previous_group.title = chat.title or previous_group.title
                                    previous_group.username = chat.username
                                    previous_group.type = chat.type
                                    previous_group.is_active = True

                        # Track the actual target of chat_member updates. This lets
                        # ALEXA remember members who join/leave without needing to
                        # enumerate the entire Telegram member list.
                        if isinstance(event, Update) and event.chat_member:
                            target = event.chat_member.new_chat_member.user
                            if target and not target.is_bot:
                                target_user = await self._get_or_create_user(session, target)
                                target_member = await self._get_or_create_member(
                                    session, chat.id, target.id
                                )
                                target_member.role = event.chat_member.new_chat_member.status

                                # Persist only a verified join transition. A member first
                                # seen in an ordinary message must not get a fabricated
                                # historical join date.
                                old_member = event.chat_member.old_chat_member
                                new_member = event.chat_member.new_chat_member

                                def _is_current_member(chat_member):
                                    status = getattr(chat_member.status, "value", chat_member.status)
                                    if status in ("member", "administrator", "creator"):
                                        return True
                                    return status == "restricted" and bool(getattr(chat_member, "is_member", False))

                                if not _is_current_member(old_member) and _is_current_member(new_member):
                                    join_date = event.chat_member.date
                                    join_row = await session.scalar(select(GroupMemberJoin).where(
                                        GroupMemberJoin.group_id == chat.id,
                                        GroupMemberJoin.user_id == target.id,
                                    ))
                                    if join_row:
                                        join_row.joined_at = join_date
                                    else:
                                        candidate_join = GroupMemberJoin(
                                            group_id=chat.id,
                                            user_id=target.id,
                                            joined_at=join_date,
                                        )
                                        try:
                                            async with session.begin_nested():
                                                session.add(candidate_join)
                                                await session.flush()
                                        except IntegrityError:
                                            join_row = await session.scalar(select(GroupMemberJoin).where(
                                                GroupMemberJoin.group_id == chat.id,
                                                GroupMemberJoin.user_id == target.id,
                                            ))
                                            if join_row:
                                                join_row.joined_at = join_date

                                data["db_member"] = target_member

                        # Any update delivered from a group proves ALEXA is currently
                        # present there. This repairs stale records even when Telegram
                        # delivers callbacks or member updates instead of a message.
                        if isinstance(event, Update) and chat and chat.type in ("group", "supergroup"):
                            db_group.is_active = True

                        # Membership updates carry the authoritative new bot status.
                        if isinstance(event, Update) and event.my_chat_member:
                            raw_status = event.my_chat_member.new_chat_member.status
                            bot_status = getattr(raw_status, "value", raw_status)
                            db_group.is_active = bot_status in ("member", "administrator", "creator")

                        security = await session.scalar(
                            select(SecuritySettings).where(SecuritySettings.group_id == chat.id)
                        )
                        if not security:
                            candidate = SecuritySettings(group_id=chat.id)
                            try:
                                # Avoid committing the entire update transaction
                                # just to initialize per-group settings.
                                async with session.begin_nested():
                                    session.add(candidate)
                                    await session.flush()
                                security = candidate
                            except IntegrityError:
                                security = await session.scalar(
                                    select(SecuritySettings).where(SecuritySettings.group_id == chat.id)
                                )
                                if security is None:
                                    raise
                        data["group_security"] = security

                        if user and not user.is_bot:
                            member = await self._get_or_create_member(session, chat.id, user.id)
                            data["db_member"] = member
                    except Exception as e:
                        try:
                            await session.rollback()
                        except Exception:
                            pass
                        data["db_group"] = None
                        data["group_security"] = None
                        data["db_member"] = None
                        logger.warning("Could not load group data from DB", error=str(e))

                # Stage private inbox metadata. Persist it after the update's
                # bookkeeping commit in a separate short-lived transaction.
                if isinstance(event, Update) and event.message and event.message.chat.type == "private" and user and not user.is_bot:
                    try:
                        from bot.handlers.owner import is_owner
                        if not is_owner(user.id):
                            incoming = event.message
                            _pending_private_inbox = {
                                "user_id": user.id,
                                "telegram_message_id": incoming.message_id,
                                "content_type": str(incoming.content_type),
                                "preview": _owner_inbox_preview(incoming)[:1000],
                                "is_read": False,
                            }
                    except Exception as inbox_stage_error:
                        logger.warning("Could not stage private message for owner inbox", user_id=user.id, error=str(inbox_stage_error))

                # Stage group inbox data only. The insert runs after the
                # middleware bookkeeping commit in its own short-lived session.
                if isinstance(event, Update) and event.message and event.message.chat.type in ("group", "supergroup") and user and not user.is_bot:
                    incoming = event.message
                    sender = incoming.from_user
                    _pending_group_inbox = {
                        "chat_id": incoming.chat.id,
                        "telegram_message_id": incoming.message_id,
                        "sender_id": sender.id if sender else None,
                        "sender_name": ((sender.full_name if sender else None) or "Unknown")[:256],
                        "sender_username": (sender.username[:64] if sender and sender.username else None),
                        "content_type": str(incoming.content_type),
                        "preview": _owner_inbox_preview(incoming)[:1000],
                    }

                # Emergency lockdown must run before command routers, not only in the catch-all handler.
                if isinstance(event, Update) and chat and chat.type in ("group", "supergroup") and data.get("group_security") and data["group_security"].emergency_mode and user and not user.is_bot:
                    try:
                        from bot.handlers.owner import is_owner
                        is_group_admin = is_owner(user.id)
                        if not is_group_admin:
                            member_status = await event.bot.get_chat_member(chat.id, user.id)
                            is_group_admin = member_status.status in ("administrator", "creator")
                        if not is_group_admin:
                            if event.callback_query:
                                await event.callback_query.answer("Emergency lockdown is enabled in this group.", show_alert=True)
                            elif event.message:
                                try: await event.message.delete()
                                except Exception: pass
                            return None
                    except Exception as emergency_error:
                        # Do not silently swallow every group update when Telegram's
                        # membership lookup fails. Log the failure and let normal
                        # command handlers run; the next update will retry the check.
                        logger.error(
                            "Emergency lockdown membership check failed; allowing update to continue",
                            chat_id=chat.id,
                            user_id=user.id,
                            error=str(emergency_error),
                        )

                # Enforce disabled commands before routers can execute their handlers.
                if isinstance(event, Update) and event.message and event.message.text and chat and chat.type in ("group", "supergroup"):
                    raw_text = event.message.text.strip()
                    if raw_text.startswith("/"):
                        command = raw_text.split(None, 1)[0].split("@", 1)[0].lstrip("/").lower()
                        protected = {"enablecmd", "disablecmd", "disabledcmds", "owner", "settings", "security", "help", "start", "cancel"}
                        if command not in protected:
                            disabled = await session.scalar(select(GroupDisabledCommand).where(GroupDisabledCommand.group_id == chat.id, GroupDisabledCommand.command == command))
                            if disabled:
                                try: await event.message.delete()
                                except Exception: pass
                                await session.commit()
                                return None

                # Persist middleware bookkeeping before feature handlers can
                # perform slow Telegram/AI/network calls. This shortens the time
                # SQLite write transactions remain open under concurrent polling.
                await session.commit()
                _db_ready = True
                # Private inbox writes use a fresh transaction so read snapshots
                # cannot block SQLite writer upgrades under concurrent updates.
                if _pending_private_inbox:
                    try:
                        await _save_private_inbox_with_busy_retry(_pending_private_inbox)
                    except Exception as inbox_error:
                        logger.warning(
                            "Could not save private message to owner inbox",
                            user_id=_pending_private_inbox.get("user_id"),
                            error=str(inbox_error),
                        )
                # Group inbox writes use a fresh transaction so a read snapshot
                # from update bookkeeping cannot block the SQLite writer.
                if _pending_group_inbox:
                    try:
                        await _save_group_inbox_with_busy_retry(_pending_group_inbox)
                    except Exception as group_inbox_error:
                        logger.warning(
                            "Could not save group message to owner inbox",
                            chat_id=_pending_group_inbox.get("chat_id"),
                            error=str(group_inbox_error),
                        )
                # Mission progress is written only after the update's bookkeeping
                # transaction has committed. This avoids upgrading an older SQLite
                # read snapshot into a writer while other Telegram updates are active.
                if _mission_event_type and _mission_user_id:
                    try:
                        from bot.services.mission_service import track_progress
                        await track_progress(session, _mission_user_id, _mission_event_type)
                    except Exception as mission_error:
                        logger.warning("Mission progress tracking failed", error=str(mission_error))
                try:
                    result = await handler(event, data)
                    await session.commit()
                    return result
                except Exception:
                    try:
                        await session.rollback()
                    except Exception:
                        pass
                    raise

        except Exception as db_err:
            if _db_ready:
                raise
            logger.error("DB session failed — running handler without DB", error=str(db_err))
            data["db_session"] = None
            data["db_user"] = None
            return await handler(event, data)

    async def _get_or_create_user(self, session: AsyncSession, tg_user) -> User:
        user = await session.get(User, tg_user.id)
        newly_created = user is None
        if user is None:
            candidate = User(
                id=tg_user.id,
                username=tg_user.username,
                first_name=tg_user.first_name or "User",
                last_name=tg_user.last_name,
                is_bot=tg_user.is_bot,
                is_premium=getattr(tg_user, "is_premium", False) or False,
                telegram_id=tg_user.id,
            )
            try:
                # Concurrent Telegram updates can both observe a missing user.
                # Isolate the insert so a duplicate-key race does not poison the
                # update's outer transaction.
                async with session.begin_nested():
                    session.add(candidate)
                    await session.flush()
                user = candidate
            except IntegrityError:
                user = await session.get(User, tg_user.id)
                if user is None:
                    raise

        if newly_created:
            # One-time starter balance; existing users without a wallet are not gifted.
            try:
                async with session.begin_nested():
                    session.add(Wallet(user_id=tg_user.id, balance=200, bank_balance=0))
                    await session.flush()
            except IntegrityError:
                # Another concurrent update may already have initialized this wallet.
                pass

        user.username = tg_user.username
        user.first_name = tg_user.first_name or "User"
        user.last_name = tg_user.last_name
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        last_seen = user.last_seen
        if last_seen is None:
            user.last_seen = now
        else:
            # SQLite may return naive UTC datetimes for timezone columns.
            if last_seen.tzinfo is None:
                last_seen = last_seen.replace(tzinfo=timezone.utc)
            # Activity statistics do not need a database write per update.
            if (now - last_seen).total_seconds() >= 60:
                user.last_seen = now
        return user

    async def _get_or_create_group(self, session: AsyncSession, chat) -> Group:
        group = await session.get(Group, chat.id)
        if not group:
            candidate = Group(
                id=chat.id,
                title=chat.title or "Unknown",
                username=chat.username,
                type=chat.type,
            )
            try:
                async with session.begin_nested():
                    session.add(candidate)
                    await session.flush()
                group = candidate
            except IntegrityError:
                group = await session.get(Group, chat.id)
                if group is None:
                    raise
        group.title = chat.title or group.title
        group.username = chat.username
        return group

    async def _get_or_create_member(
        self, session: AsyncSession, group_id: int, user_id: int
    ) -> GroupMember:
        from sqlalchemy import and_
        member = await session.scalar(
            select(GroupMember).where(
                and_(GroupMember.group_id == group_id, GroupMember.user_id == user_id)
            )
        )
        if not member:
            candidate = GroupMember(group_id=group_id, user_id=user_id)
            try:
                # The unique constraint is the final concurrency guard. If a
                # competing update inserted first, load that existing row.
                async with session.begin_nested():
                    session.add(candidate)
                    await session.flush()
                member = candidate
            except IntegrityError:
                member = await session.scalar(
                    select(GroupMember).where(
                        and_(GroupMember.group_id == group_id, GroupMember.user_id == user_id)
                    )
                )
                if member is None:
                    raise
        return member
