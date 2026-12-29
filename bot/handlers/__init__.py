from aiogram import Router
from bot.handlers import autopilot, rankings, start, paid_ads, intro, security, moderation_commands, moderation, economy, games, duels, statistics, settings, help, owner, owner_admin, owner_group_message, owner_group_activity, force_join, welcome, tournaments, alexa_games, couples, inline_shop, group_tools, ultra_vip, vip, ai, ai_chat, owner_ai_control, owner_intelligence, missing_games, group_promotion, sticker_id, join_requests, welcome_sponsor, welcome_global, topspend
from bot.handlers.auto_delete_middleware import StartMenuAutoDeleteMessageMiddleware, StartMenuAutoDeleteCallbackMiddleware

class DailyGroupMessageCounterMiddleware:
    """Count incoming human group messages for per-day activity reports."""
    async def __call__(self, handler, event, data):
        # Run the feature handler BEFORE writing analytics. AI/network handlers
        # may take several seconds; writing first would hold SQLite's single
        # writer lock for the entire handler and block unrelated group updates.
        result = await handler(event, data)

        message = event
        chat_type = getattr(getattr(message, "chat", None), "type", None)
        has_content = any(getattr(message, field, None) for field in (
            "text", "caption", "photo", "document", "sticker", "video", "audio", "voice", "animation"
        ))
        if (
            chat_type in {"group", "supergroup"}
            and getattr(message, "from_user", None)
            and not message.from_user.is_bot
            and has_content
        ):
            from datetime import datetime
            from zoneinfo import ZoneInfo
            from sqlalchemy import select
            from sqlalchemy.exc import IntegrityError
            from bot.database.models import DailyGroupMessageStat

            session = data.get("db_session")
            if session is not None:
                day_key = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
                try:
                    # Keep the analytics write short and after slow feature work.
                    async with session.begin_nested():
                        row = await session.scalar(select(DailyGroupMessageStat).where(
                            DailyGroupMessageStat.group_id == message.chat.id,
                            DailyGroupMessageStat.day_key == day_key,
                        ))
                        if row:
                            row.message_count = (row.message_count or 0) + 1
                        else:
                            session.add(DailyGroupMessageStat(
                                group_id=message.chat.id, day_key=day_key, message_count=1
                            ))
                except IntegrityError:
                    try:
                        row = await session.scalar(select(DailyGroupMessageStat).where(
                            DailyGroupMessageStat.group_id == message.chat.id,
                            DailyGroupMessageStat.day_key == day_key,
                        ))
                        if row:
                            row.message_count = (row.message_count or 0) + 1
                    except Exception:
                        pass
                except Exception:
                    # Optional analytics must never interrupt group handlers.
                    pass
        return result



def get_main_router() -> Router:
    router = Router()
    from bot.middlewares.rankings import RankingsTrackingMiddleware
    router.message.outer_middleware(RankingsTrackingMiddleware())
    router.message.outer_middleware(DailyGroupMessageCounterMiddleware())
    router.message.outer_middleware(StartMenuAutoDeleteMessageMiddleware())
    router.callback_query.outer_middleware(StartMenuAutoDeleteCallbackMiddleware())
    # Register command and feature routers before welcome's broad group-message
    # fallback. The fallback belongs last so it cannot intercept group commands
    # or callbacks intended for the other feature routers.
    # Force-join guard must run before feature handlers so unjoined members cannot use commands either.
    router.include_router(force_join.router)
    router.include_router(paid_ads.router)
    router.include_router(start.router)
    router.include_router(autopilot.router)
    router.include_router(intro.router)
    router.include_router(security.router)
    # Isolated moderation command handlers take precedence over legacy handlers.
    router.include_router(moderation_commands.router)
    router.include_router(moderation.router)
    router.include_router(economy.router)
    router.include_router(games.router)
    router.include_router(missing_games.router)
    router.include_router(duels.router)
    router.include_router(statistics.router)
    router.include_router(rankings.router)
    router.include_router(settings.router)
    router.include_router(help.router)
    router.include_router(tournaments.router)
    # Register this specific owner callback router before owner's catch-all callback.
    router.include_router(owner_group_message.router)
    # Group Activity owns the five-section owner submenu; register before legacy owner callbacks.
    router.include_router(owner_group_activity.router)
    # Group promotion requests must precede the owner's broad owner:* callback fallback.
    router.include_router(group_promotion.router)
    # Owner global intelligence handles only read-only audit/report requests; all other messages pass through.
    router.include_router(owner_intelligence.router)
    # Owner AI callback must precede owner's broad owner:* callback fallback.
    router.include_router(owner_ai_control.router)
    router.include_router(owner_admin.router)
    # Welcome controls must precede owner's broad owner:* fallback.
    router.include_router(welcome_global.router)
    router.include_router(welcome_sponsor.router)
    router.include_router(owner.router)
    router.include_router(couples.router)
    router.include_router(inline_shop.router)
    router.include_router(topspend.router)
    router.include_router(alexa_games.router)
    router.include_router(group_tools.router)
    router.include_router(ultra_vip.router)
    # VIP Companion checkout and Stars payment callbacks.
    router.include_router(vip.router)
    router.include_router(ai.router)
    # Owner-only utility; intentionally omitted from Telegram's public command menu.
    router.include_router(sticker_id.router)
    # General casual AI chat runs after owner action handling.
    router.include_router(ai_chat.router)
    # Join-request DM handler is separate from the actual-member welcome flow.
    router.include_router(join_requests.router)
    # Keep welcome/join-leave/captcha processing, but after feature handlers.
    # The welcome handler fires only on Telegram's JOIN_TRANSITION (actual join).
    router.include_router(welcome.router)
    return router
