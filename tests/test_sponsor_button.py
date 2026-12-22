import unittest
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.database.models import SponsorButton
from bot.handlers.start import _active_sponsor_button
from bot.keyboards.main_menu import main_menu_kb


class SponsorButtonTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_unexpired_sponsor_button_is_selected(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as connection:
                await connection.run_sync(SponsorButton.__table__.create)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                now = datetime.now(timezone.utc)
                session.add_all([
                    SponsorButton(title="Expired", url="https://expired.example", expiry=now - timedelta(minutes=1)),
                    SponsorButton(title="Active", url="https://active.example", expiry=now + timedelta(days=1)),
                ])
                await session.commit()
                active = await _active_sponsor_button(session)
                self.assertIsNotNone(active)
                self.assertEqual(active.title, "Active")
                self.assertEqual(active.url, "https://active.example")
        finally:
            await engine.dispose()

    def test_start_menu_has_vip_paid_ads_and_optional_sponsor_url(self):
        markup = main_menu_kb(None, sponsor_title="Sponsor", sponsor_url="https://sponsor.example")
        buttons = [button for row in markup.inline_keyboard for button in row]
        by_text = {button.text: button for button in buttons}
        self.assertEqual(by_text["💎 VIP Companion"].callback_data, "vip:open")
        self.assertEqual(by_text["📢 Paid Ads / Promote"].callback_data, "paid_ads_info")
        self.assertEqual(by_text["Sponsor"].url, "https://sponsor.example")
