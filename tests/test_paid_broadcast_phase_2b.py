"""Regression tests for paid broadcast campaign queues and opt-out handling."""
import os
import tempfile
import unittest

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.database.models import (
    Base, Group, GroupPromotionOptIn, PaidBroadcastCampaign,
    GroupBroadcastJob, GroupBroadcastRecipient, GroupBroadcastCampaign,
    User, PaidAdsDMOptOut, DMBroadcastJob, DMBroadcastRecipient,
)
from bot.services.group_broadcast import enqueue_group_broadcast, _GROUP_PACING_SECONDS
from bot.services.dm_broadcast import enqueue_dm_broadcast


class PaidBroadcastQueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{self.path}")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def asyncTearDown(self):
        await self.engine.dispose()
        os.unlink(self.path)

    async def _campaign(self, session, package="groups"):
        row = PaidBroadcastCampaign(
            advertiser_id=901, owner_id=77, package=package,
            source_chat_id=901, source_message_id=500,
            status="running",
        )
        session.add(row)
        await session.flush()
        return row

    async def test_group_queue_targets_only_active_explicitly_opted_in_groups(self):
        async with self.sessions() as session:
            campaign = await self._campaign(session)
            session.add_all([
                Group(id=-1001, telegram_chat_id=-1001001, title="Opted in", is_active=True),
                Group(id=-1002, telegram_chat_id=-1001002, title="No consent", is_active=True),
                Group(id=-1003, telegram_chat_id=-1001003, title="Inactive", is_active=False),
                Group(id=-1004, telegram_chat_id=-1001001, title="Duplicate Telegram target", is_active=True),
            ])
            await session.flush()
            session.add_all([
                GroupPromotionOptIn(group_id=-1001, enabled=True, enabled_by=1),
                GroupPromotionOptIn(group_id=-1002, enabled=False, enabled_by=1),
                GroupPromotionOptIn(group_id=-1003, enabled=True, enabled_by=1),
                GroupPromotionOptIn(group_id=-1004, enabled=True, enabled_by=1),
            ])
            await session.commit()

            job_id, count = await enqueue_group_broadcast(
                session, campaign.id, 77, 901, 500
            )
            rows = (await session.scalars(
                select(GroupBroadcastRecipient)
                .where(GroupBroadcastRecipient.job_id == job_id)
                .order_by(GroupBroadcastRecipient.chat_id)
            )).all()
            job = await session.get(GroupBroadcastJob, job_id)

            self.assertEqual(count, 1)
            self.assertEqual([row.chat_id for row in rows], [-1001001])
            self.assertEqual(job.status, "queued")
            self.assertEqual(job.source_message_id, 500)

    async def test_group_queue_is_restart_safe_and_paced(self):
        self.assertEqual(_GROUP_PACING_SECONDS, 1.5)
        async with self.sessions() as session:
            campaign = await self._campaign(session)
            job_id, _ = await enqueue_group_broadcast(
                session, campaign.id, 77, 901, 501
            )
        async with self.sessions() as reopened:
            job = await reopened.get(GroupBroadcastJob, job_id)
            self.assertIsNotNone(job)
            self.assertEqual(job.status, "queued")
            self.assertEqual(job.source_message_id, 501)

    async def test_dm_queue_skips_opted_out_banned_unstarted_and_bot_users(self):
        async with self.sessions() as session:
            session.add_all([
                User(id=1001, first_name="Eligible", dm_started=True, is_banned=False, is_bot=False),
                User(id=1002, first_name="Opted out", dm_started=True, is_banned=False, is_bot=False),
                User(id=1003, first_name="Unstarted", dm_started=False, is_banned=False, is_bot=False),
                User(id=1004, first_name="Banned", dm_started=True, is_banned=True, is_bot=False),
                User(id=1005, first_name="Bot", dm_started=True, is_banned=False, is_bot=True),
            ])
            session.add(PaidAdsDMOptOut(user_id=1002))
            await session.commit()

            job_id, count = await enqueue_dm_broadcast(session, 77, 77, 900)
            rows = (await session.scalars(
                select(DMBroadcastRecipient).where(DMBroadcastRecipient.job_id == job_id)
            )).all()

            self.assertEqual(count, 1)
            self.assertEqual([row.user_id for row in rows], [1001])

    async def test_dm_queue_can_be_staged_without_committing_for_combo_atomicity(self):
        async with self.sessions() as session:
            session.add(User(id=2001, first_name="Eligible", dm_started=True, is_banned=False, is_bot=False))
            await session.commit()
            job_id, count = await enqueue_dm_broadcast(
                session, 77, 77, 901, commit=False
            )
            self.assertEqual(count, 1)
            self.assertIsNotNone(await session.get(DMBroadcastJob, job_id))
            await session.rollback()
        async with self.sessions() as reopened:
            self.assertIsNone(await reopened.get(DMBroadcastJob, job_id))

    def test_campaign_charge_id_is_unique_and_nullable_for_owner_bypass(self):
        column = PaidBroadcastCampaign.__table__.c.payment_charge_id
        self.assertTrue(column.unique)
        self.assertTrue(column.nullable)


if __name__ == "__main__":
    unittest.main()
