"""Animated Telegram profile-card rendering for Alexa game profiles."""
from __future__ import annotations

from io import BytesIO
import math
import re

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


def _render_cosmetic_avatar(code: str, size: int = 214) -> Image.Image:
    """Draw a game avatar without changing the player's Telegram profile photo."""
    image = Image.new("RGBA", (size, size), (18, 24, 38, 255))
    draw = ImageDraw.Draw(image)
    palette = {
        "astral_avatar": ((56, 48, 112), (174, 151, 255), (238, 224, 255)),
        "cyber_avatar": ((18, 66, 91), (62, 220, 245), (220, 250, 255)),
        "royal_avatar": ((92, 61, 24), (235, 190, 86), (255, 238, 184)),
        "event_royal_avatar": ((92, 61, 24), (255, 215, 112), (255, 242, 196)),
        "shadow_assassin": ((30, 28, 48), (132, 112, 190), (222, 216, 240)),
        "celestial_queen": ((72, 48, 105), (239, 190, 255), (255, 230, 242)),
        "storm_knight": ((25, 50, 76), (94, 190, 255), (215, 239, 255)),
        "arcane_mage": ((58, 38, 91), (184, 132, 255), (242, 222, 255)),
    }
    bg, accent, skin = palette.get(code, ((42, 49, 67), (215, 174, 92), (224, 194, 158)))
    draw.ellipse((4, 4, size-4, size-4), fill=bg, outline=accent, width=8)
    draw.ellipse((size*.29, size*.17, size*.71, size*.62), fill=skin, outline=accent, width=4)
    draw.rounded_rectangle((size*.18, size*.55, size*.82, size*.99), radius=int(size*.24), fill=accent)
    draw.ellipse((size*.40, size*.43, size*.44, size*.47), fill=bg)
    draw.ellipse((size*.56, size*.43, size*.60, size*.47), fill=bg)
    if code == "cyber_avatar":
        draw.rounded_rectangle((size*.24, size*.34, size*.76, size*.51), radius=12, outline=(210,255,255), width=5)
    elif code == "royal_avatar":
        draw.polygon([(size*.27,size*.31),(size*.34,size*.13),(size*.46,size*.25),(size*.56,size*.12),(size*.72,size*.31)], fill=accent)
    else:
        import math
        for angle in range(0, 360, 45):
            px = size/2 + math.cos(math.radians(angle))*size*.43
            py = size/2 + math.sin(math.radians(angle))*size*.43
            draw.ellipse((px-4, py-4, px+4, py+4), fill=(240,225,255))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size-1, size-1), fill=255)
    image.putalpha(mask)
    return image


def render_animated_profile_card(*, name: str, tier: str, balance: str,
                                 level: int, kills: int, deaths: int,
                                 rank: int, avatar_bytes: bytes | None = None,
                                 equipped_items: list[dict] | None = None) -> bytes:
    """Return a compact looping GIF; no user data is persisted by the renderer."""
    avatar = _cover_avatar(avatar_bytes)
    equipped_items = equipped_items or []
    by_category = {str(item.get("category", "")).lower(): item for item in equipped_items}
    frame_item = by_category.get("frames")
    pet_item = by_category.get("pets")
    avatar_item = by_category.get("avatars")
    badge_item = by_category.get("badges")
    title_item = by_category.get("titles")
    background_item = by_category.get("backgrounds")
    effect_item = by_category.get("effects")
    emote_item = by_category.get("emotes")
    def safe_item_name(item, fallback):
        value = str((item or {}).get("name", fallback))
        value = re.sub(r"^[^A-Za-z0-9]+", "", value)
        return value[:15] or fallback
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

        # Equipped background changes the card accent while preserving the established VIP layout.
        accent = (190, 145, 58)
        background_code = str((background_item or {}).get("code", "")).lower()
        if "neon" in background_code or "blue" in background_code:
            accent = (75, 165, 245)
        elif "purple" in background_code or "galaxy" in background_code:
            accent = (164, 112, 235)
        elif "emerald" in background_code or "green" in background_code:
            accent = (75, 190, 135)
        elif "crimson" in background_code or "red" in background_code:
            accent = (220, 85, 85)
        elif "aurora" in background_code:
            accent = (80, 205, 190)
        elif "dragon" in background_code or "crystal" in background_code:
            accent = (115, 160, 235)
        elif "moonlit" in background_code:
            accent = (150, 165, 230)
        draw.rounded_rectangle((18, 18, WIDTH-18, HEIGHT-18), radius=34,
                               outline=(*accent, 225), width=4)
        draw.rounded_rectangle((34, 34, WIDTH-34, HEIGHT-34), radius=27,
                               outline=(255, 224, 155, 55), width=1)
        draw.text((300, 68), "ALEXA PLAYER PROFILE", font=small_font,
                  fill=(226, 195, 125, 255))
        draw.text((300, 103), name[:22], font=name_font, fill=(250, 247, 238, 255))
        draw.text((300, 153), f"{tier.upper()} TIER", font=title_font,
                  fill=(*accent, 255))
        if title_item:
            draw.text((302, 193), safe_item_name(title_item, "Title"),
                      font=small_font, fill=(235, 220, 190, 255))

        # Pulsing ring is the primary animation.
        pulse = int(5 + 4 * (0.5 + 0.5 * math.sin(phase)))
        cx, cy = 160, 255
        draw.ellipse((cx-118-pulse, cy-118-pulse, cx+118+pulse, cy+118+pulse),
                     outline=(246, 190, 75, 100), width=5)
        frame_code = str((frame_item or {}).get("code", "")).lower()
        frame_color = accent if frame_item else (255, 220, 135)
        if "silver" in frame_code or "chrome" in frame_code:
            frame_color = (190, 205, 220)
        elif "purple" in frame_code:
            frame_color = (185, 130, 245)
        elif "blue" in frame_code or "neon" in frame_code or "diamond" in frame_code:
            frame_color = (85, 185, 255)
        elif "crimson" in frame_code:
            frame_color = (220, 85, 105)
        elif "aurora" in frame_code:
            frame_color = (90, 210, 180)
        elif "obsidian" in frame_code:
            frame_color = (155, 160, 185)
        draw.ellipse((cx-112, cy-112, cx+112, cy+112),
                     outline=(*frame_color, 255), width=7 if frame_item else 5)
        if avatar_item:
            avatar = _render_cosmetic_avatar(str(avatar_item.get("code", "")), 214)
        image.paste(avatar, (cx-107, cy-107), avatar)

        # Equipped pet and badge appear as compact chips beneath the avatar.
        if pet_item:
            draw.rounded_rectangle((45, 385, 275, 440), radius=18,
                                   fill=(24, 30, 43, 235), outline=(*accent, 210), width=2)
            # Species-specific companion emblem; independent of font emoji support.
            pet_code = str((pet_item or {}).get("code", "")).lower()
            bob = int(2 * math.sin(phase * 2))
            px, py = 74, 412 + bob
            fur = (225, 164, 75, 255)
            if "cat" in pet_code:
                fur = (218, 222, 232, 255)
                draw.polygon([(px-16,py-5),(px-14,py-24),(px-1,py-13)], fill=fur)
                draw.polygon([(px+1,py-13),(px+15,py-25),(px+16,py-4)], fill=fur)
                draw.ellipse((px-17,py-15,px+17,py+16), fill=fur)
                draw.ellipse((px-8,py-4,px-5,py-1), fill=(20,25,34,255))
                draw.ellipse((px+5,py-4,px+8,py-1), fill=(20,25,34,255))
            elif "lion" in pet_code:
                draw.ellipse((px-20,py-23,px+20,py+19), fill=(171,103,37,255))
                draw.ellipse((px-13,py-16,px+13,py+13), fill=(235,183,104,255))
                draw.ellipse((px-7,py-5,px-4,py-2), fill=(30,24,20,255))
                draw.ellipse((px+4,py-5,px+7,py-2), fill=(30,24,20,255))
            elif "tiger" in pet_code or "leopard" in pet_code:
                fur = (221,151,61,255)
                draw.ellipse((px-17,py-18,px+17,py+17), fill=fur)
                for stripe_x in (px-10,px,px+10):
                    draw.line((stripe_x-3,py-14,stripe_x+2,py-4), fill=(48,35,27,255), width=3)
                draw.ellipse((px-7,py-3,px-4,py), fill=(25,22,20,255))
                draw.ellipse((px+4,py-3,px+7,py), fill=(25,22,20,255))
            elif "owl" in pet_code:
                draw.ellipse((px-18,py-19,px+18,py+17), fill=(135,104,77,255))
                draw.ellipse((px-13,py-9,px-1,py+4), fill=(245,231,194,255))
                draw.ellipse((px+1,py-9,px+13,py+4), fill=(245,231,194,255))
                draw.ellipse((px-8,py-5,px-4,py-1), fill=(20,22,28,255))
                draw.ellipse((px+4,py-5,px+8,py-1), fill=(20,22,28,255))
                draw.polygon([(px-3,py+3),(px+3,py+3),(px,py+9)], fill=(229,164,58,255))
            elif "dragon" in pet_code:
                fur = (93,157,150,255)
                draw.polygon([(px-13,py-8),(px-20,py-25),(px-3,py-15)], fill=fur)
                draw.polygon([(px+4,py-15),(px+20,py-25),(px+13,py-7)], fill=fur)
                draw.ellipse((px-16,py-17,px+16,py+17), fill=fur)
                draw.polygon([(px-3,py+3),(px+3,py+3),(px,py+9)], fill=(238,180,90,255))
            elif "rabbit" in pet_code:
                fur = (229,222,215,255)
                draw.ellipse((px-13,py-31,px-2,py+1), fill=fur)
                draw.ellipse((px+2,py-31,px+13,py+1), fill=fur)
                draw.ellipse((px-16,py-13,px+16,py+18), fill=fur)
                draw.ellipse((px-7,py-2,px-4,py+1), fill=(30,24,24,255))
                draw.ellipse((px+4,py-2,px+7,py+1), fill=(30,24,24,255))
            elif "panda" in pet_code:
                fur = (238,238,232,255)
                draw.ellipse((px-17,py-18,px+17,py+17), fill=fur)
                draw.ellipse((px-16,py-19,px-6,py-9), fill=(35,35,39,255))
                draw.ellipse((px+6,py-19,px+16,py-9), fill=(35,35,39,255))
                draw.ellipse((px-10,py-6,px-2,py+3), fill=(35,35,39,255))
                draw.ellipse((px+2,py-6,px+10,py+3), fill=(35,35,39,255))
            elif "fox" in pet_code:
                fur = (220,126,56,255)
                draw.polygon([(px-17,py-2),(px-16,py-24),(px-2,py-12)], fill=fur)
                draw.polygon([(px+2,py-12),(px+16,py-24),(px+17,py-2)], fill=fur)
                draw.ellipse((px-16,py-14,px+16,py+17), fill=fur)
                draw.polygon([(px-8,py+5),(px+8,py+5),(px,py+14)], fill=(247,226,194,255))
            else:
                fur = (143,157,177,255) if "wolf" in pet_code or "husky" in pet_code else (*accent,255)
                draw.polygon([(px-17,py-5),(px-14,py-25),(px-1,py-13)], fill=fur)
                draw.polygon([(px+1,py-13),(px+14,py-25),(px+17,py-5)], fill=fur)
                draw.ellipse((px-17,py-17,px+17,py+17), fill=fur)
                draw.polygon([(px-8,py+3),(px+8,py+3),(px,py+13)], fill=(238,225,207,255))
            draw.text((103, 401), f"PET: {safe_item_name(pet_item, 'Pet')}",
                      font=small_font, fill=(250, 242, 225, 255))
        if badge_item:
            draw.rounded_rectangle((45, 450, 275, 495), radius=15,
                                   fill=(24, 30, 43, 235), outline=(238, 190, 85, 220), width=2)
            draw.ellipse((58, 456, 87, 485), fill=(238, 190, 85, 255),
                         outline=(255, 232, 170, 255), width=2)
            draw.polygon([(63, 480), (69, 493), (74, 481)], fill=(205, 145, 45, 255))
            draw.polygon([(75, 481), (81, 493), (84, 478)], fill=(205, 145, 45, 255))
            draw.text((103, 463), f"BADGE: {safe_item_name(badge_item, 'Badge')}",
                      font=small_font, fill=(255, 225, 164, 255))
        if emote_item:
            emote_icon = str(emote_item.get("icon", "✨"))[:4]
            draw.rounded_rectangle((620, 430, 850, 490), radius=18,
                                   fill=(24, 30, 43, 235), outline=(*accent, 220), width=2)
            draw.text((638, 439), emote_icon, font=_font(32, True), fill=(255, 225, 164, 255))
            draw.text((686, 450), safe_item_name(emote_item, "Emote"),
                      font=small_font, fill=(250, 242, 225, 255))

        if effect_item:
            for i in range(12):
                ex = int((cx - 120 + i * 21 + frame_no * 3) % WIDTH)
                ey = int((cy - 120 + i * 17 + frame_no * 2) % HEIGHT)
                draw.ellipse((ex, ey, ex+3, ey+3), fill=(*accent, 190))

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
