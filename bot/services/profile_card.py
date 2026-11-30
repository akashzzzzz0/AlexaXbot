"""Animated Telegram profile-card rendering for Alexa game profiles."""
from __future__ import annotations

from io import BytesIO
import math

from PIL import Image, ImageDraw, ImageFont


WIDTH, HEIGHT = 900, 520
FRAME_COUNT = 12


def _font(size: int, bold: bool = False):
    candidates = (
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else
         "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",
    )
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _cover_avatar(raw: bytes | None, size: int = 214) -> Image.Image:
    if raw:
        try:
            with Image.open(BytesIO(raw)) as source:
                avatar = source.convert("RGB")
                side = min(avatar.size)
                left = (avatar.width - side) // 2
                top = (avatar.height - side) // 2
                avatar = avatar.crop((left, top, left + side, top + side))
                avatar = avatar.resize((size, size), Image.Resampling.LANCZOS)
        except (OSError, ValueError):
            raw = None
    if not raw:
        avatar = Image.new("RGB", (size, size), (35, 39, 50))
        draw = ImageDraw.Draw(avatar)
        draw.ellipse((size * .31, size * .18, size * .69, size * .56), fill=(185, 190, 202))
        draw.rounded_rectangle((size * .19, size * .55, size * .81, size * 1.12),
                               radius=int(size * .25), fill=(185, 190, 202))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    avatar.putalpha(mask)
    return avatar


def render_animated_profile_card(*, name: str, tier: str, balance: str,
                                 level: int, kills: int, deaths: int,
                                 rank: int, avatar_bytes: bytes | None = None) -> bytes:
    """Return a compact looping GIF; no user data is persisted by the renderer."""
    avatar = _cover_avatar(avatar_bytes)
    frames = []
    title_font = _font(34, True)
    name_font = _font(30, True)
    label_font = _font(18)
    value_font = _font(25, True)
    small_font = _font(16)

    for frame_no in range(FRAME_COUNT):
        phase = frame_no / FRAME_COUNT * math.tau
        image = Image.new("RGB", (WIDTH, HEIGHT), (9, 12, 20))
        pixels = image.load()
        for y in range(HEIGHT):
            blend = y / HEIGHT
            color = (int(12 + 8 * blend), int(17 + 9 * blend), int(29 + 15 * blend))
            for x in range(WIDTH):
                pixels[x, y] = color

        draw = ImageDraw.Draw(image, "RGBA")
        # Subtle moving gold particles keep the card animated without clutter.
        for i in range(28):
            x = int((i * 137 + frame_no * (5 + i % 3)) % WIDTH)
            y = int((i * 71 + frame_no * (3 + i % 2)) % HEIGHT)
            alpha = 65 + int(55 * (0.5 + 0.5 * math.sin(phase + i)))
            radius = 1 + (i % 3)
            draw.ellipse((x-radius, y-radius, x+radius, y+radius),
                         fill=(238, 190, 85, alpha))

        draw.rounded_rectangle((18, 18, WIDTH-18, HEIGHT-18), radius=34,
                               outline=(190, 145, 58, 210), width=3)
        draw.rounded_rectangle((34, 34, WIDTH-34, HEIGHT-34), radius=27,
                               outline=(255, 224, 155, 55), width=1)
        draw.text((300, 68), "ALEXA PLAYER PROFILE", font=small_font,
                  fill=(226, 195, 125, 255))
        draw.text((300, 103), name[:22], font=name_font, fill=(250, 247, 238, 255))
        draw.text((300, 153), f"{tier.upper()} TIER", font=title_font,
                  fill=(242, 195, 86, 255))

        # Pulsing ring is the primary animation.
        pulse = int(5 + 4 * (0.5 + 0.5 * math.sin(phase)))
        cx, cy = 160, 255
        draw.ellipse((cx-118-pulse, cy-118-pulse, cx+118+pulse, cy+118+pulse),
                     outline=(246, 190, 75, 100), width=5)
        draw.ellipse((cx-112, cy-112, cx+112, cy+112),
                     outline=(255, 220, 135, 255), width=5)
        image.paste(avatar, (cx-107, cy-107), avatar)

        cards = [
            ("BALANCE", balance),
            ("LEVEL", str(level)),
            ("KILLS", str(kills)),
            ("DEFEATS", str(deaths)),
            ("GLOBAL RANK", f"#{rank}"),
        ]
        positions = [(300, 230), (590, 230), (300, 340), (590, 340), (445, 430)]
        for (label, value), (x, y) in zip(cards, positions):
            draw.rounded_rectangle((x, y, x+245, y+82), radius=17,
                                   fill=(255, 255, 255, 13),
                                   outline=(208, 166, 85, 105), width=2)
            draw.text((x+17, y+11), label, font=small_font,
                      fill=(190, 194, 205, 255))
            draw.text((x+17, y+37), value[:18], font=value_font,
                      fill=(255, 225, 164, 255))

        frames.append(image.convert("P", palette=Image.Palette.ADAPTIVE, colors=128))

    output = BytesIO()
    frames[0].save(output, format="GIF", save_all=True, append_images=frames[1:],
                   duration=120, loop=0, optimize=True, disposal=2)
    return output.getvalue()
