"""Shared safe HTML formatting for player names and profile cosmetics."""
from html import escape


def format_coin_currency(amount: int) -> str:
    """Format virtual-coin amounts for display only; never changes stored values."""
    value = max(0, int(amount or 0))
    if value < 1_000:
        return f"${value:,}"
    divisor, suffix = (1_000_000_000, "B") if value >= 1_000_000_000 else ((1_000_000, "M") if value >= 1_000_000 else (1_000, "K"))
    whole, remainder = divmod(value, divisor)
    tenths = (remainder * 10) // divisor
    return f"${whole}.{tenths}{suffix}" if tenths else f"${whole}{suffix}"

_EMOJI_FALLBACKS = {
    "6215389350344005342": "👑", "6229015181335204499": "🎁",
    "6226691857431139282": "🎁", "6221996616363022467": "🔠",
    "6238033375706224561": "🦊", "6237870772539364990": "🍭",
    "5348397171685227530": "🫦", "5348238494118477015": "📍",
    "5348493271578475946": "📍", "5348312719743286240": "🧸",
    "5348191743399458572": "🎁", "5348581576106079365": "🎁",
    "5348526544690115921": "🐈‍⬛", "5348464349268702259": "🐍",
    "5348378097735467106": "💐", "6264961759795221684": "👁",
}

def format_display_name(user, game_profile=None, *, emoji_id=None, fallback=None, link=True):
    """Escape the name and append the equipped Telegram custom emoji."""
    name = escape(getattr(user, "first_name", None) or "Player")
    uid = getattr(user, "id", None)
    if link and uid:
        name = "<a href=\"tg://user?id=" + str(int(uid)) + "\">" + name + "</a>"
    equipped = emoji_id or getattr(game_profile, "equipped_emoji_id", None)
    if equipped:
        fallback = fallback or _EMOJI_FALLBACKS.get(str(equipped), "✨")
        name += " <tg-emoji emoji-id=\"" + escape(str(equipped), quote=True) + "\">" + fallback + "</tg-emoji>"
    return name

def format_active_title(game_profile):
    title = getattr(game_profile, "equipped_title", None) if game_profile else None
    return " <b>[" + escape(str(title)) + "]</b>" if title else ""
