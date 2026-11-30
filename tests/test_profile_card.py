"""Tests for Alexa's animated game profile card."""
from io import BytesIO
import unittest

from PIL import Image

from bot.services.profile_card import FRAME_COUNT, render_animated_profile_card


class AnimatedProfileCardTests(unittest.TestCase):
    def test_renderer_returns_looping_animated_gif(self):
        payload = render_animated_profile_card(
            name="Test Player",
            tier="GOLD",
            balance="£12.34",
            level=8,
            kills=42,
            deaths=3,
            rank=2,
        )
        self.assertTrue(payload.startswith(b"GIF"))
        with Image.open(BytesIO(payload)) as image:
            self.assertEqual(image.format, "GIF")
            self.assertEqual(image.n_frames, FRAME_COUNT)
            self.assertEqual(image.size, (900, 520))
            self.assertEqual(image.info.get("loop"), 0)

    def test_renderer_accepts_species_specific_companions(self):
        for code in ("golden_lion", "snow_cat", "tiger_companion", "arctic_fox",
                     "moon_owl", "crystal_dragon", "royal_rabbit", "royal_panda"):
            payload = render_animated_profile_card(
                name="Companion Player", tier="GOLD", balance="£10.00",
                level=4, kills=5, deaths=1, rank=3,
                equipped_items=[{"category": "pets", "code": code, "name": code}],
            )
            with Image.open(BytesIO(payload)) as image:
                self.assertEqual(image.format, "GIF")
                self.assertEqual(image.n_frames, FRAME_COUNT)

    def test_renderer_accepts_avatar_bytes(self):
        avatar = Image.new("RGB", (64, 64), (180, 40, 40))
        buffer = BytesIO()
        avatar.save(buffer, format="PNG")
        payload = render_animated_profile_card(
            name="Avatar Player",
            tier="ROOKIE",
            balance="£0.00",
            level=1,
            kills=0,
            deaths=0,
            rank=1,
            avatar_bytes=buffer.getvalue(),
        )
        with Image.open(BytesIO(payload)) as image:
            self.assertEqual(image.n_frames, FRAME_COUNT)

    def test_renderer_accepts_equipped_shop_cosmetics(self):
        payload = render_animated_profile_card(
            name="Gold Player",
            tier="GOLD",
            balance="£99.00",
            level=20,
            kills=100,
            deaths=4,
            rank=1,
            equipped_items=[
                {"category": "frames", "code": "neon_frame", "name": "Neon Frame"},
                {"category": "pets", "code": "golden_lion", "name": "Golden Lion"},
                {"category": "avatars", "code": "astral_avatar", "name": "Astral Avatar"},
                {"category": "badges", "code": "star_badge", "name": "Star Badge"},
                {"category": "titles", "code": "veteran_title", "name": "Veteran"},
                {"category": "backgrounds", "code": "royal_gold", "name": "Royal Gold"},
                {"category": "effects", "code": "gold_aura", "name": "Gold Aura"},
                {"category": "emotes", "code": "event_royal_emote", "name": "Royal Salute", "icon": "🫡"},
            ],
        )
        with Image.open(BytesIO(payload)) as image:
            self.assertEqual(image.format, "GIF")
            self.assertEqual(image.n_frames, FRAME_COUNT)


if __name__ == "__main__":
    unittest.main()
