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


if __name__ == "__main__":
    unittest.main()
