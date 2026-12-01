"""Persistent private reminders for Coin Game protection expiry."""
import asyncio
from datetime import datetime, timezone
import structlog
from sqlalchemy import select
from bot.database.models import ProtectionReminder
from bot.database.connection import async_session_maker

logger = structlog.get_logger()


async def protection_reminder_loop(bot) -> None:
    while True:
        try:
            now = datetime.now(timezone.utc)
            async with async_session_maker() as session:
                due = list((await session.scalars(
                    select(ProtectionReminder)
                    .where(
                        ProtectionReminder.sent_at.is_(None),
                        ProtectionReminder.remind_at <= now,
                        ProtectionReminder.protection_until > now,
                    )
                    .order_by(ProtectionReminder.remind_at)
                    .limit(100)
                )).all())
                notices = []
                for reminder in due:
                    reminder.sent_at = now
                    notices.append((reminder.user_id, reminder.minutes_before))
                if notices:
                    await session.commit()
            for user_id, minutes_before in notices:
                label = {360: "6 hours", 120: "2 hours", 30: "30 minutes"}.get(minutes_before)
                if not label:
                    continue
                try:
                    await bot.send_message(
                        user_id,
                        f"🛡 Your Coin Game protection expires in {label}. "
                        "Use /protect again after it expires to renew your protection.",
                    )
                except Exception as exc:
                    logger.info("Protection reminder DM could not be delivered", user_id=user_id, error=str(exc))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Protection reminder worker failed", error=str(exc))
        await asyncio.sleep(30)
