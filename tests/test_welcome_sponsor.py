import unittest
from datetime import datetime, timedelta, timezone

from aiogram.types import User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.database.models import Base, WelcomeSponsorAd, GlobalWelcomeConfig
from bot.handlers.welcome_sponsor import (
    _parse_ad_submission, _activate_ad, active_welcome_sponsor,
    build_welcome_markup,
)


class WelcomeSponsorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(WelcomeSponsorAd.__table__.create)
            await connection.run_sync(GlobalWelcomeConfig.__table__.create)
        self.factory = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self):
        await self.engine.dispose()

    def test_submission_parser_validates_fields(self):
        self.assertEqual(
            _parse_ad_submission("Sponsor | https://example.com/ad | 7 | @client"),
            ("Sponsor", "https://example.com/ad", 7, "@client"),
        )
        self.assertIsNone(_parse_ad_submission(" | https://example.com | 7 | @client"))
        self.assertIsNone(_parse_ad_submission("Sponsor | http://example.com | 7 | @client"))
        self.assertIsNone(_parse_ad_submission("Sponsor | https://example.com | 0 | @client"))

    async def test_active_query_ignores_expired_and_pending_ads(self):
        async with self.factory() as session:
            now = datetime.now(timezone.utc)
            session.add_all([
                WelcomeSponsorAd(title="Expired", url="https://expired.example", status="active",
                                 expiry=now - timedelta(seconds=1)),
                WelcomeSponsorAd(title="Pending", url="https://pending.example", status="pending"),
                WelcomeSponsorAd(title="Live", url="https://live.example", status="active",
                                 expiry=now + timedelta(days=1)),
            ])
            await session.commit()
            row = await active_welcome_sponsor(session)
            self.assertEqual((row.title, row.url), ("Live", "https://live.example"))

    async def test_activation_replaces_previous_active_row(self):
        async with self.factory() as session:
            await _activate_ad(
                session, title="Old", url="https://old.example", days=1,
                username="@old",
            )
            new = await _activate_ad(
                session, title="New", url="https://new.example", days=7,
                username="@new",
            )
            old = await session.scalar(select(WelcomeSponsorAd).where(WelcomeSponsorAd.title == "Old"))
            self.assertEqual(old.status, "replaced")
            self.assertEqual(new.status, "active")
            expiry = new.expiry
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            self.assertGreater(expiry, datetime.now(timezone.utc))

    async def test_welcome_markup_has_sponsor_above_permanent_add_button(self):
        class FakeBot:
            async def get_me(self):
                return User(id=1, is_bot=True, first_name="Alexa", username="AlexaSuper_Bot")
        async with self.factory() as session:
            await _activate_ad(
                session, title="Sponsor", url="https://sponsor.example", days=1,
                username="@client",
            )
            markup = await build_welcome_markup(FakeBot(), session)
            buttons = [button for row in markup.inline_keyboard for button in row]
            self.assertEqual([button.text for button in buttons], ["Sponsor", "➕ Add Alexa to Your Group"])
            self.assertEqual(buttons[0].url, "https://sponsor.example")
            self.assertEqual(buttons[1].url, "https://t.me/AlexaSuper_Bot?startgroup=true")

    async def test_custom_button_is_added_without_replacing_permanent_button(self):
        class FakeBot:
            async def get_me(self):
                return User(id=1, is_bot=True, first_name="Alexa", username="AlexaSuper_Bot")
        async with self.factory() as session:
            session.add(GlobalWelcomeConfig(
                id=1, button_text="Visit Website", button_url="https://example.com"
            ))
            await session.commit()
            markup = await build_welcome_markup(FakeBot(), session)
            buttons = [button for row in markup.inline_keyboard for button in row]
            self.assertEqual(
                [button.text for button in buttons],
                ["Visit Website", "➕ Add Alexa to Your Group"],
            )
            self.assertEqual(buttons[0].url, "https://example.com")
            self.assertTrue(buttons[1].url.endswith("?startgroup=true"))

    async def test_welcome_markup_keeps_permanent_button_without_sponsor(self):
        class FakeBot:
            async def get_me(self):
                return User(id=1, is_bot=True, first_name="Alexa", username="AlexaSuper_Bot")
        async with self.factory() as session:
            markup = await build_welcome_markup(FakeBot(), session)
            buttons = [button for row in markup.inline_keyboard for button in row]
            self.assertEqual(len(buttons), 1)
            self.assertEqual(buttons[0].text, "➕ Add Alexa to Your Group")


if __name__ == "__main__":
    unittest.main()
