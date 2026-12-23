import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.database.models import Base, Economy, User, Wallet
from bot.config import settings
from bot.services.economy_service import claim_daily_reward


class DailyCoinRewardTests(unittest.IsolatedAsyncioTestCase):
    async def test_daily_reward_range_and_consecutive_streak_bonus(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                session.add(User(id=920001, first_name="Daily test"))
                await session.commit()

                with patch("random.randint", return_value=700):
                    success, amount, next_claim = await claim_daily_reward(session, 920001)
                self.assertTrue(success)
                self.assertEqual(amount, 700)
                self.assertIsNone(next_claim)
                await session.commit()

                economy = await session.scalar(select(Economy).where(Economy.user_id == 920001))
                wallet = await session.scalar(select(Wallet).where(Wallet.user_id == 920001))
                self.assertEqual(economy.streak_days, 1)
                self.assertEqual(wallet.balance, settings.STARTING_BALANCE + 700)

                yesterday = datetime.now(timezone.utc) - timedelta(days=1)
                wallet.last_daily = yesterday - timedelta(hours=1)
                economy.last_streak_date = yesterday
                economy.streak_days = 2
                await session.commit()

                with patch("random.randint", return_value=700):
                    success, amount, next_claim = await claim_daily_reward(session, 920001)
                self.assertTrue(success)
                self.assertEqual(amount, 720)
                await session.commit()
                await session.refresh(economy)
                self.assertEqual(economy.streak_days, 3)
        finally:
            await engine.dispose()


if __name__ == "__main__":
    unittest.main()
