"""Best-effort message capture for the isolated group rankings database."""
from aiogram import BaseMiddleware
import html
import structlog

logger = structlog.get_logger()


class RankingsTrackingMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        try:
            from bot.services.rankings_store import record_group_message
            should_announce = await record_group_message(event)
            if should_announce:
                user = event.from_user
                mention = f'<a href="tg://user?id={int(user.id)}">{html.escape(user.first_name or "there")}</a>'
                await event.answer(
                    f"Hey {mention}! You have officially joined Alexa Rankings! "
                    "Keep chatting and climb the leaderboard. Good luck!"
                )
        except Exception as exc:
            # Analytics must never interrupt moderation or normal group handling.
            logger.warning("Group rankings tracking failed", error=str(exc))
        return await handler(event, data)
