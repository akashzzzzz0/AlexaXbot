"""Persistent, Telegram-rate-limit-aware owner DM broadcast worker."""
import asyncio
from datetime import datetime, timedelta, timezone

import structlog
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from sqlalchemy import func, select, update
from bot.database.connection import async_session_maker
from bot.database.models import DMBroadcastJob, DMBroadcastRecipient, User, PaidAdsDMOptOut

logger = structlog.get_logger()

_BASE_PACING_SECONDS = 1.5
_MAX_TRANSIENT_ATTEMPTS = 8
_worker_task = None


async def enqueue_dm_broadcast(session, owner_id: int, source_chat_id: int, source_message_id: int, *, commit: bool = True):
    """Snapshot eligible DM users into a durable queue and return its job."""
    active = await session.scalar(
        select(DMBroadcastJob.id).where(DMBroadcastJob.status.in_(("queued", "running", "paused"))).limit(1)
    )
    if active is not None:
        raise RuntimeError("A DM broadcast is already queued or running.")

    job = DMBroadcastJob(
        owner_id=owner_id,
        source_chat_id=source_chat_id,
        source_message_id=source_message_id,
        status="queued",
    )
    session.add(job)
    await session.flush()

    recipient_ids = (await session.scalars(
        select(User.id)
        .where(User.dm_started.is_(True), User.is_banned.is_(False), User.is_bot.is_(False), ~User.id.in_(select(PaidAdsDMOptOut.user_id)))
        .order_by(User.id.asc())
    )).all()
    if recipient_ids:
        session.add_all([
            DMBroadcastRecipient(job_id=job.id, user_id=user_id, status="pending")
            for user_id in recipient_ids
        ])
    if commit:
        await session.commit()
    return job.id, len(recipient_ids)


async def _job_counts(session, job_id: int):
    rows = (await session.execute(
        select(DMBroadcastRecipient.status, func.count(DMBroadcastRecipient.id))
        .where(DMBroadcastRecipient.job_id == job_id)
        .group_by(DMBroadcastRecipient.status)
    )).all()
    return {status: count for status, count in rows}


async def _finish_if_empty(session, job):
    recipient = await session.scalar(
        select(DMBroadcastRecipient.id)
        .where(DMBroadcastRecipient.job_id == job.id, DMBroadcastRecipient.status == "pending")
        .limit(1)
    )
    if recipient is not None:
        return False
    job.status = "completed"
    job.completed_at = datetime.now(timezone.utc)
    await session.commit()
    return True


async def _run_one_job(bot, job_id: int):
    with_start = datetime.now(timezone.utc)
    async with async_session_maker() as session:
        job = await session.get(DMBroadcastJob, job_id)
        if job is None:
            return
        resume_at = job.resume_at if job.status == "paused" else None
        if job.started_at is None:
            job.started_at = with_start
        await session.commit()
        owner_id = job.owner_id
        source_chat_id = job.source_chat_id
        source_message_id = job.source_message_id

    # A process restart must not bypass a Telegram RetryAfter wait.
    if resume_at is not None:
        if resume_at.tzinfo is None:
            resume_at = resume_at.replace(tzinfo=timezone.utc)
        await asyncio.sleep(max(0, (resume_at - datetime.now(timezone.utc)).total_seconds()))
    async with async_session_maker() as session:
        job = await session.get(DMBroadcastJob, job_id)
        if job is None:
            return
        job.status = "running"
        job.resume_at = None
        await session.commit()

    while True:
        async with async_session_maker() as session:
            job = await session.get(DMBroadcastJob, job_id)
            if job is None or job.status == "cancelled":
                return
            recipient = await session.scalar(
                select(DMBroadcastRecipient)
                .where(
                    DMBroadcastRecipient.job_id == job_id,
                    DMBroadcastRecipient.status == "pending",
                )
                .order_by(DMBroadcastRecipient.id.asc())
                .limit(1)
            )
            if recipient is None:
                await _finish_if_empty(session, job)
                break
            recipient_id = recipient.id
            user_id = recipient.user_id
            attempts = recipient.attempts

        try:
            # copy_message preserves the original text/entities or media/caption
            # and markup without changing the owner's submitted message.
            await bot.copy_message(
                chat_id=user_id,
                from_chat_id=source_chat_id,
                message_id=source_message_id,
            )
        except TelegramRetryAfter as exc:
            wait_seconds = max(1.0, float(exc.retry_after))
            async with async_session_maker() as session:
                job = await session.get(DMBroadcastJob, job_id)
                recipient = await session.get(DMBroadcastRecipient, recipient_id)
                if job is None or recipient is None:
                    return
                job.status = "paused"
                job.retry_count += 1
                job.resume_at = datetime.now(timezone.utc) + timedelta(seconds=wait_seconds)
                recipient.attempts += 1
                recipient.last_error = f"Telegram rate limit; waiting {wait_seconds}s"
                await session.commit()
            # Stop all sends for the exact Telegram-provided retry interval.
            await asyncio.sleep(wait_seconds)
            async with async_session_maker() as session:
                job = await session.get(DMBroadcastJob, job_id)
                if job is not None and job.status == "paused":
                    job.status = "running"
                    job.resume_at = None
                    await session.commit()
            continue
        except (TelegramForbiddenError, TelegramBadRequest) as exc:
            error_text = str(exc).lower()
            # A blocked/deactivated/missing DM is no longer a valid broadcast
            # destination. Keep the user's account and game data intact; only
            # disable future private-message targeting.
            if isinstance(exc, TelegramForbiddenError) or any(
                marker in error_text
                for marker in ("user is blocked", "user is deactivated", "chat not found")
            ):
                async with async_session_maker() as session:
                    await session.execute(
                        update(User)
                        .where(User.id == user_id)
                        .values(dm_started=False)
                    )
                    recipient = await session.get(DMBroadcastRecipient, recipient_id)
                    if recipient is not None:
                        recipient.status = "failed"
                        recipient.attempts += 1
                        recipient.last_error = str(exc)[:512]
                    await session.commit()
            else:
                async with async_session_maker() as session:
                    recipient = await session.get(DMBroadcastRecipient, recipient_id)
                    if recipient is not None:
                        recipient.status = "failed"
                        recipient.attempts += 1
                        recipient.last_error = str(exc)[:512]
                        await session.commit()
        except Exception as exc:
            next_attempt = attempts + 1
            async with async_session_maker() as session:
                recipient = await session.get(DMBroadcastRecipient, recipient_id)
                if recipient is not None:
                    recipient.attempts = next_attempt
                    recipient.last_error = str(exc)[:512]
                    if next_attempt >= _MAX_TRANSIENT_ATTEMPTS:
                        recipient.status = "failed"
                    await session.commit()
            if next_attempt < _MAX_TRANSIENT_ATTEMPTS:
                await asyncio.sleep(min(300, 2 ** next_attempt))
        else:
            async with async_session_maker() as session:
                recipient = await session.get(DMBroadcastRecipient, recipient_id)
                if recipient is not None:
                    recipient.status = "sent"
                    recipient.sent_at = datetime.now(timezone.utc)
                    recipient.last_error = None
                    await session.commit()
            await asyncio.sleep(_BASE_PACING_SECONDS)

    async with async_session_maker() as session:
        job = await session.get(DMBroadcastJob, job_id)
        counts = await _job_counts(session, job_id)
        total = sum(counts.values())
        sent = counts.get("sent", 0)
        failed = counts.get("failed", 0)
        pending = counts.get("pending", 0)
        retry_count = job.retry_count if job else 0
        started = job.started_at if job else with_start
        completed = job.completed_at if job else datetime.now(timezone.utc)

    duration = max(0, int((completed - started).total_seconds())) if started else 0
    report = (
        "📨 <b>DM Broadcast Result</b>\n\n"
        f"Eligible: <b>{total}</b>\n"
        f"Sent: <b>{sent}</b>\n"
        f"Failed: <b>{failed}</b>\n"
        f"Pending: <b>{pending}</b>\n"
        f"Rate-limit waits: <b>{retry_count}</b>\n"
        f"Duration: <b>{duration}s</b>"
    )
    try:
        await bot.send_message(owner_id, report, parse_mode="HTML")
    except Exception as exc:
        logger.warning("DM broadcast finished but owner report could not be delivered", job_id=job_id, error=str(exc))


async def dm_broadcast_worker(bot):
    """Resume durable jobs after startup and process them sequentially."""
    while True:
        try:
            async with async_session_maker() as session:
                job_id = await session.scalar(
                    select(DMBroadcastJob.id)
                    .where(DMBroadcastJob.status.in_(("queued", "running", "paused")))
                    .order_by(DMBroadcastJob.id.asc())
                    .limit(1)
                )
            if job_id is None:
                try:
                    from bot.services.group_broadcast import sync_paid_campaign_completion
                    await sync_paid_campaign_completion(bot)
                except Exception as sync_exc:
                    logger.warning("Paid campaign completion sync failed", error=str(sync_exc))
                await asyncio.sleep(5)
                continue
            await _run_one_job(bot, job_id)
            try:
                from bot.services.group_broadcast import sync_paid_campaign_completion
                await sync_paid_campaign_completion(bot)
            except Exception as sync_exc:
                logger.warning("Paid campaign completion sync failed", error=str(sync_exc))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("DM broadcast worker iteration failed", error=str(exc))
            await asyncio.sleep(5)


def start_dm_broadcast_worker(bot):
    """Start one in-process worker; repeated calls reuse the existing task."""
    global _worker_task
    if _worker_task is None or _worker_task.done():
        _worker_task = asyncio.create_task(dm_broadcast_worker(bot), name="owner-dm-broadcast-worker")
    return _worker_task
