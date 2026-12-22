import unittest

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.config import settings
from bot.database.models import Base, Referral, User, Wallet
from bot.services.economy_service import get_or_create_wallet, process_referral


class VirtualEconomyReferralTests(unittest.IsolatedAsyncioTestCase):
    async def test_referral_rewards_virtual_coins_once_and_keeps_referral_record(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                session.add_all([
                    User(id=910001, first_name="Inviter"),
                    User(id=910002, first_name="New member"),
                ])
                await session.flush()
                wallet = await get_or_create_wallet(session, 910001)
                starting_balance = wallet.balance

                self.assertTrue(await process_referral(session, 910001, 910002))
                await session.commit()

                wallet = await session.scalar(select(Wallet).where(Wallet.user_id == 910001))
                referral = await session.scalar(select(Referral).where(Referral.referred_id == 910002))
                self.assertIsNotNone(wallet)
                await session.refresh(wallet)
                self.assertEqual(wallet.balance, starting_balance + settings.REFERRAL_REWARD)
                self.assertIsNotNone(referral)
                self.assertTrue(referral.reward_given)
                self.assertFalse(await process_referral(session, 910001, 910002))
        finally:
            await engine.dispose()
