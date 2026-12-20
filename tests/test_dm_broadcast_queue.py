"""Regression tests for the persistent owner DM broadcast queue."""
import os
import tempfile
import unittest

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.database.models import Base, DMBroadcastJob, DMBroadcastRecipient, User
from bot.services.dm_broadcast import enqueue_dm_broadcast


class DMBroadcastQueueTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_enqueue_snapshots_only_started_non_banned_dm_users(self):
        async with self.sessions() as session:
            session.add_all([
                User(id=1001, first_name="Eligible", dm_started=True, is_banned=False),
                User(id=1002, first_name="Never started", dm_started=False, is_banned=False),
                User(id=1003, first_name="Banned", dm_started=True, is_banned=True),
            ])
            await session.commit()

            job_id, count = await enqueue_dm_broadcast(
                session, owner_id=77, source_chat_id=77, source_message_id=9001
            )

            rows = (await session.scalars(
                select(DMBroadcastRecipient)
                .where(DMBroadcastRecipient.job_id == job_id)
                .order_by(DMBroadcastRecipient.user_id)
            )).all()
            job = await session.get(DMBroadcastJob, job_id)

            self.assertEqual(count, 1)
            self.assertEqual([row.user_id for row in rows], [1001])
            self.assertEqual(rows[0].status, "pending")
            self.assertEqual(job.status, "queued")
            self.assertEqual(job.source_message_id, 9001)

    async def test_second_active_job_is_rejected(self):
        async with self.sessions() as session:
            session.add(User(id=2001, first_name="Eligible", dm_started=True, is_banned=False))
            await session.commit()
            await enqueue_dm_broadcast(session, 77, 77, 9001)

            with self.assertRaises(RuntimeError):
                await enqueue_dm_broadcast(session, 77, 77, 9002)


if __name__ == "__main__":
    unittest.main()
