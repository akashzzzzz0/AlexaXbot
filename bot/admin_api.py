import json
import os
import hmac
import hashlib
import time
from pathlib import Path
from urllib.parse import parse_qsl
from datetime import datetime, timedelta, timezone
from aiohttp import web
from sqlalchemy import select, func, and_, or_, desc, cast, String, update
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import User, Group, GroupMember, Wallet, Economy, ActionLog, SecuritySettings, Referral, AffiliateRequest, InboxMessage, GroupInboxMessage, GroupPromotionRequest, GlobalSetting, GroupSettings, WelcomeSettings, GoodbyeSettings

ADMIN_KEY = os.environ.get("ADMIN_KEY", "")

# Lazy accessor — avoids importing async_session_maker at module-load time
# so the bot can start even when DATABASE_URL is not yet available.
def __getattr__(name):
    if name == "async_session_maker":
        from bot.database.connection import async_session_maker as _sm
        return _sm
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def async_session_maker():
    """Return the lazily initialized database session factory."""
    from bot.database.connection import async_session_maker as session_factory
    return session_factory()


def require_admin(handler):
    async def wrapper(request):
        key = request.headers.get("X-Admin-Key", "")
        init_data = request.headers.get("X-Telegram-Init-Data", "")
        owner_session = bool(init_data and _verify_owner_telegram_init_data(init_data))
        admin_session = bool(ADMIN_KEY and hmac.compare_digest(key, ADMIN_KEY))
        if not (owner_session or admin_session):
            return web.json_response({"error": "Unauthorized"}, status=401, headers={"Cache-Control": "no-store"})
        return await handler(request)
    wrapper.__name__ = handler.__name__
    return wrapper


def _user_to_dict(user, wallet=None, economy=None):
    return {
        "id": str(user.id),
        "username": user.username,
        "firstName": user.first_name,
        "lastName": user.last_name,
        "isBanned": user.is_banned,
        "isPremium": user.is_premium,
        "language": user.language,
        "balance": wallet.balance if wallet else None,
        "xp": economy.total_xp if economy else None,
        "level": economy.level if economy else None,
        "createdAt": user.created_at.isoformat() if user.created_at else None,
        "lastSeen": user.last_seen.isoformat() if user.last_seen else None,
    }


def _group_to_dict(group):
    return {
        "id": str(group.id),
        "title": group.title,
        "username": group.username,
        "type": group.type,
        "isActive": group.is_active,
        "memberCount": group.member_count,
        "language": group.language,
        "createdAt": group.created_at.isoformat() if group.created_at else None,
    }


@require_admin
async def stats_handler(request):
    try:
        async with async_session_maker() as session:
            today = datetime.utcnow() - timedelta(hours=24)

            total_users = await session.scalar(select(func.count()).select_from(User))
            active_today = await session.scalar(
                select(func.count()).select_from(User).where(User.last_seen >= today)
            )
            total_groups = await session.scalar(select(func.count()).select_from(Group))
            banned_users = await session.scalar(
                select(func.count()).select_from(User).where(User.is_banned == True)
            )
            total_messages = await session.scalar(
                select(func.sum(GroupMember.message_count)).select_from(GroupMember)
            ) or 0
            economy_total = await session.scalar(
                select(func.sum(Wallet.balance)).select_from(Wallet)
            ) or 0
            games_played = await session.scalar(
                select(func.count()).select_from(ActionLog).where(ActionLog.action.like("game_%"))
            ) or 0

            return web.json_response({
                "totalUsers": total_users or 0,
                "activeToday": active_today or 0,
                "totalGroups": total_groups or 0,
                "totalMessages": int(total_messages),
                "bannedUsers": banned_users or 0,
                "economyTotal": int(economy_total),
                "gamesPlayed": int(games_played),
                "botUptime": None,
            })
    except Exception as e:
        return web.json_response({
            "totalUsers": 0, "activeToday": 0, "totalGroups": 0,
            "totalMessages": 0, "bannedUsers": 0, "economyTotal": 0,
            "gamesPlayed": 0, "botUptime": None,
        })


@require_admin
async def users_handler(request):
    try:
        page = int(request.rel_url.query.get("page", 1))
        limit = min(int(request.rel_url.query.get("limit", 20)), 100)
        search = request.rel_url.query.get("search", "")
        banned_filter = request.rel_url.query.get("banned", "")
        offset = (page - 1) * limit

        async with async_session_maker() as session:
            query = select(User)
            count_query = select(func.count()).select_from(User)

            if search:
                like = f"%{search}%"
                cond = or_(
                    User.username.ilike(like),
                    User.first_name.ilike(like),
                    cast(User.id, String).contains(search),
                )
                query = query.where(cond)
                count_query = count_query.where(cond)

            if banned_filter == "true":
                query = query.where(User.is_banned == True)
                count_query = count_query.where(User.is_banned == True)
            elif banned_filter == "false":
                query = query.where(User.is_banned == False)
                count_query = count_query.where(User.is_banned == False)

            total = await session.scalar(count_query)
            result = await session.execute(
                query.order_by(desc(User.last_seen)).offset(offset).limit(limit)
            )
            users = result.scalars().all()

            user_ids = [u.id for u in users]
            wallets = {}
            economies = {}
            if user_ids:
                w_res = await session.execute(select(Wallet).where(Wallet.user_id.in_(user_ids)))
                for w in w_res.scalars():
                    wallets[w.user_id] = w
                e_res = await session.execute(select(Economy).where(Economy.user_id.in_(user_ids)))
                for e in e_res.scalars():
                    economies[e.user_id] = e

            return web.json_response({
                "users": [_user_to_dict(u, wallets.get(u.id), economies.get(u.id)) for u in users],
                "total": total or 0,
                "page": page,
                "limit": limit,
            })
    except Exception as e:
        return web.json_response({"users": [], "total": 0, "page": 1, "limit": 20})


@require_admin
async def ban_user_handler(request):
    try:
        user_id = int(request.match_info["user_id"])
        body = await request.json()
        reason = body.get("reason", "Admin action")
        async with async_session_maker() as session:
            user = await session.get(User, user_id)
            if not user:
                return web.json_response({"success": False, "message": "User not found"}, status=404)
            user.is_banned = True
            await session.commit()
        return web.json_response({"success": True, "message": f"User {user_id} banned"})
    except Exception as e:
        return web.json_response({"success": False, "message": str(e)}, status=500)


@require_admin
async def unban_user_handler(request):
    try:
        user_id = int(request.match_info["user_id"])
        async with async_session_maker() as session:
            user = await session.get(User, user_id)
            if not user:
                return web.json_response({"success": False, "message": "User not found"}, status=404)
            user.is_banned = False
            await session.commit()
        return web.json_response({"success": True, "message": f"User {user_id} unbanned"})
    except Exception as e:
        return web.json_response({"success": False, "message": str(e)}, status=500)


@require_admin
async def owner_groups_sync_handler(request):
    """Reconcile stored group records with the bot's current Telegram membership."""
    import asyncio
    from aiogram import Bot
    from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
    from bot.config import settings
    from bot.database.connection import async_session_maker

    async with async_session_maker() as session:
        known_groups = (await session.scalars(select(Group).order_by(Group.title.asc()))).all()
        group_refs = [(int(group.id), group.is_active) for group in known_groups]

    if not group_refs:
        return web.json_response({
            "success": True, "knownGroups": 0, "checked": 0,
            "active": 0, "inactive": 0, "unverified": 0,
            "note": "No groups are recorded yet. Telegram sends group records when Alexa receives a membership update or a message in that group.",
        }, headers={"Cache-Control": "no-store"})

    bot = Bot(token=settings.BOT_TOKEN)
    try:
        me = await bot.get_me()
        semaphore = asyncio.Semaphore(6)

        async def verify_group(group_id):
            async with semaphore:
                try:
                    member = await bot.get_chat_member(chat_id=group_id, user_id=me.id)
                    status = str(getattr(member.status, "value", member.status))
                    return group_id, status in {"member", "administrator", "creator"}, status
                except TelegramForbiddenError:
                    return group_id, False, "inaccessible"
                except TelegramBadRequest as exc:
                    message = str(exc).lower()
                    if "chat not found" in message or "user not found" in message or "kicked" in message:
                        return group_id, False, "not_in_group"
                    return group_id, None, "unverified"
                except Exception:
                    return group_id, None, "unverified"

        results = await asyncio.gather(*(verify_group(group_id) for group_id, _ in group_refs))
        async with async_session_maker() as session:
            for group_id, active, _status in results:
                if active is not None:
                    group = await session.get(Group, group_id)
                    if group is not None:
                        group.is_active = active
            await session.commit()

        active_count = sum(1 for _, active, _ in results if active is True)
        inactive_count = sum(1 for _, active, _ in results if active is False)
        unverified_count = sum(1 for _, active, _ in results if active is None)
        return web.json_response({
            "success": True,
            "knownGroups": len(group_refs),
            "checked": len(results) - unverified_count,
            "active": active_count,
            "inactive": inactive_count,
            "unverified": unverified_count,
            "note": "Telegram does not provide bots with a complete list of every chat. Sync verifies only groups Alexa has already recorded from Telegram updates or messages.",
        }, headers={"Cache-Control": "no-store"})
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Owner group membership sync failed")
        return web.json_response({"error": "Could not sync group membership with Telegram."}, status=502)
    finally:
        await bot.session.close()


@require_admin
async def groups_handler(request):
    try:
        from bot.database.connection import async_session_maker
        page = max(1, int(request.rel_url.query.get("page", 1)))
        limit = max(1, min(int(request.rel_url.query.get("limit", 20)), 100))
        search = (request.rel_url.query.get("search", "") or "").strip()
        offset = (page - 1) * limit

        async with async_session_maker() as session:
            include_inactive = request.rel_url.query.get("include_inactive", "").lower() in {"1", "true", "yes"}
            tracked_counts = (
                select(
                    GroupMember.group_id.label("group_id"),
                    func.count(GroupMember.id).label("tracked_member_count"),
                )
                .group_by(GroupMember.group_id)
                .subquery()
            )
            query = (
                select(
                    Group,
                    func.coalesce(tracked_counts.c.tracked_member_count, 0).label("tracked_member_count"),
                )
                .outerjoin(tracked_counts, tracked_counts.c.group_id == Group.id)
            )
            count_query = select(func.count()).select_from(Group)
            if not include_inactive:
                query = query.where(Group.is_active.is_(True))
                count_query = count_query.where(Group.is_active.is_(True))
            if search:
                like = f"%{search}%"
                condition = or_(
                    Group.title.ilike(like),
                    Group.username.ilike(like),
                    cast(Group.id, String).contains(search),
                )
                query = query.where(condition)
                count_query = count_query.where(condition)

            total = await session.scalar(count_query)
            result = await session.execute(
                query.order_by(desc(Group.created_at)).offset(offset).limit(limit)
            )
            group_items = []
            for group, tracked_member_count in result.all():
                item = _group_to_dict(group)
                item["memberCount"] = int(tracked_member_count or 0)
                item["memberCountType"] = "tracked"
                group_items.append(item)
            return web.json_response({
                "groups": group_items, "total": total or 0,
                "page": page, "limit": limit,
            }, headers={"Cache-Control": "no-store"})
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid group list query."}, status=400)
    except Exception as e:
        import structlog
        structlog.get_logger().exception("Owner groups API failed", error=str(e))
        return web.json_response({"error": "Could not load groups from the database."}, status=500)


@require_admin
async def owner_group_links_handler(request):
    """List links already known for active groups without creating new invites."""
    try:
        from bot.database.connection import async_session_maker
        async with async_session_maker() as session:
            groups = (await session.scalars(
                select(Group).where(Group.is_active.is_(True)).order_by(Group.title.asc())
            )).all()
            return web.json_response({
                "groups": [{
                    **_group_to_dict(group),
                    "link": group.invite_link or (
                        f"https://t.me/{group.username.lstrip('@')}" if group.username else None
                    ),
                } for group in groups]
            }, headers={"Cache-Control": "no-store"})
    except Exception:
        import structlog
        structlog.get_logger().exception("Owner group links list failed")
        return web.json_response({"error": "Could not load group links."}, status=500)


@require_admin
async def owner_group_invite_link_handler(request):
    """Return a public/current link or create and persist a private-group invite."""
    bot = None
    try:
        group_id = int(request.match_info["group_id"])
        from bot.database.connection import async_session_maker
        from bot.config import settings
        from aiogram import Bot

        bot = Bot(token=settings.BOT_TOKEN)
        async with async_session_maker() as session:
            group = await session.get(Group, group_id)
            if not group or not group.is_active:
                return web.json_response({"error": "Active group not found."}, status=404)

            chat = await bot.get_chat(group_id)
            link = getattr(chat, "invite_link", None)
            if not link and group.username:
                link = f"https://t.me/{group.username.lstrip('@')}"

            if not link:
                me = await bot.get_me()
                bot_member = await bot.get_chat_member(group_id, me.id)
                status = str(getattr(bot_member.status, "value", bot_member.status))
                if status not in {"administrator", "creator"}:
                    return web.json_response({"error": "Alexa must be a group administrator to create an invite link."}, status=403)
                if status == "administrator" and not getattr(bot_member, "can_invite_users", False):
                    return web.json_response({"error": "Alexa needs Invite Users permission to create an invite link."}, status=403)
                invite = await bot.create_chat_invite_link(
                    chat_id=group_id,
                    name="ALEXA Owner Mini App",
                )
                link = invite.invite_link

            if group.invite_link != link:
                group.invite_link = link
                await session.commit()
            return web.json_response({
                "success": True,
                "groupId": str(group_id),
                "title": group.title,
                "link": link,
            }, headers={"Cache-Control": "no-store"})
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid group ID."}, status=400)
    except Exception:
        import structlog
        structlog.get_logger().exception("Owner group invite link failed")
        return web.json_response({"error": "Could not retrieve or create a link. Check Alexa's Telegram permissions."}, status=502)
    finally:
        if bot is not None:
            await bot.session.close()


@require_admin
async def owner_force_join_handler(request):
    """Expose the existing per-group Force Join setting in the owner Mini App."""
    from bot.database.force_join import ForceJoinSetting

    if request.method == "GET":
        try:
            from bot.database.connection import async_session_maker
            async with async_session_maker() as session:
                groups = (await session.scalars(
                    select(Group).where(Group.is_active.is_(True)).order_by(Group.title.asc())
                )).all()
                group_ids = [group.id for group in groups]
                settings_by_group = {}
                if group_ids:
                    rows = (await session.scalars(
                        select(ForceJoinSetting).where(ForceJoinSetting.group_id.in_(group_ids))
                    )).all()
                    settings_by_group = {row.group_id: row for row in rows}
                return web.json_response({
                    "groups": [{
                        **_group_to_dict(group),
                        "forceJoin": ({
                            "requiredChatId": setting.required_chat_id,
                            "requiredLink": setting.required_link,
                            "enabled": bool(setting.enabled),
                        } if (setting := settings_by_group.get(group.id)) else {
                            "requiredChatId": "",
                            "requiredLink": "",
                            "enabled": False,
                        }),
                    } for group in groups]
                }, headers={"Cache-Control": "no-store"})
        except Exception:
            import structlog
            structlog.get_logger().exception("Owner Force Join list failed")
            return web.json_response({"error": "Could not load Force Join settings."}, status=500)

    bot = None
    try:
        group_id = int(request.match_info["group_id"])
        body = await request.json()
        from bot.database.connection import async_session_maker
        from bot.config import settings
        from aiogram import Bot

        async with async_session_maker() as session:
            group = await session.get(Group, group_id)
            if not group or not group.is_active:
                return web.json_response({"error": "Active protected group not found."}, status=404)
            setting = await session.scalar(
                select(ForceJoinSetting).where(ForceJoinSetting.group_id == group_id)
            )
            target = str(body.get("requiredChatId") or (setting.required_chat_id if setting else "")).strip()
            link = str(body.get("requiredLink") or (setting.required_link if setting else "")).strip()
            enabled = bool(body.get("enabled", setting.enabled if setting else False))
            if not target or not (target.startswith("@") or (target.startswith("-") and target[1:].isdigit())):
                return web.json_response({"error": "Use an @channel username or numeric Telegram chat ID."}, status=400)
            if not (link.startswith("https://t.me/") or link.startswith("http://t.me/")):
                return web.json_response({"error": "Join link must start with https://t.me/ or http://t.me/."}, status=400)

            if enabled:
                bot = Bot(token=settings.BOT_TOKEN)
                me = await bot.get_me()
                required_bot = await bot.get_chat_member(target, me.id)
                required_status = str(getattr(required_bot.status, "value", required_bot.status))
                if required_status not in {"administrator", "creator"}:
                    return web.json_response({"error": "Alexa must be an administrator in the required channel/group."}, status=403)
                protected_bot = await bot.get_chat_member(group_id, me.id)
                protected_status = str(getattr(protected_bot.status, "value", protected_bot.status))
                if protected_status not in {"administrator", "creator"}:
                    return web.json_response({"error": "Alexa must be an administrator in the protected group."}, status=403)
                if protected_status == "administrator" and not getattr(protected_bot, "can_delete_messages", False):
                    return web.json_response({"error": "Give Alexa Delete Messages permission in the protected group."}, status=403)

            if setting is None:
                setting = ForceJoinSetting(
                    group_id=group_id,
                    required_chat_id=target,
                    required_link=link,
                    enabled=enabled,
                )
                session.add(setting)
            else:
                setting.required_chat_id = target
                setting.required_link = link
                setting.enabled = enabled
            await session.commit()
            return web.json_response({
                "success": True,
                "groupId": str(group_id),
                "requiredChatId": target,
                "requiredLink": link,
                "enabled": enabled,
            }, headers={"Cache-Control": "no-store"})
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid protected group ID or request body."}, status=400)
    except Exception:
        import structlog
        structlog.get_logger().exception("Owner Force Join update failed")
        return web.json_response({"error": "Could not update Force Join. Check Alexa's Telegram permissions and the required destination."}, status=502)
    finally:
        if bot is not None:
            await bot.session.close()


@require_admin
async def economy_leaderboard_handler(request):
    try:
        limit = min(int(request.rel_url.query.get("limit", 20)), 100)
        async with async_session_maker() as session:
            result = await session.execute(
                select(User, Wallet, Economy)
                .join(Wallet, Wallet.user_id == User.id)
                .outerjoin(Economy, Economy.user_id == User.id)
                .order_by(desc(Wallet.balance))
                .limit(limit)
            )
            rows = result.all()
            data = []
            for user, wallet, economy in rows:
                data.append({
                    "userId": str(user.id),
                    "username": user.username,
                    "firstName": user.first_name,
                    "balance": wallet.balance if wallet else 0,
                    "level": economy.level if economy else 1,
                    "xp": economy.total_xp if economy else 0,
                })
            return web.json_response(data)
    except Exception as e:
        return web.json_response([])


@require_admin
async def logs_handler(request):
    try:
        page = int(request.rel_url.query.get("page", 1))
        limit = min(int(request.rel_url.query.get("limit", 50)), 200)
        group_id = request.rel_url.query.get("group_id", "")
        action = request.rel_url.query.get("action", "")
        offset = (page - 1) * limit

        async with async_session_maker() as session:
            query = select(ActionLog)
            count_query = select(func.count()).select_from(ActionLog)
            if group_id:
                query = query.where(ActionLog.group_id == int(group_id))
                count_query = count_query.where(ActionLog.group_id == int(group_id))
            if action:
                query = query.where(ActionLog.action == action)
                count_query = count_query.where(ActionLog.action == action)

            total = await session.scalar(count_query)
            result = await session.execute(
                query.order_by(desc(ActionLog.created_at)).offset(offset).limit(limit)
            )
            logs = result.scalars().all()
            log_list = []
            for log in logs:
                details = log.details or {}
                log_list.append({
                    "id": log.id,
                    "action": log.action,
                    "performedBy": str(log.admin_id) if log.admin_id else "system",
                    "targetId": str(log.user_id) if log.user_id else "",
                    "groupId": str(log.group_id) if log.group_id else "",
                    "reason": details.get("reason") if isinstance(details, dict) else None,
                    "details": str(details) if details else None,
                    "createdAt": log.created_at.isoformat() if log.created_at else None,
                })
            return web.json_response({
                "logs": log_list,
                "total": total or 0,
                "page": page,
                "limit": limit,
            })
    except Exception as e:
        return web.json_response({"logs": [], "total": 0, "page": 1, "limit": 50})


@require_admin
async def broadcast_handler(request):
    try:
        body = await request.json()
        message_text = body.get("message", "")
        parse_mode = body.get("parseMode", "HTML")
        if not message_text:
            return web.json_response({"sent": 0, "failed": 0, "total": 0})

        from bot.config import settings
        from aiogram import Bot
        from aiogram.client.default import DefaultBotProperties
        from aiogram.enums import ParseMode as AiogramParseMode

        bot = Bot(
            token=settings.BOT_TOKEN,
            default=DefaultBotProperties(parse_mode=AiogramParseMode.HTML),
        )
        async with async_session_maker() as session:
            result = await session.execute(
                select(Group.id).where(Group.is_active == True)
            )
            group_ids = result.scalars().all()

        sent = 0
        failed = 0
        for gid in group_ids:
            try:
                await bot.send_message(gid, message_text)
                sent += 1
            except Exception:
                failed += 1
        await bot.session.close()
        return web.json_response({"sent": sent, "failed": failed, "total": len(group_ids)})
    except Exception as e:
        return web.json_response({"sent": 0, "failed": 0, "total": 0}, status=500)


@require_admin
async def owner_dm_broadcast_handler(request):
    """Send a plain-text DM only to users who explicitly started the bot."""
    bot = None
    try:
        body = await request.json()
        message_text = str(body.get("message", "")).strip()
        if not message_text or len(message_text) > 4000:
            return web.json_response({"error": "Message must be 1–4000 characters."}, status=400)
        from bot.config import settings
        from aiogram import Bot
        bot = Bot(token=settings.BOT_TOKEN)
        async with async_session_maker() as session:
            result = await session.execute(
                select(User.id).where(User.dm_started.is_(True), User.is_banned.is_(False)).order_by(User.id.asc())
            )
            user_ids = result.scalars().all()
        sent = failed = 0
        for user_id in user_ids:
            try:
                await bot.send_message(chat_id=user_id, text=message_text)
                sent += 1
            except Exception:
                failed += 1
            # Respect Telegram rate limits and avoid flooding the API.
            import asyncio
            await asyncio.sleep(0.05)
        return web.json_response({"sent": sent, "failed": failed, "total": len(user_ids)})
    except Exception:
        return web.json_response({"error": "DM broadcast failed. Check bot connectivity and logs."}, status=500)
    finally:
        if bot is not None:
            await bot.session.close()


@require_admin
async def twa_profile_handler(request):
    try:
        user_id = int(request.rel_url.query.get("userId", 0))
        async with async_session_maker() as session:
            from sqlalchemy import select, func, desc
            user = await session.get(User, user_id)
            if not user:
                return web.json_response({"error": "User not found"}, status=404)
            wallet_res = await session.execute(select(Wallet).where(Wallet.user_id == user_id))
            wallet = wallet_res.scalar_one_or_none()
            econ_res = await session.execute(select(Economy).where(Economy.user_id == user_id))
            economy = econ_res.scalar_one_or_none()
            # Get rank
            rank_res = await session.scalar(
                select(func.count()).select_from(Wallet).where(
                    Wallet.balance > (wallet.balance if wallet else 0)
                )
            )
            rank = (rank_res or 0) + 1
            # Daily/weekly availability
            now = datetime.utcnow()
            daily_avail = True
            weekly_avail = True
            if wallet:
                if wallet.last_daily and (now - wallet.last_daily.replace(tzinfo=None)).total_seconds() < 86400:
                    daily_avail = False
                if wallet.last_weekly and (now - wallet.last_weekly.replace(tzinfo=None)).total_seconds() < 7 * 86400:
                    weekly_avail = False
            return web.json_response({
                "userId": str(user.id),
                "username": user.username,
                "firstName": user.first_name,
                "lastName": user.last_name,
                "balance": wallet.balance if wallet else 0,
                "bankBalance": wallet.bank_balance if wallet else 0,
                "level": economy.level if economy else 1,
                "xp": economy.xp if economy else 0,
                "totalXp": economy.total_xp if economy else 0,
                "rank": rank,
                "isPremium": user.is_premium,
                "isBanned": user.is_banned,
                "language": user.language,
                "dailyAvailable": daily_avail,
                "weeklyAvailable": weekly_avail,
                "streakDays": economy.streak_days if economy else 0,
                "referralCount": economy.referral_count if economy else 0,
                "createdAt": user.created_at.isoformat() if user.created_at else None,
            })
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)


@require_admin
async def twa_leaderboard_handler(request):
    try:
        limit = min(int(request.rel_url.query.get("limit", 20)), 50)
        async with async_session_maker() as session:
            from sqlalchemy import select, desc
            result = await session.execute(
                select(User, Wallet, Economy)
                .join(Wallet, Wallet.user_id == User.id)
                .outerjoin(Economy, Economy.user_id == User.id)
                .order_by(desc(Wallet.balance))
                .limit(limit)
            )
            rows = result.all()
            data = []
            for i, (user, wallet, economy) in enumerate(rows):
                data.append({
                    "rank": i + 1,
                    "userId": str(user.id),
                    "username": user.username,
                    "firstName": user.first_name,
                    "balance": wallet.balance if wallet else 0,
                    "level": economy.level if economy else 1,
                    "xp": economy.total_xp if economy else 0,
                    "isPremium": user.is_premium,
                })
            return web.json_response(data)
    except Exception as e:
        return web.json_response([])


@require_admin
async def twa_claim_handler(request):
    try:
        body = await request.json()
        user_id = int(body.get("userId", 0))
        claim_type = body.get("type", "daily")
        async with async_session_maker() as session:
            wallet_res = await session.execute(select(Wallet).where(Wallet.user_id == user_id))
            wallet = wallet_res.scalar_one_or_none()
            if not wallet:
                return web.json_response({"success": False, "message": "User not found in bot", "amount": 0, "nextAvailableAt": None})
            now = datetime.utcnow()
            from bot.config import settings
            if claim_type == "weekly":
                if wallet.last_weekly and (now - wallet.last_weekly.replace(tzinfo=None)).total_seconds() < 7 * 86400:
                    next_at = (wallet.last_weekly.replace(tzinfo=None) + __import__('datetime').timedelta(days=7)).isoformat()
                    return web.json_response({"success": False, "message": "Weekly reward not available yet", "amount": 0, "nextAvailableAt": next_at})
                amount = settings.WEEKLY_REWARD
                wallet.balance += amount
                wallet.last_weekly = now
            else:
                if wallet.last_daily and (now - wallet.last_daily.replace(tzinfo=None)).total_seconds() < 86400:
                    next_at = (wallet.last_daily.replace(tzinfo=None) + __import__('datetime').timedelta(days=1)).isoformat()
                    return web.json_response({"success": False, "message": "Daily reward not available yet", "amount": 0, "nextAvailableAt": next_at})
                amount = settings.DAILY_REWARD
                wallet.balance += amount
                wallet.last_daily = now
            await session.commit()
            next_at = (now + __import__('datetime').timedelta(days=7 if claim_type == "weekly" else 1)).isoformat()
            return web.json_response({"success": True, "message": f"{'Weekly' if claim_type == 'weekly' else 'Daily'} reward claimed! +{amount} coins", "amount": amount, "nextAvailableAt": next_at})
    except Exception as e:
        return web.json_response({"success": False, "message": str(e), "amount": 0, "nextAvailableAt": None}, status=500)


@require_admin
async def twa_game_stats_handler(request):
    try:
        user_id = int(request.rel_url.query.get("userId", 0))
        async with async_session_maker() as session:
            from bot.database.models import DuelStats, GameStats as GameStatsModel
            try:
                duel_res = await session.execute(select(DuelStats).where(DuelStats.user_id == user_id))
                duel = duel_res.scalar_one_or_none()
                game_res = await session.execute(select(GameStatsModel).where(GameStatsModel.user_id == user_id))
                game = game_res.scalar_one_or_none()
                won = duel.wins if duel else 0
                lost = duel.losses if duel else 0
                total = won + lost
                return web.json_response({
                    "userId": str(user_id),
                    "duelsWon": won,
                    "duelsLost": lost,
                    "gamesPlayed": game.total_games if game else 0,
                    "totalWinnings": duel.total_won if duel else 0,
                    "winRate": round(won / total * 100, 1) if total > 0 else 0,
                })
            except Exception:
                return web.json_response({"userId": str(user_id), "duelsWon": 0, "duelsLost": 0, "gamesPlayed": 0, "totalWinnings": 0, "winRate": 0})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)


def _verify_owner_telegram_init_data(init_data: str) -> bool:
    """Verify Telegram Mini App initData and require the configured bot owner."""
    from bot.config import settings

    token = (settings.BOT_TOKEN or "").strip()
    owner_id = int(settings.effective_owner_id or 0)
    if not token or not owner_id or not init_data or len(init_data) > 8192:
        return False
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
        supplied_hash = pairs.pop("hash", "")
        auth_date = int(pairs.get("auth_date", "0"))
        if not supplied_hash or auth_date <= 0 or time.time() - auth_date > 86400 or auth_date > time.time() + 60:
            return False
        data_check_string = "\n".join(f"{key}={value}" for key, value in sorted(pairs.items()))
        secret_key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        expected_hash = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_hash, supplied_hash):
            return False
        telegram_user = json.loads(pairs.get("user", "{}"))
        return int(telegram_user.get("id", 0)) == owner_id
    except (ValueError, TypeError, json.JSONDecodeError):
        return False


async def owner_app_handler(request):
    """Serve the owner UI shell; all private data remains behind server verification."""
    from bot.config import settings
    if not settings.effective_owner_id or not settings.BOT_TOKEN:
        return web.Response(text="Owner Mini App is not configured.", status=503)
    app_file = Path(__file__).resolve().parent.parent / "web" / "owner" / "index.html"
    if not app_file.is_file():
        return web.Response(text="Owner Mini App files are missing.", status=404)
    return web.FileResponse(app_file, headers={"Cache-Control": "no-store"})


async def owner_overview_handler(request):
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    if not _verify_owner_telegram_init_data(init_data):
        return web.json_response({"error": "Unauthorized"}, status=401, headers={"Cache-Control": "no-store"})
    try:
        # Resolve the lazy database session maker explicitly in this function.
        # Module-level __getattr__ does not resolve unbound global names.
        from bot.database.connection import async_session_maker

        # User.last_seen is timezone-aware in the model; compare using aware UTC.
        today = datetime.now(timezone.utc) - timedelta(hours=24)
        async with async_session_maker() as session:
            total_users = await session.scalar(select(func.count()).select_from(User))
            active_today = await session.scalar(
                select(func.count()).select_from(User).where(User.last_seen >= today)
            )
            total_groups = await session.scalar(select(func.count()).select_from(Group))
            banned_users = await session.scalar(
                select(func.count()).select_from(User).where(User.is_banned.is_(True))
            )
        return web.json_response({
            "totalUsers": int(total_users or 0),
            "activeToday": int(active_today or 0),
            "totalGroups": int(total_groups or 0),
            "bannedUsers": int(banned_users or 0),
        }, headers={"Cache-Control": "no-store"})
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Owner Mini App dashboard query failed")
        return web.json_response({"error": "Dashboard data is temporarily unavailable."}, status=503)




@require_admin
async def owner_security_status(request):
    async with async_session_maker() as session:
        groups = (await session.scalars(select(Group).where(Group.is_active.is_(True)))).all()
        keys = ("anti_spam", "anti_flood", "emergency_mode")
        counts = {key: 0 for key in keys}
        for group in groups:
            row = await session.scalar(select(SecuritySettings).where(SecuritySettings.group_id == group.id))
            if row:
                for key in keys:
                    counts[key] += int(bool(getattr(row, key, False)))
        return web.json_response({"totalGroups": len(groups), "counts": counts})

@require_admin
async def owner_security_update(request):
    body = await request.json()
    key, enabled = body.get("field"), body.get("enabled")
    if key not in {"anti_spam", "anti_flood", "emergency_mode"} or not isinstance(enabled, bool):
        return web.json_response({"error": "Invalid setting"}, status=400)
    async with async_session_maker() as session:
        groups = (await session.scalars(select(Group).where(Group.is_active.is_(True)))).all()
        for group in groups:
            row = await session.scalar(select(SecuritySettings).where(SecuritySettings.group_id == group.id))
            if row is None:
                row = SecuritySettings(group_id=group.id)
                session.add(row)
            setattr(row, key, enabled)
        await session.commit()
    return web.json_response({"success": True, "updatedGroups": len(groups), "field": key, "enabled": enabled})



@require_admin
async def owner_referrals_handler(request):
    # Resolve the lazy database accessor explicitly; module __getattr__ does not
    # populate this module's global namespace for bare-name lookups.
    from bot.database.connection import async_session_maker
    async with async_session_maker() as session:
        total = await session.scalar(select(func.count()).select_from(Referral)) or 0
        rewarded = await session.scalar(select(func.count()).select_from(Referral).where(Referral.reward_given.is_(True))) or 0
        valid_total = await session.scalar(
            select(func.count(Referral.id))
            .join(User, User.id == Referral.referred_id)
            .where(User.is_bot.is_(False), User.dm_started.is_(True))
        ) or 0
        pending = await session.scalar(select(func.count()).select_from(AffiliateRequest).where(AffiliateRequest.status == "pending")) or 0

        # Aggregate by inviter, not only the latest 100 individual referral rows.
        aggregates = (await session.execute(
            select(User, func.count(Referral.id).label("tracked"))
            .join(Referral, Referral.referrer_id == User.id)
            .where(User.is_bot.is_(False))
            .group_by(User.id)
            .order_by(desc(func.count(Referral.id)), User.id.asc())
        )).all()
        referral_users = []
        for inviter, tracked in aggregates:
            valid = await session.scalar(
                select(func.count(Referral.id))
                .join(User, User.id == Referral.referred_id)
                .where(
                    Referral.referrer_id == inviter.id,
                    User.is_bot.is_(False),
                    User.dm_started.is_(True),
                )
            ) or 0
            reserved = await session.scalar(
                select(func.coalesce(func.sum(AffiliateRequest.requested_stars), 0))
                .where(
                    AffiliateRequest.user_id == inviter.id,
                    AffiliateRequest.request_type.in_(("stars", "premium")),
                    AffiliateRequest.status.in_(("pending", "approved", "paid")),
                )
            ) or 0
            earned = int(valid)
            referral_users.append({
                "userId": str(inviter.id),
                "name": inviter.first_name or inviter.username or str(inviter.id),
                "username": inviter.username,
                "tracked": int(tracked),
                "valid": earned,
                "earnedStars": earned,
                "availableStars": max(0, earned - int(reserved)),
            })

        rows = (await session.execute(
            select(Referral, User).join(User, User.id == Referral.referrer_id)
            .order_by(desc(Referral.created_at)).limit(100)
        )).all()
        referrals = [{
            "id": r.id, "referrerId": str(r.referrer_id), "referredId": str(r.referred_id),
            "referrer": u.first_name or u.username or str(u.id),
            "rewardGiven": bool(r.reward_given),
            "createdAt": r.created_at.isoformat() if r.created_at else None
        } for r, u in rows]
        requests = (await session.execute(
            select(AffiliateRequest, User).join(User, User.id == AffiliateRequest.user_id)
            .where(AffiliateRequest.status == "pending").order_by(desc(AffiliateRequest.created_at)).limit(100)
        )).all()
        payouts = [{
            "id": x.id, "userId": str(x.user_id), "name": u.first_name or str(u.id),
            "type": x.request_type, "stars": x.requested_stars, "status": x.status,
            "createdAt": x.created_at.isoformat() if x.created_at else None
        } for x, u in requests]
    return web.json_response({
        "total": int(total), "rewarded": int(rewarded), "valid": int(valid_total),
        "earnedStars": int(valid_total), "pendingRequests": int(pending),
        "referralUsers": referral_users, "referrals": referrals, "requests": payouts,
    }, headers={"Cache-Control": "no-store"})


@require_admin
async def owner_affiliate_request_update(request):
    try:
        request_id = int(request.match_info["request_id"])
        body = await request.json()
        status = body.get("status")
        if status not in {"approved", "rejected"}:
            return web.json_response({"error": "Status must be approved or rejected."}, status=400)
        async with async_session_maker() as session:
            item = await session.get(AffiliateRequest, request_id)
            if not item or item.status != "pending":
                return web.json_response({"error": "Pending request not found."}, status=404)
            item.status = status
            item.admin_reply = "Reviewed in VIP Owner Mini App"
            await session.commit()
        return web.json_response({"success": True, "id": request_id, "status": status})
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid request."}, status=400)


@require_admin
async def owner_system_controls_handler(request):
    """Read and update the existing persistent owner AI and maintenance switches."""
    async with async_session_maker() as session:
        ai_row = await session.get(GlobalSetting, "owner_ai_enabled")
        maintenance_row = await session.get(GlobalSetting, "owner_maintenance_mode")
        return web.json_response({
            "aiEnabled": bool(ai_row and ai_row.value == "1"),
            "maintenanceEnabled": bool(maintenance_row and maintenance_row.value == "1"),
        }, headers={"Cache-Control": "no-store"})


@require_admin
async def owner_system_controls_update_handler(request):
    try:
        body = await request.json()
        field = body.get("field")
        enabled = body.get("enabled")
        if field not in {"ai", "maintenance"} or not isinstance(enabled, bool):
            return web.json_response({"error": "Invalid system control."}, status=400)
        key = "owner_ai_enabled" if field == "ai" else "owner_maintenance_mode"
        async with async_session_maker() as session:
            row = await session.get(GlobalSetting, key)
            if row is None:
                session.add(GlobalSetting(key=key, value="1" if enabled else "0"))
            else:
                row.value = "1" if enabled else "0"
            await session.commit()
        if field == "maintenance":
            # Keep the running bot's existing in-memory gate in sync with its DB setting.
            from bot.handlers import owner as owner_handler
            owner_handler._maintenance_mode = enabled
        return web.json_response({"success": True, "field": field, "enabled": enabled})
    except Exception:
        return web.json_response({"error": "Could not update system control."}, status=500)


@require_admin
async def owner_promotion_requests_handler(request):
    async with async_session_maker() as session:
        rows = (await session.scalars(
            select(GroupPromotionRequest).order_by(desc(GroupPromotionRequest.requested_at)).limit(100)
        )).all()
    return web.json_response({"requests": [{
        "id": x.id, "userId": str(x.user_id), "groupId": str(x.group_id),
        "title": x.group_title, "link": x.group_link, "status": x.status,
        "requestedAt": x.requested_at.isoformat() if x.requested_at else None
    } for x in rows]}, headers={"Cache-Control": "no-store"})


@require_admin
async def owner_promotion_request_update(request):
    try:
        request_id = int(request.match_info["request_id"])
        body = await request.json()
        status = body.get("status")
        if status not in {"approved", "rejected"}:
            return web.json_response({"error": "Status must be approved or rejected."}, status=400)
        async with async_session_maker() as session:
            item = await session.get(GroupPromotionRequest, request_id)
            if not item or item.status != "pending":
                return web.json_response({"error": "Pending request not found."}, status=404)
            item.status = status
            if status == "approved":
                item.approved_at = datetime.utcnow()
            await session.commit()
        return web.json_response({"success": True, "id": request_id, "status": status})
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid request."}, status=400)



def _decode_owner_media(preview):
    if not preview or not preview.startswith("__ALEXA_MEDIA__"):
        return None
    try:
        value = json.loads(preview[len("__ALEXA_MEDIA__"):])
        if not isinstance(value, dict) or not value.get("file_id"):
            return None
        return value
    except (TypeError, ValueError):
        return None


@require_admin
async def owner_inbox_media_handler(request):
    return await _owner_media_response(request, "private")


@require_admin
async def owner_group_media_handler(request):
    return await _owner_media_response(request, "group")


async def _owner_media_response(request, scope):
    bot = None
    try:
        record_id = int(request.match_info["record_id"])
        if scope == "private":
            user_id = int(request.match_info["user_id"])
            async with async_session_maker() as session:
                item = await session.scalar(select(InboxMessage).where(
                    InboxMessage.id == record_id, InboxMessage.user_id == user_id
                ))
                if not item:
                    return web.json_response({"error": "Inbox media not found."}, status=404)
                media = _decode_owner_media(item.preview)
        else:
            group_id = int(request.match_info["group_id"])
            async with async_session_maker() as session:
                group = await session.get(Group, group_id)
                item = await session.scalar(select(GroupInboxMessage).where(
                    GroupInboxMessage.id == record_id, GroupInboxMessage.chat_id == group_id
                ))
                if not group or not group.is_active or not item:
                    return web.json_response({"error": "Group media not found."}, status=404)
                media = _decode_owner_media(item.preview)
        if not media:
            return web.json_response({"error": "This message has no stored media preview."}, status=404)
        from io import BytesIO
        from bot.config import settings
        from aiogram import Bot
        bot = Bot(token=settings.BOT_TOKEN)
        telegram_file = await bot.get_file(media["file_id"])
        if not telegram_file.file_path:
            return web.json_response({"error": "Telegram media is unavailable."}, status=404)
        buffer = BytesIO()
        await bot.download_file(telegram_file.file_path, destination=buffer)
        kind = media.get("kind")
        fallback_types = {"photo": "image/jpeg", "sticker": "image/webp", "video_note": "video/mp4"}
        content_type = media.get("mime_type") or fallback_types.get(kind) or "application/octet-stream"
        return web.Response(
            body=buffer.getvalue(), content_type=content_type,
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
        )
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid media reference."}, status=400)
    except Exception:
        return web.json_response({"error": "Telegram could not retrieve this media."}, status=502)
    finally:
        if bot is not None:
            await bot.session.close()


@require_admin
async def owner_avatar_handler(request):
    bot = None
    try:
        user_id = int(request.match_info["user_id"])
        from io import BytesIO
        from bot.config import settings
        from aiogram import Bot
        bot = Bot(token=settings.BOT_TOKEN)
        photos = await bot.get_user_profile_photos(user_id=user_id, limit=1)
        if not photos.photos or not photos.photos[0]:
            return web.json_response({"error": "No Telegram profile photo is available."}, status=404)
        photo = photos.photos[0][-1]
        telegram_file = await bot.get_file(photo.file_id)
        if not telegram_file.file_path:
            return web.json_response({"error": "Telegram profile photo is unavailable."}, status=404)
        buffer = BytesIO()
        await bot.download_file(telegram_file.file_path, destination=buffer)
        return web.Response(
            body=buffer.getvalue(), content_type="image/jpeg",
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
        )
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid Telegram user ID."}, status=400)
    except Exception:
        return web.json_response({"error": "Telegram profile photo could not be retrieved."}, status=502)
    finally:
        if bot is not None:
            await bot.session.close()


@require_admin
async def owner_inbox_handler(request):
    """List every user known to have opened a private chat with ALEXA."""
    try:
        page = max(1, int(request.rel_url.query.get("page", "1")))
        limit = min(500, max(1, int(request.rel_url.query.get("limit", "200"))))
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid inbox pagination."}, status=400)

    async with async_session_maker() as session:
        # Older installations may have inbox history from before dm_started
        # was tracked. Treat any stored private message as proof of a started DM.
        try:
            started_filter = or_(
                User.dm_started.is_(True),
                User.id.in_(select(InboxMessage.user_id).distinct()),
            )
            total = await session.scalar(
                select(func.count()).select_from(User).where(started_filter)
            ) or 0
            users = (await session.scalars(
                select(User)
                .where(started_filter)
                .order_by(desc(User.last_seen), desc(User.id))
                .offset((page - 1) * limit)
                .limit(limit)
            )).all()
        except Exception as exc:
            # Some older databases may still be missing the dm_started column.
            # Preserve inbox access from the message history while that schema
            # compatibility issue is being repaired.
            message = str(exc).lower()
            if "dm_started" not in message or not any(
                marker in message for marker in ("no such column", "does not exist", "undefined column")
            ):
                raise
            await session.rollback()
            history_users = User.id.in_(select(InboxMessage.user_id).distinct())
            total = await session.scalar(
                select(func.count()).select_from(User).where(history_users)
            ) or 0
            users = (await session.scalars(
                select(User)
                .where(history_users)
                .order_by(desc(User.last_seen), desc(User.id))
                .offset((page - 1) * limit)
                .limit(limit)
            )).all()

        data = []
        for user in users:
            item = await session.scalar(
                select(InboxMessage)
                .where(InboxMessage.user_id == user.id)
                .order_by(desc(InboxMessage.created_at), desc(InboxMessage.id))
                .limit(1)
            )
            unread = await session.scalar(
                select(func.count()).select_from(InboxMessage).where(
                    InboxMessage.user_id == user.id,
                    InboxMessage.is_read.is_(False),
                )
            ) or 0
            media = _decode_owner_media(item.preview) if item else None
            preview = ((media or {}).get("caption") or "[" + item.content_type + "]") if media else (item.preview if item else "No messages yet — start a conversation")
            data.append({
                "userId": str(user.id),
                "name": user.first_name or "User",
                "username": user.username,
                "unread": int(unread),
                "preview": preview,
                "avatarUrl": f"/owner-api/avatar/{user.id}",
                "createdAt": item.created_at.isoformat() if item and item.created_at else (user.last_seen.isoformat() if user.last_seen else None),
            })
    return web.json_response({
        "conversations": data, "total": int(total), "page": page, "limit": limit
    }, headers={"Cache-Control": "no-store"})


@require_admin
async def owner_inbox_messages_handler(request):
    try:
        user_id = int(request.match_info["user_id"])
        before_id = int(request.query.get("before", "0") or 0)
        limit = min(100, max(1, int(request.query.get("limit", "50"))))
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid conversation request."}, status=400)
    async with async_session_maker() as session:
        user = await session.get(User, user_id)
        # Older deployments may have saved inbox messages before dm_started
        # was added. A stored message is also proof that this private chat exists.
        has_history = await session.scalar(
            select(InboxMessage.id).where(InboxMessage.user_id == user_id).limit(1)
        )
        if not user or not (user.dm_started or has_history):
            return web.json_response({"error": "Conversation not found."}, status=404)
        query = select(InboxMessage).where(InboxMessage.user_id == user_id)
        if before_id:
            query = query.where(InboxMessage.id < before_id)
        rows = (await session.scalars(query.order_by(desc(InboxMessage.id)).limit(limit))).all()
        for row in rows:
            row.is_read = True
        await session.commit()
        messages = [{
            "id": item.id, "messageId": str(item.telegram_message_id),
            "text": (item.preview or "[" + item.content_type + "]") if not _decode_owner_media(item.preview) else (_decode_owner_media(item.preview).get("caption") or "[" + item.content_type + "]"),
            "media": bool(_decode_owner_media(item.preview)),
            "mediaUrl": f"/owner-api/inbox/{user_id}/messages/{item.id}/media" if _decode_owner_media(item.preview) else None,
            "contentType": item.content_type,
            "createdAt": item.created_at.isoformat() if item.created_at else None,
            "direction": "outgoing" if item.content_type == "outgoing_text" else "incoming"
        } for item in reversed(rows)]
    return web.json_response({"messages": messages, "hasMore": len(rows) == limit},
                             headers={"Cache-Control": "no-store"})


@require_admin
async def owner_inbox_delete_message_handler(request):
    bot = None
    try:
        user_id = int(request.match_info["user_id"])
        record_id = int(request.match_info["message_id"])
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid message reference."}, status=400)
    async with async_session_maker() as session:
        item = await session.scalar(select(InboxMessage).where(
            InboxMessage.id == record_id, InboxMessage.user_id == user_id
        ))
        if not item:
            return web.json_response({"error": "Message not found in inbox history."}, status=404)
        telegram_message_id = item.telegram_message_id
    try:
        from bot.config import settings
        from aiogram import Bot
        bot = Bot(token=settings.BOT_TOKEN)
        await bot.delete_message(chat_id=user_id, message_id=telegram_message_id)
        async with async_session_maker() as session:
            item = await session.scalar(select(InboxMessage).where(
                InboxMessage.id == record_id, InboxMessage.user_id == user_id
            ))
            if item:
                await session.delete(item)
                await session.commit()
        return web.json_response({"success": True})
    except Exception:
        return web.json_response({"error": "Telegram could not delete this message. It may be too old or unavailable."}, status=502)
    finally:
        if bot is not None:
            await bot.session.close()


@require_admin
async def owner_group_messages_handler(request):
    try:
        group_id = int(request.match_info["group_id"])
        before_id = int(request.query.get("before", "0") or 0)
        limit = min(100, max(1, int(request.query.get("limit", "50"))))
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid group history request."}, status=400)
    async with async_session_maker() as session:
        group = await session.get(Group, group_id)
        if not group or not group.is_active:
            return web.json_response({"error": "Active group not found."}, status=404)
        query = select(GroupInboxMessage).where(GroupInboxMessage.chat_id == group_id)
        sender_id_raw = request.query.get("sender_id")
        if sender_id_raw:
            try:
                query = query.where(GroupInboxMessage.sender_id == int(sender_id_raw))
            except (ValueError, TypeError):
                return web.json_response({"error": "Invalid sender ID."}, status=400)
        if before_id:
            query = query.where(GroupInboxMessage.id < before_id)
        rows = (await session.scalars(query.order_by(desc(GroupInboxMessage.id)).limit(limit))).all()
        messages = [{
            "id": item.id, "messageId": str(item.telegram_message_id),
            "senderId": str(item.sender_id) if item.sender_id else None,
            "senderName": item.sender_name or "Unknown",
            "username": item.sender_username,
            "text": (item.preview or "[" + item.content_type + "]") if not _decode_owner_media(item.preview) else (_decode_owner_media(item.preview).get("caption") or "[" + item.content_type + "]"),
            "media": bool(_decode_owner_media(item.preview)),
            "mediaUrl": f"/owner-api/groups/{group_id}/messages/{item.id}/media" if _decode_owner_media(item.preview) else None,
            "contentType": item.content_type,
            "createdAt": item.created_at.isoformat() if item.created_at else None
        } for item in reversed(rows)]
    return web.json_response({"group": _group_to_dict(group), "messages": messages,
                              "hasMore": len(rows) == limit},
                             headers={"Cache-Control": "no-store"})


@require_admin
async def owner_group_delete_message_handler(request):
    bot = None
    try:
        group_id = int(request.match_info["group_id"])
        record_id = int(request.match_info["message_id"])
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid message reference."}, status=400)
    async with async_session_maker() as session:
        group = await session.get(Group, group_id)
        item = await session.scalar(select(GroupInboxMessage).where(
            GroupInboxMessage.id == record_id, GroupInboxMessage.chat_id == group_id
        ))
        if not group or not group.is_active or not item:
            return web.json_response({"error": "Active group message not found."}, status=404)
        telegram_message_id = item.telegram_message_id
    try:
        from bot.config import settings
        from aiogram import Bot
        bot = Bot(token=settings.BOT_TOKEN)
        me = await bot.get_me()
        member = await bot.get_chat_member(group_id, me.id)
        status = str(getattr(member.status, "value", member.status))
        if status not in ("administrator", "creator") or (status != "creator" and not getattr(member, "can_delete_messages", False)):
            return web.json_response({"error": "ALEXA does not currently have Delete Messages permission."}, status=403)
        await bot.delete_message(chat_id=group_id, message_id=telegram_message_id)
        async with async_session_maker() as session:
            item = await session.scalar(select(GroupInboxMessage).where(
                GroupInboxMessage.id == record_id, GroupInboxMessage.chat_id == group_id
            ))
            if item:
                await session.delete(item)
                await session.commit()
        return web.json_response({"success": True})
    except Exception:
        return web.json_response({"error": "Telegram could not delete this group message."}, status=502)
    finally:
        if bot is not None:
            await bot.session.close()


@require_admin
async def owner_statistics_handler(request):
    async with async_session_maker() as session:
        values = {
            "users": await session.scalar(select(func.count()).select_from(User)) or 0,
            "dmStarters": await session.scalar(select(func.count()).select_from(User).where(User.dm_started.is_(True))) or 0,
            "groups": await session.scalar(select(func.count()).select_from(Group).where(Group.is_active.is_(True))) or 0,
            "memberships": await session.scalar(select(func.count()).select_from(GroupMember)) or 0,
            "referrals": await session.scalar(select(func.count()).select_from(Referral)) or 0,
            "pendingPromotions": await session.scalar(select(func.count()).select_from(GroupPromotionRequest).where(GroupPromotionRequest.status == "pending")) or 0
        }
    return web.json_response(values, headers={"Cache-Control": "no-store"})



@require_admin
async def owner_health_handler(request):
    try:
        async with async_session_maker() as session:
            await session.execute(select(1))
            active_groups = await session.scalar(select(func.count()).select_from(Group).where(Group.is_active.is_(True))) or 0
            dm_users = await session.scalar(select(func.count()).select_from(User).where(User.dm_started.is_(True))) or 0
            pending_reviews = await session.scalar(select(func.count()).select_from(GroupPromotionRequest).where(GroupPromotionRequest.status == "pending")) or 0
        return web.json_response({"process": "running", "database": "connected", "activeGroups": int(active_groups), "dmStarters": int(dm_users), "pendingPromotionRequests": int(pending_reviews)}, headers={"Cache-Control": "no-store"})
    except Exception:
        return web.json_response({"process": "running", "database": "check_failed"}, status=503, headers={"Cache-Control": "no-store"})


@require_admin
async def owner_group_promotion_handler(request):
    """Send a confirmed text promotion to every currently active registered group."""
    bot = None
    try:
        body = await request.json()
        message_text = str(body.get("message", "")).strip()
        if not message_text or len(message_text) > 4000:
            return web.json_response({"error": "Message must be 1–4000 characters."}, status=400)
        if body.get("confirmText") != "SEND TO ALL ACTIVE GROUPS":
            return web.json_response({"error": "Exact confirmation is required: SEND TO ALL ACTIVE GROUPS."}, status=400)

        async with async_session_maker() as session:
            groups = (await session.scalars(
                select(Group).where(Group.is_active.is_(True)).order_by(Group.title.asc())
            )).all()
            targets = [(int(group.id), str(group.title or group.id)) for group in groups]
        if not targets:
            return web.json_response({"error": "No active registered groups are available."}, status=404)

        from bot.config import settings
        from aiogram import Bot
        from aiogram.exceptions import TelegramRetryAfter
        import asyncio
        import structlog
        bot = Bot(token=settings.BOT_TOKEN)
        sent = 0
        failed = []
        for group_id, group_title in targets:
            last_error = None
            delivered = False
            for attempt in range(5):
                try:
                    await bot.send_message(chat_id=group_id, text=message_text)
                    sent += 1
                    delivered = True
                    break
                except TelegramRetryAfter as exc:
                    last_error = exc
                    if attempt < 4:
                        await asyncio.sleep(max(1, int(exc.retry_after)) + 1)
                except Exception as exc:
                    last_error = exc
                    break
            if not delivered:
                failed.append({"groupId": str(group_id), "title": group_title, "reason": str(last_error or "Delivery failed")[:160]})
                structlog.get_logger().warning(
                    "owner_miniapp_group_promotion_failed",
                    group_id=group_id, group_title=group_title, error=str(last_error),
                )
            await asyncio.sleep(0.05)

        return web.json_response({
            "success": True, "total": len(targets), "sent": sent,
            "failed": len(failed), "failures": failed[:20],
            "note": "Text-only Mini App promotion. Use the original Telegram owner workflow for photos, videos and other media.",
        }, headers={"Cache-Control": "no-store"})
    except Exception:
        import structlog
        structlog.get_logger().exception("Owner Mini App group promotion failed")
        return web.json_response({"error": "Group promotion failed. Check Alexa's Telegram connectivity and permissions."}, status=502)
    finally:
        if bot is not None:
            await bot.session.close()


@require_admin
async def owner_group_message_handler(request):
    bot = None
    try:
        body = await request.json()
        message_text = str(body.get("message", "")).strip()
        raw_ids = body.get("groupIds", [])
        if not message_text or len(message_text) > 4000:
            return web.json_response({"error": "Message must be 1–4000 characters."}, status=400)
        if not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > 100:
            return web.json_response({"error": "Select between 1 and 100 groups."}, status=400)
        try:
            group_ids = list(dict.fromkeys(int(value) for value in raw_ids))
        except (ValueError, TypeError):
            return web.json_response({"error": "Invalid group selection."}, status=400)
        async with async_session_maker() as session:
            groups = (await session.scalars(select(Group).where(Group.id.in_(group_ids), Group.is_active.is_(True)))).all()
        if len(groups) != len(group_ids):
            return web.json_response({"error": "One or more selected groups are not active registered groups."}, status=400)
        from bot.config import settings
        from aiogram import Bot
        import asyncio
        bot = Bot(token=settings.BOT_TOKEN)
        sent = failed = 0
        for group in groups:
            try:
                await bot.send_message(chat_id=group.id, text=message_text)
                sent += 1
            except Exception:
                failed += 1
            await asyncio.sleep(0.05)
        return web.json_response({"sent": sent, "failed": failed, "total": len(groups)})
    except Exception:
        return web.json_response({"error": "Group message failed. Check bot connectivity and logs."}, status=500)
    finally:
        if bot is not None:
            await bot.session.close()



@require_admin
async def owner_inbox_reply_handler(request):
    bot = None
    try:
        user_id = int(request.match_info["user_id"])
        body = await request.json()
        message_text = str(body.get("message", "")).strip()
        if not message_text or len(message_text) > 4000:
            return web.json_response({"error": "Reply must be 1–4000 characters."}, status=400)
        async with async_session_maker() as session:
            user = await session.get(User, user_id)
            # Legacy inbox records prove that the user previously opened a DM,
            # even if the newer dm_started flag was never backfilled.
            has_history = await session.scalar(
                select(InboxMessage.id).where(InboxMessage.user_id == user_id).limit(1)
            )
            if not user or not (user.dm_started or has_history) or user.is_banned:
                return web.json_response({"error": "User is not an eligible DM starter."}, status=404)
        from bot.config import settings
        from aiogram import Bot
        bot = Bot(token=settings.BOT_TOKEN)
        sent_message = await bot.send_message(chat_id=user_id, text=message_text)
        # Keep the owner's sent reply in the same conversation timeline.
        async with async_session_maker() as session:
            session.add(InboxMessage(
                user_id=user_id,
                telegram_message_id=sent_message.message_id,
                content_type="outgoing_text",
                preview=message_text[:1000],
                is_read=True,
            ))
            await session.commit()
        return web.json_response({"success": True, "userId": str(user_id), "messageId": sent_message.message_id})
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid user ID."}, status=400)
    except Exception:
        return web.json_response({"error": "Telegram could not deliver the reply."}, status=502)
    finally:
        if bot is not None:
            await bot.session.close()



@require_admin
async def owner_group_avatar_handler(request):
    bot = None
    try:
        group_id = int(request.match_info["group_id"])
        from io import BytesIO
        from bot.config import settings
        from aiogram import Bot
        bot = Bot(token=settings.BOT_TOKEN)
        chat = await bot.get_chat(chat_id=group_id)
        photo = getattr(chat, "photo", None)
        file_id = (photo.big_file_id or photo.small_file_id) if photo else None
        if not file_id:
            return web.json_response({"error": "No Telegram group photo is available."}, status=404)
        telegram_file = await bot.get_file(file_id)
        if not telegram_file.file_path:
            return web.json_response({"error": "Telegram group photo is unavailable."}, status=404)
        buffer = BytesIO()
        await bot.download_file(telegram_file.file_path, destination=buffer)
        return web.Response(body=buffer.getvalue(), content_type="image/jpeg",
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid Telegram group ID."}, status=400)
    except Exception:
        return web.json_response({"error": "Telegram group photo could not be retrieved."}, status=502)
    finally:
        if bot is not None:
            await bot.session.close()


@require_admin
async def owner_group_members_handler(request):
    try:
        group_id = int(request.match_info["group_id"])
        page = max(1, int(request.rel_url.query.get("page", "1")))
        limit = min(100, max(1, int(request.rel_url.query.get("limit", "50"))))
        search = (request.rel_url.query.get("search", "") or "").strip()
        status_filter = (request.rel_url.query.get("status", "all") or "all").strip().lower()
        if status_filter not in {"all", "muted", "banned"}:
            raise ValueError("Invalid member status filter.")
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid group member request."}, status=400)
    async with async_session_maker() as session:
        group = await session.get(Group, group_id)
        if not group or not group.is_active:
            return web.json_response({"error": "Active group not found."}, status=404)
        query = select(GroupMember, User).join(User, User.id == GroupMember.user_id).where(
            GroupMember.group_id == group_id, User.is_bot.is_(False),
            GroupMember.role.notin_(("left", "kicked")))
        count_query = select(func.count()).select_from(GroupMember).join(
            User, User.id == GroupMember.user_id).where(
            GroupMember.group_id == group_id, User.is_bot.is_(False),
            GroupMember.role.notin_(("left", "kicked")))
        if status_filter == "muted":
            query = query.where(GroupMember.is_muted.is_(True))
            count_query = count_query.where(GroupMember.is_muted.is_(True))
        elif status_filter == "banned":
            query = query.where(GroupMember.is_banned.is_(True))
            count_query = count_query.where(GroupMember.is_banned.is_(True))
        if search:
            like = f"%{search}%"
            condition = or_(User.first_name.ilike(like), User.last_name.ilike(like),
                User.username.ilike(like), cast(User.id, String).contains(search))
            query = query.where(condition)
            count_query = count_query.where(condition)
        total = await session.scalar(count_query) or 0
        rows = (await session.execute(query.order_by(
            desc(GroupMember.last_activity), desc(GroupMember.message_count)
        ).offset((page - 1) * limit).limit(limit))).all()
        members = [{
            "id": str(member.user_id),
            "name": " ".join(part for part in (user.first_name, user.last_name) if part).strip() or "Telegram user",
            "username": user.username, "role": member.role or "member",
            "messageCount": int(member.message_count or 0),
            "lastActivity": member.last_activity.isoformat() if member.last_activity else None,
            "isMuted": bool(member.is_muted), "isBanned": bool(member.is_banned),
            "avatarUrl": f"/owner-api/avatar/{member.user_id}",
        } for member, user in rows]
    return web.json_response({
        "group": _group_to_dict(group), "members": members, "total": int(total),
        "page": page, "limit": limit, "source": "tracked",
        "note": "Telegram Bot API does not provide a complete group-member directory. Alexa lists members it has observed through messages, join updates, or moderation activity.",
    }, headers={"Cache-Control": "no-store"})



@require_admin
async def owner_group_activity_handler(request):
    try:
        group_id = int(request.match_info["group_id"])
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid group ID."}, status=400)
    async with async_session_maker() as session:
        group = await session.get(Group, group_id)
        if not group or not group.is_active:
            return web.json_response({"error": "Active group not found."}, status=404)
        member_count = await session.scalar(select(func.count()).select_from(GroupMember).where(GroupMember.group_id == group_id)) or 0
        logs = (await session.scalars(select(ActionLog).where(ActionLog.group_id == group_id).order_by(desc(ActionLog.created_at)).limit(20))).all()
        security = await session.scalar(select(SecuritySettings).where(SecuritySettings.group_id == group_id))
    return web.json_response({
        "group": _group_to_dict(group), "trackedMembers": int(member_count),
        "security": {
            "antiSpam": bool(security.anti_spam) if security else False,
            "antiFlood": bool(security.anti_flood) if security else False,
            "emergencyMode": bool(security.emergency_mode) if security else False
        },
        "logs": [{
            "action": item.action,
            "details": json.dumps(item.details, ensure_ascii=False, default=str) if item.details is not None else "",
            "createdAt": item.created_at.isoformat() if item.created_at else None,
            "userId": str(item.user_id) if item.user_id else None
        } for item in logs]
    }, headers={"Cache-Control": "no-store"})




@require_admin
async def owner_group_security_handler(request):
    """Read or update the exact per-group security and content-lock controls used by /owner."""
    try:
        group_id = int(request.match_info["group_id"])
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid group ID."}, status=400)

    security_fields = {
        "anti_spam", "anti_flood", "anti_raid", "anti_bot",
        "anti_link", "anti_scam", "anti_invite", "anti_advertisement",
        "emergency_mode",
    }
    lock_fields = {
        "lock_text", "lock_links", "lock_photos", "lock_videos", "lock_gifs",
        "lock_audio", "lock_voice", "lock_documents", "lock_polls", "lock_games",
        "lock_bots", "lock_forwards", "lock_contacts", "lock_locations",
        "lock_stickers", "lock_inline", "lock_mentions", "lock_hashtags",
    }
    try:
        from bot.database.connection import async_session_maker
        async with async_session_maker() as session:
            group = await session.get(Group, group_id)
            if not group or not group.is_active:
                return web.json_response({"error": "Active group not found."}, status=404)
            row = await session.scalar(
                select(SecuritySettings).where(SecuritySettings.group_id == group_id)
            )
            if row is None:
                row = SecuritySettings(group_id=group_id)
                session.add(row)
                await session.flush()

            if request.method == "POST":
                body = await request.json()
                field = body.get("field")
                enabled = body.get("enabled")
                if field not in security_fields | lock_fields or not isinstance(enabled, bool):
                    return web.json_response({"error": "Invalid group security setting."}, status=400)
                setattr(row, field, enabled)
                await session.commit()
            values = {field: bool(getattr(row, field, False)) for field in security_fields | lock_fields}
        return web.json_response({
            "group": _group_to_dict(group),
            "security": {field: values[field] for field in sorted(security_fields)},
            "locks": {field: values[field] for field in sorted(lock_fields)},
        }, headers={"Cache-Control": "no-store"})
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Owner per-group security request failed")
        return web.json_response({"error": "Could not load or save this group's security settings."}, status=503)


@require_admin
async def owner_group_permissions_handler(request):
    """Return the bot's current Telegram administrator permissions for one registered group."""
    bot = None
    try:
        group_id = int(request.match_info["group_id"])
        async with async_session_maker() as session:
            group = await session.get(Group, group_id)
            if not group or not group.is_active:
                return web.json_response({"error": "Active group not found."}, status=404)
        from bot.config import settings
        from aiogram import Bot
        bot = Bot(token=settings.BOT_TOKEN)
        me = await bot.get_me()
        member = await bot.get_chat_member(chat_id=group_id, user_id=me.id)
        status = str(getattr(member.status, "value", member.status))
        creator = status == "creator"
        admin = status == "administrator"
        perms = {
            "isAdministrator": admin or creator,
            "canDeleteMessages": creator or bool(getattr(member, "can_delete_messages", False)),
            "canRestrictMembers": creator or bool(getattr(member, "can_restrict_members", False)),
            "canInviteUsers": creator or bool(getattr(member, "can_invite_users", False)),
            "canPinMessages": creator or bool(getattr(member, "can_pin_messages", False)),
            "canPromoteMembers": creator or bool(getattr(member, "can_promote_members", False)),
            "canChangeInfo": creator or bool(getattr(member, "can_change_info", False)),
            "canManageChat": creator or admin,
            "status": status,
        }
        return web.json_response({"groupId": str(group_id), "permissions": perms},
                                 headers={"Cache-Control": "no-store"})
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid group ID."}, status=400)
    except Exception:
        return web.json_response({"error": "Could not read Telegram permissions. Check bot membership and connectivity."}, status=502)
    finally:
        if bot is not None:
            await bot.session.close()


@require_admin
async def owner_group_action_handler(request):
    """Perform a small set of Telegram actions only after checking live bot rights."""
    bot = None
    try:
        group_id = int(request.match_info["group_id"])
        action = request.match_info["action"]
        body = await request.json()
        target_id = int(body.get("userId", 0) or 0)
        message_id = int(body.get("messageId", 0) or 0)
        seconds = min(30 * 24 * 60 * 60, max(60, int(body.get("seconds", 3600) or 3600)))
        if action not in ("mute", "unmute", "ban", "unban", "pin", "invite"):
            return web.json_response({"error": "Unsupported group action."}, status=400)
        if action in ("mute", "unmute", "ban", "unban") and target_id <= 0:
            return web.json_response({"error": "A valid target user ID is required."}, status=400)
        if action == "pin" and message_id <= 0:
            return web.json_response({"error": "A valid Telegram message ID is required."}, status=400)
        async with async_session_maker() as session:
            group = await session.get(Group, group_id)
            if not group or not group.is_active:
                return web.json_response({"error": "Active group not found."}, status=404)
        from bot.config import settings
        from aiogram import Bot
        from aiogram.types import ChatPermissions
        from datetime import timedelta
        bot = Bot(token=settings.BOT_TOKEN)
        me = await bot.get_me()
        member = await bot.get_chat_member(chat_id=group_id, user_id=me.id)
        status = str(getattr(member.status, "value", member.status))
        creator = status == "creator"
        if status not in ("administrator", "creator"):
            return web.json_response({"error": "ALEXA must be a group administrator."}, status=403)
        if action in ("mute", "unmute", "ban", "unban"):
            if not creator and not getattr(member, "can_restrict_members", False):
                return web.json_response({"error": "ALEXA lacks Restrict Members permission."}, status=403)
            target = await bot.get_chat_member(chat_id=group_id, user_id=target_id)
            target_status = str(getattr(target.status, "value", target.status))
            if target_status in ("administrator", "creator"):
                return web.json_response({"error": "Telegram does not allow this action on group administrators."}, status=409)
            if action == "mute":
                await bot.restrict_chat_member(
                    chat_id=group_id, user_id=target_id,
                    permissions=ChatPermissions(can_send_messages=False, can_send_audios=False,
                        can_send_documents=False, can_send_photos=False, can_send_videos=False,
                        can_send_video_notes=False, can_send_voice_notes=False,
                        can_send_polls=False, can_send_other_messages=False,
                        can_add_web_page_previews=False),
                    until_date=timedelta(seconds=seconds),
                )
            elif action == "unmute":
                await bot.restrict_chat_member(
                    chat_id=group_id, user_id=target_id,
                    permissions=ChatPermissions(can_send_messages=True, can_send_audios=True,
                        can_send_documents=True, can_send_photos=True, can_send_videos=True,
                        can_send_video_notes=True, can_send_voice_notes=True,
                        can_send_polls=True, can_send_other_messages=True,
                        can_add_web_page_previews=True),
                )
            elif action == "ban":
                await bot.ban_chat_member(chat_id=group_id, user_id=target_id)
            else:
                await bot.unban_chat_member(chat_id=group_id, user_id=target_id, only_if_banned=True)
        elif action == "pin":
            if not creator and not getattr(member, "can_pin_messages", False):
                return web.json_response({"error": "ALEXA lacks Pin Messages permission."}, status=403)
            await bot.pin_chat_message(chat_id=group_id, message_id=message_id, disable_notification=True)
        elif action == "invite":
            if not creator and not getattr(member, "can_invite_users", False):
                return web.json_response({"error": "ALEXA lacks Invite Users permission."}, status=403)
            invite = await bot.create_chat_invite_link(chat_id=group_id, creates_join_request=False)
            return web.json_response({"success": True, "inviteLink": invite.invite_link})

        # Keep the same per-group moderation state used by the native Owner Panel
        # in sync with successful Telegram actions.
        if action in ("mute", "unmute", "ban", "unban"):
            async with async_session_maker() as session:
                record = await session.scalar(
                    select(GroupMember)
                    .join(User, GroupMember.user_id == User.id)
                    .where(
                        GroupMember.group_id == group_id,
                        (User.telegram_id == target_id) | (User.id == target_id),
                    )
                )
                if record:
                    if action == "mute":
                        record.is_muted = True
                        record.mute_until = datetime.utcnow() + timedelta(seconds=seconds)
                    elif action == "unmute":
                        record.is_muted = False
                        record.mute_until = None
                    elif action == "ban":
                        record.is_banned = True
                    elif action == "unban":
                        record.is_banned = False
                        record.ban_reason = None
                    await session.commit()
        return web.json_response({"success": True, "action": action})
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid action parameters."}, status=400)
    except Exception:
        return web.json_response({"error": "Telegram rejected this action or the target is unavailable."}, status=502)
    finally:
        if bot is not None:
            await bot.session.close()


@require_admin
async def owner_group_ban_all_handler(request):
    """Owner-only Ban All for tracked members, with a typed group-specific confirmation."""
    bot = None
    try:
        group_id = int(request.match_info["group_id"])
        body = await request.json()
        if body.get("confirmText") != f"BAN ALL {group_id}":
            return web.json_response({"error": f'Type BAN ALL {group_id} to confirm this group action.'}, status=400)

        from bot.database.connection import async_session_maker
        from bot.config import settings
        from aiogram import Bot

        async with async_session_maker() as session:
            group = await session.get(Group, group_id)
            if not group or not group.is_active:
                return web.json_response({"error": "Active group not found."}, status=404)
            group_title = group.title or str(group_id)
            rows = (await session.execute(
                select(GroupMember.user_id, User.telegram_id, User.is_bot)
                .join(User, User.id == GroupMember.user_id)
                .where(
                    GroupMember.group_id == group_id,
                    GroupMember.is_banned.is_(False),
                )
            )).all()
        targets = []
        seen = set()
        for internal_id, telegram_id, is_bot in rows:
            target_id = int(telegram_id or internal_id)
            if target_id > 0 and target_id not in seen:
                seen.add(target_id)
                targets.append((int(internal_id), target_id, bool(is_bot)))

        bot = Bot(token=settings.BOT_TOKEN)
        me = await bot.get_me()
        bot_member = await bot.get_chat_member(chat_id=group_id, user_id=me.id)
        bot_status = str(getattr(bot_member.status, "value", bot_member.status))
        if bot_status not in {"administrator", "creator"}:
            return web.json_response({"error": "Alexa must be a group administrator."}, status=403)
        if bot_status != "creator" and not getattr(bot_member, "can_restrict_members", False):
            return web.json_response({"error": "Alexa needs Restrict Members permission."}, status=403)

        banned = skipped = failed = 0
        owner_id = int(settings.effective_owner_id or 0)
        newly_banned_ids = []
        for internal_id, target_id, is_bot in targets:
            if target_id == owner_id or is_bot:
                skipped += 1
                continue
            try:
                target = await bot.get_chat_member(chat_id=group_id, user_id=target_id)
                target_status = str(getattr(target.status, "value", target.status))
                if target_status in {"creator", "administrator", "left", "kicked"} or getattr(target.user, "is_bot", False):
                    skipped += 1
                    continue
                await bot.ban_chat_member(chat_id=group_id, user_id=target_id, revoke_messages=False)
                newly_banned_ids.append(internal_id)
                banned += 1
            except Exception as exc:
                failed += 1
                import structlog
                structlog.get_logger().warning(
                    "owner_miniapp_ban_all_member_failed",
                    group_id=group_id, user_id=target_id, error=str(exc),
                )

        if newly_banned_ids:
            async with async_session_maker() as session:
                records = (await session.scalars(select(GroupMember).where(
                    GroupMember.group_id == group_id,
                    GroupMember.user_id.in_(newly_banned_ids),
                ))).all()
                for record in records:
                    record.is_banned = True
                await session.commit()

        return web.json_response({
            "success": True, "groupId": str(group_id), "groupTitle": group_title,
            "tracked": len(targets), "banned": banned, "skipped": skipped, "failed": failed,
            "note": "Only tracked members were considered. Telegram does not expose a complete historical member list to bots.",
        }, headers={"Cache-Control": "no-store"})
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid group ID or confirmation."}, status=400)
    except Exception:
        import structlog
        structlog.get_logger().exception("Owner Mini App Ban All failed")
        return web.json_response({"error": "Ban All could not be completed. Check Alexa's Telegram permissions."}, status=502)
    finally:
        if bot is not None:
            await bot.session.close()


@require_admin
async def owner_group_purge_handler(request):
    """Run the bounded Owner Panel purge with a Mini App confirmation."""
    bot = None
    try:
        group_id = int(request.match_info["group_id"])
        body = await request.json()
        mode = body.get("mode")
        if mode not in {"recent", "range"}: return web.json_response({"error": "Choose recent or range purge."}, status=400)
        start_id = end_id = None
        if mode == "range":
            start_id, end_id = int(body.get("startId", 0)), int(body.get("endId", 0))
            if start_id <= 0 or end_id < start_id or end_id - start_id + 1 > 1000: return web.json_response({"error": "Message ID range must be valid and contain no more than 1000 IDs."}, status=400)
        from bot.database.connection import async_session_maker
        from bot.config import settings
        from aiogram import Bot
        async with async_session_maker() as session:
            group = await session.get(Group, group_id)
            if not group or not group.is_active: return web.json_response({"error": "Active group not found."}, status=404)
            group_title = group.title or str(group_id)
        bot = Bot(token=settings.BOT_TOKEN)
        me = await bot.get_me()
        member = await bot.get_chat_member(chat_id=group_id, user_id=me.id)
        status = str(getattr(member.status, "value", member.status))
        if status not in {"administrator", "creator"} or (status == "administrator" and not getattr(member, "can_delete_messages", False)): return web.json_response({"error": "ALEXA needs administrator + Delete Messages permission."}, status=403)
        if mode == "recent":
            marker = await bot.send_message(group_id, "🧹 ALEXA purge started…")
            end_id = marker.message_id
            start_id = max(1, end_id - 999)
        deleted = failed = 0
        ids = list(range(start_id, end_id + 1))
        for offset in range(0, len(ids), 100):
            batch = ids[offset:offset + 100]
            try:
                await bot.delete_messages(chat_id=group_id, message_ids=batch)
                deleted += len(batch)
            except Exception:
                for message_id in batch:
                    try:
                        await bot.delete_message(chat_id=group_id, message_id=message_id)
                        deleted += 1
                    except Exception:
                        failed += 1
        return web.json_response({"success": True, "groupId": str(group_id), "groupTitle": group_title, "startId": start_id, "endId": end_id, "deleted": deleted, "failed": failed})
    except (ValueError, TypeError): return web.json_response({"error": "Invalid group or message ID range."}, status=400)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Owner Mini App group purge failed")
        return web.json_response({"error": "Telegram could not complete the purge. Check permissions and message age."}, status=502)
    finally:
        if bot is not None: await bot.session.close()
@require_admin
async def owner_group_leave_handler(request):
    """Leave one selected active group, then mark it inactive in the registry."""
    bot = None
    try:
        group_id = int(request.match_info["group_id"])
        from bot.database.connection import async_session_maker
        from bot.config import settings
        from aiogram import Bot
        async with async_session_maker() as session:
            group = await session.get(Group, group_id)
            if not group or not group.is_active:
                return web.json_response({"error": "Active group not found."}, status=404)
            group_title = group.title or str(group_id)
        bot = Bot(token=settings.BOT_TOKEN)
        await bot.leave_chat(chat_id=group_id)
        try:
            async with async_session_maker() as session:
                group = await session.get(Group, group_id)
                if group:
                    group.is_active = False
                    await session.commit()
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Alexa left group but registry update failed", extra={"group_id": group_id})
            return web.json_response({"success": False, "left": True, "groupId": str(group_id), "groupTitle": group_title, "warning": "Alexa left Telegram, but the group registry could not be updated."}, status=500)
        return web.json_response({"success": True, "left": True, "groupId": str(group_id), "groupTitle": group_title})
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid group ID."}, status=400)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Owner requested Alexa leave group failed")
        return web.json_response({"error": "Telegram could not remove Alexa from this group."}, status=502)
    finally:
        if bot is not None:
            await bot.session.close()

@require_admin
async def owner_group_service_settings_handler(request):
    """Read or update the native per-group silent service-message setting."""
    try:
        group_id = int(request.match_info["group_id"])
        from bot.database.connection import async_session_maker
        async with async_session_maker() as session:
            group = await session.get(Group, group_id)
            if not group or not group.is_active: return web.json_response({"error": "Active group not found."}, status=404)
            row = await session.scalar(select(GroupSettings).where(GroupSettings.group_id == group_id))
            if row is None:
                row = GroupSettings(group_id=group_id)
                session.add(row)
                await session.flush()
            if request.method == "POST":
                body = await request.json()
                enabled = body.get("silentServiceMessages")
                if not isinstance(enabled, bool): return web.json_response({"error": "silentServiceMessages must be true or false."}, status=400)
                row.silent_service_messages = enabled
                await session.commit()
            return web.json_response({"groupId": str(group_id), "silentServiceMessages": bool(row.silent_service_messages)}, headers={"Cache-Control": "no-store"})
    except (ValueError, TypeError): return web.json_response({"error": "Invalid group ID or setting."}, status=400)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Owner group service-message setting failed")
        return web.json_response({"error": "Could not load or save service-message settings."}, status=503)
@require_admin
async def owner_settings_overview_handler(request):
    """Expose the native Owner Settings summary to the authenticated Mini App."""
    try:
        async with async_session_maker() as session:
            active_groups = await session.scalar(select(func.count()).select_from(Group).where(Group.is_active.is_(True))) or 0
            dm_users = await session.scalar(select(func.count()).select_from(User).where(User.dm_started.is_(True), User.is_banned.is_(False))) or 0
            maintenance = await session.get(GlobalSetting, "owner_maintenance_mode")
            ai = await session.get(GlobalSetting, "owner_ai_enabled")
        return web.json_response({"activeGroups": int(active_groups), "dmStarters": int(dm_users), "maintenanceEnabled": bool(maintenance and maintenance.value == "1"), "aiEnabled": bool(ai and ai.value == "1")}, headers={"Cache-Control": "no-store"})
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Owner settings overview failed")
        return web.json_response({"error": "Could not load Owner Settings overview."}, status=503)

@require_admin
async def owner_group_communication_settings_handler(request):
    """Expose the existing welcome, goodbye, log-channel and auto-delete settings."""
    bot = None
    try:
        group_id = int(request.match_info["group_id"])
        from bot.database.connection import async_session_maker
        from bot.config import settings
        from aiogram import Bot
        async with async_session_maker() as session:
            group = await session.get(Group, group_id)
            if not group or not group.is_active:
                return web.json_response({"error": "Active group not found."}, status=404)
            welcome = await session.scalar(select(WelcomeSettings).where(WelcomeSettings.group_id == group_id))
            goodbye = await session.scalar(select(GoodbyeSettings).where(GoodbyeSettings.group_id == group_id))
            group_settings = await session.scalar(select(GroupSettings).where(GroupSettings.group_id == group_id))
            if request.method == "POST":
                body = await request.json()
                field = body.get("field")
                if field == "welcomeEnabled":
                    enabled = body.get("enabled")
                    if not isinstance(enabled, bool): return web.json_response({"error": "enabled must be true or false."}, status=400)
                    if welcome is None:
                        welcome = WelcomeSettings(group_id=group_id, enabled=enabled)
                        session.add(welcome)
                    else: welcome.enabled = enabled
                elif field == "welcomeMessage":
                    message = body.get("message")
                    if not isinstance(message, str) or len(message) > 4000: return web.json_response({"error": "Welcome text must be a string of at most 4000 characters."}, status=400)
                    import html
                    if welcome is None:
                        welcome = WelcomeSettings(group_id=group_id, enabled=True, message=html.escape(message, quote=False))
                        session.add(welcome)
                    else:
                        welcome.message = html.escape(message, quote=False)
                        welcome.enabled = True
                elif field == "goodbyeEnabled":
                    enabled = body.get("enabled")
                    if not isinstance(enabled, bool): return web.json_response({"error": "enabled must be true or false."}, status=400)
                    if goodbye is None:
                        goodbye = GoodbyeSettings(group_id=group_id, enabled=enabled)
                        session.add(goodbye)
                    else: goodbye.enabled = enabled
                elif field == "goodbyeMessage":
                    message = body.get("message")
                    if not isinstance(message, str) or len(message) > 4000: return web.json_response({"error": "Goodbye text must be a string of at most 4000 characters."}, status=400)
                    import html
                    if goodbye is None:
                        goodbye = GoodbyeSettings(group_id=group_id, enabled=True, message=html.escape(message, quote=False))
                        session.add(goodbye)
                    else:
                        goodbye.message = html.escape(message, quote=False)
                        goodbye.enabled = True
                elif field == "autoDeleteSeconds":
                    seconds = body.get("seconds")
                    if not isinstance(seconds, int) or isinstance(seconds, bool) or seconds not in {0, 30, 60, 300, 600, 1800}:
                        return web.json_response({"error": "Auto-delete must be 0, 30, 60, 300, 600 or 1800 seconds."}, status=400)
                    if welcome is None:
                        welcome = WelcomeSettings(group_id=group_id, enabled=True, delete_after=seconds)
                        session.add(welcome)
                    else: welcome.delete_after = seconds
                elif field == "logEvent":
                    event = body.get("event")
                    enabled = body.get("enabled")
                    event_fields = {"join":"log_join","leave":"log_leave","delete":"log_delete","edit":"log_edit","ban":"log_ban","mute":"log_mute","warn":"log_warn"}
                    if event not in event_fields or not isinstance(enabled, bool):
                        return web.json_response({"error": "Invalid log event setting."}, status=400)
                    if group_settings is None:
                        group_settings = GroupSettings(group_id=group_id)
                        session.add(group_settings)
                    setattr(group_settings, event_fields[event], enabled)
                elif field == "logChannelId":
                    channel = str(body.get("channelId") or "").strip()
                    if not channel:
                        if group_settings: group_settings.log_channel_id = None
                    else:
                        bot = Bot(token=settings.BOT_TOKEN)
                        target = int(channel) if channel.lstrip("-").isdigit() else channel
                        chat = await bot.get_chat(target)
                        me = await bot.get_me()
                        member = await bot.get_chat_member(chat.id, me.id)
                        status = str(getattr(member.status, "value", member.status))
                        if status not in {"administrator", "creator"}:
                            return web.json_response({"error": "Add Alexa as an administrator in the log channel first."}, status=400)
                        if group_settings is None:
                            group_settings = GroupSettings(group_id=group_id)
                            session.add(group_settings)
                        group_settings.log_channel_id = chat.id
                else:
                    return web.json_response({"error": "Unknown communication setting."}, status=400)
                await session.commit()
                welcome = await session.scalar(select(WelcomeSettings).where(WelcomeSettings.group_id == group_id))
                goodbye = await session.scalar(select(GoodbyeSettings).where(GoodbyeSettings.group_id == group_id))
                group_settings = await session.scalar(select(GroupSettings).where(GroupSettings.group_id == group_id))
            event_fields = {"join":"log_join","leave":"log_leave","delete":"log_delete","edit":"log_edit","ban":"log_ban","mute":"log_mute","warn":"log_warn"}
            return web.json_response({
                "groupId": str(group_id),
                "welcome": {"enabled": bool(welcome.enabled) if welcome else False, "message": welcome.message if welcome else ""},
                "goodbye": {"enabled": bool(goodbye.enabled) if goodbye else False, "message": goodbye.message if goodbye else ""},
                "autoDeleteSeconds": int(welcome.delete_after or 0) if welcome else 0,
                "logChannelId": str(group_settings.log_channel_id) if group_settings and group_settings.log_channel_id else "",
                "logEvents": {event: bool(getattr(group_settings, attr, True)) if group_settings else True for event, attr in event_fields.items()},
            }, headers={"Cache-Control": "no-store"})
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid group ID or setting."}, status=400)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Owner group communication settings failed")
        return web.json_response({"error": "Could not load or save group communication settings."}, status=503)
    finally:
        if bot is not None:
            await bot.session.close()




@require_admin
async def owner_promotion_handler(request):
    """Owner-only direct promotion to every group where Alexa is currently a member."""
    from bot.database.connection import async_session_maker
    if request.method == "GET":
        async with async_session_maker() as session:
            groups = (await session.scalars(
                select(Group).order_by(Group.title.asc())
            )).all()
        return web.json_response({"groups": [_group_to_dict(group) for group in groups]},
                                 headers={"Cache-Control": "no-store"})

    # A direct all-groups send must be authenticated by the actual Telegram owner,
    # not merely by the optional shared ADMIN_KEY.
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    if not init_data or not _verify_owner_telegram_init_data(init_data):
        return web.json_response({"error": "Only the verified Telegram owner can send a direct all-groups promotion."}, status=403,
                                 headers={"Cache-Control": "no-store"})
    bot = None
    try:
        body = await request.json()
        message = str(body.get("message", "")).strip()
        if body.get("allGroups") is not True:
            return web.json_response({"error": "Direct owner promotion must target all connected groups."}, status=400)
        if not message or len(message) > 4000:
            return web.json_response({"error": "Promotion text must be 1–4000 characters."}, status=400)

        from bot.config import settings
        from aiogram import Bot
        from aiogram.exceptions import TelegramRetryAfter
        import asyncio
        bot = Bot(token=settings.BOT_TOKEN)
        me = await bot.get_me()

        # Telegram does not expose a bot's complete chat directory. Verify every
        # group Alexa has previously recorded against live Telegram membership.
        async with async_session_maker() as session:
            known_groups = (await session.scalars(
                select(Group).order_by(Group.title.asc())
            )).all()
            groups_by_id = {int(group.id): group for group in known_groups}

        semaphore = asyncio.Semaphore(5)
        async def verify_membership(group_id):
            async with semaphore:
                try:
                    member = await bot.get_chat_member(chat_id=group_id, user_id=me.id)
                    status = str(getattr(member.status, "value", member.status)).lower()
                    return group_id, status in {"member", "administrator", "creator"}
                except Exception:
                    return group_id, False

        membership = await asyncio.gather(
            *(verify_membership(group_id) for group_id in groups_by_id)
        )
        target_ids = [group_id for group_id, present in membership if present]
        inactive_ids = [group_id for group_id, present in membership if not present]
        async with async_session_maker() as session:
            for group_id, present in membership:
                group = await session.get(Group, group_id)
                if group is not None:
                    group.is_active = present
            await session.commit()

        sent = failed = 0
        failures = []
        for group_id in target_ids:
            group = groups_by_id[group_id]
            try:
                for attempt in range(5):
                    try:
                        await bot.send_message(chat_id=group_id, text=message)
                        sent += 1
                        break
                    except TelegramRetryAfter as exc:
                        if attempt == 4:
                            raise
                        await asyncio.sleep(max(1, int(exc.retry_after)) + 1)
                await asyncio.sleep(0.05)
            except Exception as exc:
                failed += 1
                failures.append({"groupId": str(group_id), "title": group.title or str(group_id),
                                 "error": str(exc)[:160]})
        return web.json_response({
            "success": True, "sent": sent, "failed": failed,
            "total": len(target_ids), "verifiedGroups": len(target_ids),
            "inactiveOrUnavailable": len(inactive_ids),
            "note": "Alexa can verify only groups already recorded in its database; Telegram does not provide bots a complete chat directory.",
            "failures": failures[:30],
        }, headers={"Cache-Control": "no-store"})
    except Exception:
        import structlog
        structlog.get_logger().exception("Owner all-groups promotion failed")
        return web.json_response({"error": "Promotion delivery failed. Check Alexa's Telegram connectivity and permissions."}, status=502)
    finally:
        if bot is not None:
            await bot.session.close()


@require_admin
async def owner_ban_all_preview_handler(request):
    from bot.database.connection import async_session_maker
    """Preview the tracked members eligible for the existing confirmed Ban All action."""
    bot = None
    try:
        group_id = int(request.match_info["group_id"])
        async with async_session_maker() as session:
            group = await session.get(Group, group_id)
            if not group or not group.is_active:
                return web.json_response({"error": "Active group not found."}, status=404)
            rows = (await session.execute(
                select(GroupMember.user_id, User.telegram_id, User.is_bot)
                .join(User, User.id == GroupMember.user_id)
                .where(GroupMember.group_id == group_id, GroupMember.is_banned.is_(False))
            )).all()
            title = group.title or str(group_id)

        from bot.config import settings
        from aiogram import Bot
        bot = Bot(token=settings.BOT_TOKEN)
        me = await bot.get_me()
        bot_member = await bot.get_chat_member(group_id, me.id)
        bot_status = str(getattr(bot_member.status, "value", bot_member.status))
        if bot_status not in {"administrator", "creator"}:
            return web.json_response({"error": "Alexa must be a group administrator."}, status=403)
        if bot_status == "administrator" and not getattr(bot_member, "can_restrict_members", False):
            return web.json_response({"error": "Alexa needs Restrict Members permission."}, status=403)

        eligible = skipped = unavailable = 0
        owner_id = int(settings.effective_owner_id or 0)
        for internal_id, telegram_id, is_bot in rows:
            target_id = int(telegram_id or internal_id)
            if target_id == owner_id or bool(is_bot):
                skipped += 1
                continue
            try:
                target = await bot.get_chat_member(group_id, target_id)
                status = str(getattr(target.status, "value", target.status))
                if status in {"creator", "administrator", "left", "kicked"} or getattr(target.user, "is_bot", False):
                    skipped += 1
                else:
                    eligible += 1
            except Exception:
                unavailable += 1
        return web.json_response({
            "group": {"id": str(group_id), "title": title},
            "tracked": len(rows), "eligible": eligible, "skipped": skipped,
            "unavailable": unavailable,
            "note": "Preview covers only members Alexa has tracked. Telegram does not expose a complete historical member list to bots."
        }, headers={"Cache-Control": "no-store"})
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid group ID."}, status=400)
    except Exception:
        import structlog
        structlog.get_logger().exception("Owner Ban All preview failed")
        return web.json_response({"error": "Could not preview Ban All. Check Telegram connectivity and permissions."}, status=502)
    finally:
        if bot is not None:
            await bot.session.close()




# Public-player Telegram Mini App cosmetic shop. Separate from the retired Owner Mini App.
def _verify_shop_telegram_init_data(init_data: str):
    from bot.config import settings
    token = (settings.BOT_TOKEN or "").strip()
    if not token or not init_data or len(init_data) > 8192:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
        supplied_hash = pairs.pop("hash", "")
        auth_date = int(pairs.get("auth_date", "0"))
        if not supplied_hash or auth_date <= 0 or time.time() - auth_date > 86400 or auth_date > time.time() + 60:
            return None
        check = "\n".join(f"{key}={value}" for key, value in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, supplied_hash):
            return None
        user = json.loads(pairs.get("user", "{}"))
        return user if int(user.get("id", 0)) > 0 else None
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def _shop_user_id(request):
    user = _verify_shop_telegram_init_data(request.headers.get("X-Telegram-Init-Data", ""))
    return int(user["id"]) if user else None


SHOP_CATALOG = [
    ("neon_frame", "Neon Frame", "frames", 2000, "Electric blue animated border", "🖼️"),
    ("royal_gold_frame", "Royal Gold Frame", "frames", 3500, "A polished royal gold profile frame", "👑"),
    ("frost_frame", "Frost Frame", "frames", 2800, "Icy crystal profile frame", "❄️"),
    ("shadow_frame", "Shadow Frame", "frames", 4200, "Dark premium shadow frame", "🌑"),
    ("golden_lion", "Golden Lion", "pets", 3500, "A loyal lion companion with a proud idle animation", "🦁"),
    ("snow_cat", "Snow Cat", "pets", 1800, "A curious white cat that wanders and curls up", "🐈"),
    ("tiger_companion", "Tiger Companion", "pets", 4000, "A striped tiger companion with a slow prowl", "🐅"),
    ("royal_wolf", "Royal Wolf", "pets", 3200, "A loyal wolf companion with alert animations", "🐺"),
    ("phoenix_pet", "Phoenix", "pets", 5500, "A glowing firebird with a gentle wing animation", "🔥"),
    ("astral_avatar", "Astral Avatar", "avatars", 2500, "A celestial player avatar for your game profile", "🌌"),
    ("cyber_avatar", "Cyber Avatar", "avatars", 3000, "A futuristic neon game avatar", "🤖"),
    ("royal_avatar", "Royal Avatar", "avatars", 3800, "A regal gold-accented game avatar", "🛡️"),
    ("royal_gold_bg", "Royal Gold Background", "backgrounds", 2500, "A warm royal gold profile scene", "🏰"),
    ("galaxy_bg", "Galaxy Background", "backgrounds", 3000, "A deep-space profile scene", "🌌"),
    ("emerald_bg", "Emerald Palace", "backgrounds", 2800, "An emerald-lit palace scene", "💚"),
    ("gold_aura", "Golden Aura", "effects", 3000, "A soft animated gold aura", "✨"),
    ("neon_sparks", "Neon Sparks", "effects", 2200, "Moving electric sparks around your profile", "⚡"),
    ("stardust", "Stardust", "effects", 2600, "A drifting star-particle effect", "🌟"),
    ("star_badge", "Star Badge", "badges", 500, "A shining profile badge", "⭐"),
    ("veteran_title", "Veteran Title", "titles", 1000, "A title displayed on your player card", "🎖️"),
    ("arctic_fox", "Arctic Fox", "pets", 2400, "A quiet arctic fox companion with alert ear and tail movements", "🦊"),
    ("royal_panda", "Royal Panda", "pets", 2600, "A playful panda companion with a gentle rocking idle", "🐼"),
    ("snow_leopard", "Snow Leopard", "pets", 4600, "A rare snow leopard with a calm prowling idle", "🐆"),
    ("husky_guardian", "Husky Guardian", "pets", 3400, "An alert husky companion with a lively tail animation", "🐺"),
    ("red_panda", "Red Panda", "pets", 2900, "A curious red panda with a climbing-inspired idle", "🐾"),
    ("moon_owl", "Moon Owl", "pets", 3100, "A moonlit owl with slow wing and head movements", "🦉"),
    ("crystal_dragon", "Crystal Dragon", "pets", 6500, "A fantasy dragon with a slow wingbeat and glowing aura", "🐉"),
    ("royal_rabbit", "Royal Rabbit", "pets", 1600, "A small rabbit with gentle hops and ear movements", "🐇"),
    ("shadow_assassin", "Shadow Assassin", "avatars", 4200, "A dark masked hero avatar with a stealth theme", "🥷"),
    ("celestial_queen", "Celestial Queen", "avatars", 4800, "A celestial royal avatar with a star crown", "👸"),
    ("storm_knight", "Storm Knight", "avatars", 4400, "A storm-forged knight avatar with electric accents", "⚔️"),
    ("arcane_mage", "Arcane Mage", "avatars", 3900, "An arcane mage avatar surrounded by mystical light", "🧙"),
    ("diamond_frame", "Diamond Frame", "frames", 5200, "A premium diamond-cut profile frame", "💎"),
    ("crimson_frame", "Crimson Frame", "frames", 3300, "A deep crimson profile frame with glowing edges", "🔴"),
    ("aurora_frame", "Aurora Frame", "frames", 3900, "A shifting aurora-inspired profile frame", "🌈"),
    ("obsidian_frame", "Obsidian Frame", "frames", 5800, "A rare dark obsidian frame with polished highlights", "🖤"),
    ("aurora_sky", "Aurora Sky", "backgrounds", 3200, "A vivid northern-lights profile landscape", "🌌"),
    ("dragon_keep", "Dragon Keep", "backgrounds", 4500, "A dramatic fantasy castle profile scene", "🏯"),
    ("moonlit_garden", "Moonlit Garden", "backgrounds", 2700, "A peaceful garden under a glowing moon", "🌙"),
    ("crystal_cavern", "Crystal Cavern", "backgrounds", 3600, "A luminous crystal cavern profile scene", "🔮"),
    ("ember_trail", "Ember Trail", "effects", 3400, "A warm ember trail around your profile card", "🔥"),
    ("frost_mist", "Frost Mist", "effects", 2900, "A cool drifting frost mist effect", "❄️"),
    ("royal_radiance", "Royal Radiance", "effects", 4200, "A radiant gold shimmer for your profile", "✨"),
    ("void_particles", "Void Particles", "effects", 3800, "A subtle cosmic particle effect", "🌑"),
    ("diamond_badge", "Diamond Badge", "badges", 1800, "A rare diamond badge for your player card", "💎"),
    ("champion_badge", "Champion Badge", "badges", 2200, "A champion emblem for your player card", "🏆"),
    ("legend_badge", "Legend Badge", "badges", 3000, "A legendary badge for your player card", "👑"),
    ("elite_title", "Elite Title", "titles", 1800, "An Elite title displayed on your player card", "⚜️"),
    ("royalty_title", "Royalty Title", "titles", 2500, "A Royalty title displayed on your player card", "👑"),
    ("legend_title", "Legend Title", "titles", 3500, "A Legend title displayed on your player card", "🏆"),
    ("wave_emote", "Friendly Wave", "emotes", 800, "A cheerful wave emote for your player showcase", "👋"),
    ("victory_emote", "Victory Pose", "emotes", 1200, "A bold victory emote with a celebratory pose", "🏆"),
    ("laugh_emote", "Laugh It Off", "emotes", 900, "A playful laughing emote for your profile", "😂"),
    ("heart_emote", "Heart Spark", "emotes", 1000, "A warm heart emote with floating sparkles", "💖"),
    ("dance_emote", "Royal Dance", "emotes", 1600, "A lively dance emote for your character showcase", "💃"),
    ("event_royal_avatar", "Ascendant Guard", "avatars", 4500, "Royal Ascension event avatar with a gilded guardian theme", "🛡️"),
    ("event_royal_frame", "Ascension Frame", "frames", 4200, "Royal Ascension event frame with a crown-lit gold border", "👑"),
    ("event_royal_emote", "Royal Salute", "emotes", 1500, "Royal Ascension event emote: a ceremonial salute", "🫡"),
    ("event_crown_emote", "Crown Toss", "emotes", 1800, "Royal Ascension event emote with a floating crown flourish", "👑"),
    ("event_royal_aura", "Ascension Aura", "effects", 3800, "Royal Ascension event effect with orbiting gold particles", "✨"),
    ("event_royal_title", "Royal Ascendant", "titles", 2500, "Royal Ascension event title for your player profile", "⚜️"),
]


def _shop_auth_error():
    return web.json_response({"error": "Open this shop inside Telegram to verify your account."}, status=401,
                             headers={"Cache-Control": "no-store"})


async def shop_app_handler(request):
    app_file = Path(__file__).resolve().parent.parent / "web" / "shop" / "index.html"
    if not app_file.is_file():
        return web.Response(text="ALEXA Shop is being prepared.", status=503)
    return web.FileResponse(app_file, headers={"Cache-Control": "no-store"})


async def shop_catalog_handler(request):
    telegram_user_id = _shop_user_id(request)
    if not telegram_user_id:
        return _shop_auth_error()
    from bot.database.connection import async_session_maker
    from bot.database.models import ShopItem, UserShopItem, Wallet, User
    async with async_session_maker() as session:
        user = await session.scalar(select(User).where(or_(User.telegram_id == telegram_user_id, User.id == telegram_user_id)))
        if not user or user.is_banned:
            return web.json_response({"error": "Player account not found or unavailable."}, status=403)
        for code, name, category, price, description, icon in SHOP_CATALOG:
            existing = await session.scalar(select(ShopItem).where(ShopItem.code == code))
            if existing is None:
                session.add(ShopItem(code=code, name_key=name, description_key=description, category=category,
                                     price=price, icon=icon, is_active=True))
        await session.flush()
        rows = (await session.scalars(select(ShopItem).where(ShopItem.is_active.is_(True), ShopItem.category.in_(["frames", "pets", "avatars", "backgrounds", "effects", "emotes", "badges", "titles"])).order_by(ShopItem.category, ShopItem.price))).all()
        owned_rows = (await session.scalars(select(UserShopItem).where(UserShopItem.user_id == user.id))).all()
        owned_ids = {row.item_id for row in owned_rows}
        equipped_ids = {row.item_id for row in owned_rows if row.is_equipped}
        wallet = await session.scalar(select(Wallet).where(Wallet.user_id == user.id))
        await session.commit()
        return web.json_response({
            "player": {"name": user.first_name, "balance": int(wallet.balance or 0) if wallet else 0},
            "items": [{"id": item.id, "code": item.code, "name": item.name_key, "description": item.description_key or "",
                       "category": item.category, "price": int(item.price), "icon": item.icon or "🎁",
                       "owned": item.id in owned_ids, "equipped": item.id in equipped_ids} for item in rows]
        }, headers={"Cache-Control": "no-store"})


async def shop_purchase_handler(request):
    telegram_user_id = _shop_user_id(request)
    if not telegram_user_id:
        return _shop_auth_error()
    from bot.database.connection import async_session_maker
    from bot.database.models import ShopItem, UserShopItem, Wallet, User, Transaction
    try:
        body = await request.json()
        item_id = int(body.get("itemId", 0))
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid item."}, status=400)
    async with async_session_maker() as session:
        user = await session.scalar(select(User).where(or_(User.telegram_id == telegram_user_id, User.id == telegram_user_id)))
        item = await session.get(ShopItem, item_id)
        if not user or user.is_banned or not item or not item.is_active:
            return web.json_response({"error": "This item is unavailable."}, status=404)
        wallet = await session.scalar(select(Wallet).where(Wallet.user_id == user.id))
        if not wallet:
            return web.json_response({"error": "Wallet not found. Start ALEXA in Telegram first."}, status=404)
        already = await session.scalar(select(UserShopItem).where(UserShopItem.user_id == user.id, UserShopItem.item_id == item.id))
        if already:
            return web.json_response({"error": "You already own this item."}, status=409)
        from sqlalchemy import update, func
        from sqlalchemy.exc import IntegrityError
        try:
            async with session.begin_nested():
                purchase = UserShopItem(user_id=user.id, item_id=item.id, quantity=1, is_equipped=False)
                session.add(purchase)
                await session.flush()
                result = await session.execute(update(Wallet).where(
                    Wallet.id == wallet.id, func.coalesce(Wallet.balance, 0) >= item.price
                ).values(balance=func.coalesce(Wallet.balance, 0) - item.price,
                         total_spent=func.coalesce(Wallet.total_spent, 0) + item.price))
                if not result.rowcount:
                    raise ValueError("INSUFFICIENT_FUNDS")
                session.add(Transaction(wallet_id=wallet.id, amount=-item.price, type="shop_purchase",
                                         description=f"Purchased {item.name_key}"))
                await session.flush()
        except ValueError as exc:
            if str(exc) == "INSUFFICIENT_FUNDS":
                await session.rollback()
                return web.json_response({"error": "Not enough £ in your wallet."}, status=402)
            raise
        except IntegrityError:
            await session.rollback()
            return web.json_response({"error": "You already own this item."}, status=409)
        await session.commit()
        fresh_wallet = await session.get(Wallet, wallet.id)
        return web.json_response({"success": True, "message": f"{item.name_key} purchased.",
                                  "balance": int(fresh_wallet.balance or 0)}, headers={"Cache-Control": "no-store"})


async def shop_equip_handler(request):
    telegram_user_id = _shop_user_id(request)
    if not telegram_user_id:
        return _shop_auth_error()
    from bot.database.connection import async_session_maker
    from bot.database.models import ShopItem, UserShopItem, User
    try:
        item_id = int((await request.json()).get("itemId", 0))
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid item."}, status=400)
    async with async_session_maker() as session:
        user = await session.scalar(select(User).where(or_(User.telegram_id == telegram_user_id, User.id == telegram_user_id)))
        item = await session.get(ShopItem, item_id)
        owned = await session.scalar(select(UserShopItem).where(UserShopItem.user_id == (user.id if user else -1),
                                                                 UserShopItem.item_id == item_id))
        if not user or not item or not owned:
            return web.json_response({"error": "Purchase this item before equipping it."}, status=403)
        await session.execute(update(UserShopItem).where(
            UserShopItem.user_id == user.id,
            UserShopItem.item_id.in_(select(ShopItem.id).where(ShopItem.category == item.category))
        ).values(is_equipped=False))
        owned.is_equipped = True
        await session.commit()
        return web.json_response({"success": True, "equippedItemId": item.id}, headers={"Cache-Control": "no-store"})


async def shop_unequip_handler(request):
    telegram_user_id = _shop_user_id(request)
    if not telegram_user_id:
        return _shop_auth_error()
    from bot.database.connection import async_session_maker
    from bot.database.models import ShopItem, UserShopItem, User
    try:
        item_id = int((await request.json()).get("itemId", 0))
    except (ValueError, TypeError):
        return web.json_response({"error": "Invalid item."}, status=400)
    async with async_session_maker() as session:
        user = await session.scalar(select(User).where(or_(User.telegram_id == telegram_user_id, User.id == telegram_user_id)))
        item = await session.get(ShopItem, item_id)
        owned = await session.scalar(select(UserShopItem).where(
            UserShopItem.user_id == (user.id if user else -1), UserShopItem.item_id == item_id
        ))
        if not user or not item or not owned:
            return web.json_response({"error": "You do not own this item."}, status=403)
        owned.is_equipped = False
        await session.commit()
        return web.json_response({"success": True, "unequippedItemId": item.id}, headers={"Cache-Control": "no-store"})



def setup_admin_routes(app):
    # Cosmetic Shop Mini App is independent of the retired Owner Mini App.
    app.router.add_get("/shop", shop_app_handler)
    app.router.add_get("/shop/api/catalog", shop_catalog_handler)
    app.router.add_post("/shop/api/purchase", shop_purchase_handler)
    app.router.add_post("/shop/api/equip", shop_equip_handler)
    app.router.add_post("/shop/api/unequip", shop_unequip_handler)
    # Owner Mini App UI is retired; native Telegram /owner is the sole control panel.
    # Reuse existing admin handlers behind Telegram owner-session verification.
    app.router.add_get("/admin/stats", stats_handler)
    app.router.add_get("/admin/users", users_handler)
    app.router.add_post("/admin/users/{user_id}/ban", ban_user_handler)
    app.router.add_post("/admin/users/{user_id}/unban", unban_user_handler)
    app.router.add_get("/admin/groups", groups_handler)
    app.router.add_get("/admin/economy/leaderboard", economy_leaderboard_handler)
    app.router.add_get("/admin/logs", logs_handler)
    app.router.add_post("/admin/broadcast", broadcast_handler)
    app.router.add_get("/admin/twa/profile", twa_profile_handler)
    app.router.add_get("/admin/twa/leaderboard", twa_leaderboard_handler)
    app.router.add_post("/admin/twa/claim", twa_claim_handler)
    app.router.add_get("/admin/twa/game-stats", twa_game_stats_handler)
