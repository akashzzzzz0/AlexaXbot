"""Durable paid group-broadcast queue and campaign completion coordination."""
import asyncio
from datetime import datetime, timedelta, timezone

import structlog
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from sqlalchemy import func, select, update
from bot.database.connection import async_session_maker
from bot.database.models import (
    Group, GroupPromotionOptIn, GroupBroadcastJob, GroupBroadcastRecipient,
    PaidBroadcastCampaign, DMBroadcastJob, DMBroadcastRecipient,
)

logger = structlog.get_logger()
_GROUP_PACING_SECONDS = 1.5
_MAX_TRANSIENT_ATTEMPTS = 8
_worker_task = None
_completion_lock = asyncio.Lock()


async def enqueue_group_broadcast(session, campaign_id: int, owner_id: int, source_chat_id: int, source_message_id: int, *, commit: bool = True):
    """Snapshot only active groups whose admins explicitly opted into promotion posts."""
    active = await session.scalar(
        select(GroupBroadcastJob.id).where(
            GroupBroadcastJob.status.in_(("queued", "running", "paused"))
        ).limit(1)
    )
    if active is not None:
        raise RuntimeError("A paid group broadcast is already queued or running.")

    job = GroupBroadcastJob(
        campaign_id=campaign_id, owner_id=owner_id,
        source_chat_id=source_chat_id, source_message_id=source_message_id,
        status="queued",
    )
    session.add(job)
    await session.flush()

    targets = (await session.scalars(
        select(func.coalesce(Group.telegram_chat_id, Group.id))
        .join(GroupPromotionOptIn, GroupPromotionOptIn.group_id == Group.id)
        .where(
            Group.is_active.is_(True),
            GroupPromotionOptIn.enabled.is_(True),
        )
        .distinct()
        .order_by(func.coalesce(Group.telegram_chat_id, Group.id))
    )).all()
    if targets:
        session.add_all([
            GroupBroadcastRecipient(job_id=job.id, chat_id=int(chat_id), status="pending")
            for chat_id in targets
        ])
    if commit:
        await session.commit()
    return job.id, len(targets)


async def _group_counts(session, job_id: int):
    rows = (await session.execute(
        select(GroupBroadcastRecipient.status, func.count(GroupBroadcastRecipient.id))
        .where(GroupBroadcastRecipient.job_id == job_id)
        .group_by(GroupBroadcastRecipient.status)
    )).all()
    return {status: count for status, count in rows}


async def _run_group_job(bot, job_id: int):
    now = datetime.now(timezone.utc)
    async with async_session_maker() as session:
        job = await session.get(GroupBroadcastJob, job_id)
        if job is None or job.status == "cancelled":
            return
        resume_at = job.resume_at if job.status == "paused" else None
        if job.started_at is None:
            job.started_at = now
        await session.commit()

    if resume_at is not None:
        if resume_at.tzinfo is None:
            resume_at = resume_at.replace(tzinfo=timezone.utc)
        await asyncio.sleep(max(0, (resume_at - datetime.now(timezone.utc)).total_seconds()))

    async with async_session_maker() as session:
        job = await session.get(GroupBroadcastJob, job_id)
        if job is None or job.status == "cancelled":
            return
        job.status = "running"
        job.resume_at = None
        await session.commit()

    while True:
        async with async_session_maker() as session:
            job = await session.get(GroupBroadcastJob, job_id)
            if job is None or job.status == "cancelled":
                return
            recipient = await session.scalar(
                select(GroupBroadcastRecipient)
                .where(
                    GroupBroadcastRecipient.job_id == job_id,
                    GroupBroadcastRecipient.status == "pending",
                )
                .order_by(GroupBroadcastRecipient.id.asc())
                .limit(1)
            )
            if recipient is None:
                job.status = "completed"
                job.completed_at = datetime.now(timezone.utc)
                await session.commit()
                break
            recipient_id, chat_id, attempts = recipient.id, recipient.chat_id, recipient.attempts
            source_chat_id, source_message_id = job.source_chat_id, job.source_message_id

        try:
            await bot.copy_message(
                chat_id=chat_id,
                from_chat_id=source_chat_id,
                message_id=source_message_id,
            )
        except TelegramRetryAfter as exc:
            wait_seconds = max(1.0, float(exc.retry_after))
            async with async_session_maker() as session:
                job = await session.get(GroupBroadcastJob, job_id)
                recipient = await session.get(GroupBroadcastRecipient, recipient_id)
                if job is None or recipient is None:
                    return
                job.status = "paused"
                job.retry_count += 1
                job.resume_at = datetime.now(timezone.utc) + timedelta(seconds=wait_seconds)
                recipient.attempts += 1
                recipient.last_error = f"Telegram rate limit; waiting {wait_seconds}s"
                await session.commit()
            await asyncio.sleep(wait_seconds)
            async with async_session_maker() as session:
                job = await session.get(GroupBroadcastJob, job_id)
                if job is not None and job.status == "paused":
                    job.status = "running"
                    job.resume_at = None
                    await session.commit()
            continue
        except (TelegramForbiddenError, TelegramBadRequest) as exc:
            error_text = str(exc).lower()
            # Telegram Forbidden means the bot can no longer post there. A
            # BadRequest is retired only for confirmed missing/kicked chats;
            # other delivery errors remain recorded without disabling a group.
            dead_group = isinstance(exc, TelegramForbiddenError) or any(
                marker in error_text
                for marker in ("chat not found", "bot was kicked", "kicked from the group", "bot is not a member")
            )
            async with async_session_maker() as session:
                recipient = await session.get(GroupBroadcastRecipient, recipient_id)
                if recipient is not None:
                    recipient.status = "failed"
                    recipient.attempts += 1
                    recipient.last_error = str(exc)[:512]
                if dead_group:
                    groups = (await session.scalars(
                        select(Group).where(
                            (Group.id == chat_id) | (Group.telegram_chat_id == chat_id)
                        )
                    )).all()
                    group_ids = [group.id for group in groups]
                    for group in groups:
                        group.is_active = False
                    if group_ids:
                        await session.execute(
                            update(GroupPromotionOptIn)
                            .where(GroupPromotionOptIn.group_id.in_(group_ids))
                            .values(enabled=False)
                        )
                await session.commit()
            await asyncio.sleep(_GROUP_PACING_SECONDS)
        except Exception as exc:
            next_attempt = attempts + 1
            async with async_session_maker() as session:
                recipient = await session.get(GroupBroadcastRecipient, recipient_id)
                if recipient is not None:
                    recipient.attempts = next_attempt
                    recipient.last_error = str(exc)[:512]
                    if next_attempt >= _MAX_TRANSIENT_ATTEMPTS:
                        recipient.status = "failed"
                    await session.commit()
            await asyncio.sleep(_GROUP_PACING_SECONDS)
            if next_attempt < _MAX_TRANSIENT_ATTEMPTS:
                await asyncio.sleep(min(300, 2 ** next_attempt))
        else:
            async with async_session_maker() as session:
                recipient = await session.get(GroupBroadcastRecipient, recipient_id)
                if recipient is not None:
                    recipient.status = "sent"
                    recipient.sent_at = datetime.now(timezone.utc)
                    recipient.last_error = None
                    await session.commit()
            await asyncio.sleep(_GROUP_PACING_SECONDS)

    # The queue runs in its own background task; report completion to the
    # owner only after every recipient has reached a terminal state.
    async with async_session_maker() as session:
        job = await session.get(GroupBroadcastJob, job_id)
        counts = await _group_counts(session, job_id)
        owner_id = job.owner_id if job else None
        retry_count = job.retry_count if job else 0
        started = job.started_at if job else now
        completed = job.completed_at if job else datetime.now(timezone.utc)
    duration = max(0, int((completed - started).total_seconds())) if started else 0
    report = (
        "📣 <b>Group Broadcast Result</b>\\n\\n"
        f"Eligible: <b>{sum(counts.values())}</b>\\n"
        f"Sent: <b>{counts.get('sent', 0)}</b>\\n"
        f"Failed: <b>{counts.get('failed', 0)}</b>\\n"
        f"Pending: <b>{counts.get('pending', 0)}</b>\\n"
        f"Rate-limit waits: <b>{retry_count}</b>\\n"
        f"Duration: <b>{duration}s</b>"
    )
    if owner_id is not None:
        try:
            await bot.send_message(owner_id, report, parse_mode="HTML")
        except Exception as exc:
            logger.warning(
                "Group broadcast finished but owner report could not be delivered",
                job_id=job_id,
                error=str(exc),
            )


async def sync_paid_campaign_completion(bot):
    """Notify advertisers only after every queue attached to a campaign is complete."""
    async with _completion_lock:
        async with async_session_maker() as session:
            campaigns = (await session.scalars(
                select(PaidBroadcastCampaign).where(
                    PaidBroadcastCampaign.status.in_(("approved", "running", "completed")),
                    PaidBroadcastCampaign.completion_notified.is_(False),
                ).order_by(PaidBroadcastCampaign.id.asc()).limit(50)
            )).all()
            snapshots = []
            for campaign in campaigns:
                group_job = await session.get(GroupBroadcastJob, campaign.group_job_id) if campaign.group_job_id else None
                dm_job = await session.get(DMBroadcastJob, campaign.dm_job_id) if campaign.dm_job_id else None
                group_done = campaign.group_job_id is None or (group_job is not None and group_job.status == "completed")
                dm_done = campaign.dm_job_id is None or (dm_job is not None and dm_job.status == "completed")
                if group_done and dm_done:
                    campaign.status = "completed"
                    campaign.completed_at = datetime.now(timezone.utc)
                    snapshots.append({
                        "id": campaign.id,
                        "advertiser_id": campaign.advertiser_id,
                        "group_job_id": campaign.group_job_id,
                        "dm_job_id": campaign.dm_job_id,
                    })
            await session.commit()

        for item in snapshots:
            async with async_session_maker() as session:
                campaign = await session.get(PaidBroadcastCampaign, item["id"])
                if campaign is None or campaign.completion_notified:
                    continue
                group_counts = await _group_counts(session, item["group_job_id"]) if item["group_job_id"] else {}
                dm_counts = await _dm_counts(session, item["dm_job_id"]) if item["dm_job_id"] else {}
                text = (
                    "✅ <b>Your ALEXA paid broadcast is complete.</b>\n\n"
                    f"Groups sent: <b>{group_counts.get('sent', 0)}</b> · "
                    f"Failed: <b>{group_counts.get('failed', 0)}</b>\n"
                    f"DMs sent: <b>{dm_counts.get('sent', 0)}</b> · "
                    f"Failed: <b>{dm_counts.get('failed', 0)}</b>"
                )
                advertiser_id = campaign.advertiser_id
            try:
                await bot.send_message(advertiser_id, text, parse_mode="HTML")
            except Exception as exc:
                logger.warning("Paid campaign completed but advertiser notification failed", campaign_id=item["id"], error=str(exc))
                continue
            async with async_session_maker() as session:
                campaign = await session.get(PaidBroadcastCampaign, item["id"])
                if campaign is not None:
                    campaign.completion_notified = True
                    await session.commit()


async def _dm_counts(session, job_id: int):
    rows = (await session.execute(
        select(DMBroadcastRecipient.status, func.count(DMBroadcastRecipient.id))
        .where(DMBroadcastRecipient.job_id == job_id)
        .group_by(DMBroadcastRecipient.status)
    )).all()
    return {status: count for status, count in rows}


async def group_broadcast_worker(bot):
    """Resume durable group jobs on startup and process one campaign at a time."""
    while True:
        try:
            async with async_session_maker() as session:
                job_id = await session.scalar(
                    select(GroupBroadcastJob.id)
                    .where(GroupBroadcastJob.status.in_(("queued", "running", "paused")))
                    .order_by(GroupBroadcastJob.id.asc()).limit(1)
                )
            if job_id is None:
                await sync_paid_campaign_completion(bot)
                await asyncio.sleep(5)
                continue
            await _run_group_job(bot, job_id)
            await sync_paid_campaign_completion(bot)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Paid group broadcast worker iteration failed", error=str(exc))
            await asyncio.sleep(5)


def start_group_broadcast_worker(bot):
    global _worker_task
    if _worker_task is None or _worker_task.done():
        _worker_task = asyncio.create_task(group_broadcast_worker(bot), name="paid-group-broadcast-worker")
    return _worker_task
