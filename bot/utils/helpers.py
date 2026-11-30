from datetime import datetime, timedelta, timezone
from typing import Optional
import math
from html import escape


def format_duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}s"
    elif seconds < 3600:
        m, s = divmod(seconds, 60)
        return f"{m}m {s}s"
    elif seconds < 86400:
        h, rem = divmod(seconds, 3600)
        m = rem // 60
        return f"{h}h {m}m"
    else:
        d, rem = divmod(seconds, 86400)
        h = rem // 3600
        return f"{d}d {h}h"


def parse_duration(text: str) -> Optional[int]:
    text = text.strip().lower()
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
    if text[-1] in units:
        try:
            return int(text[:-1]) * units[text[-1]]
        except ValueError:
            return None
    try:
        return int(text) * 60
    except ValueError:
        return None


def format_number(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    elif n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def xp_for_level(level: int) -> int:
    """Total lifetime XP required to reach a level.

    Milestones are intentionally demanding; values between milestones are
    linearly interpolated so every level has a clear, increasing target.
    """
    milestones = (
        (1, 0),
        (2, 5_000),
        (3, 15_000),
        (4, 30_000),
        (5, 50_000),
        (10, 200_000),
        (20, 750_000),
        (30, 1_500_000),
        (50, 5_000_000),
        (100, 20_000_000),
    )
    level = max(1, int(level))

    for (low_level, low_xp), (high_level, high_xp) in zip(milestones, milestones[1:]):
        if level <= high_level:
            span = high_level - low_level
            offset = level - low_level
            return low_xp + ((high_xp - low_xp) * offset // span)

    # Continue beyond level 100 using the final milestone's average step.
    low_level, low_xp = milestones[-2]
    high_level, high_xp = milestones[-1]
    step = (high_xp - low_xp) / (high_level - low_level)
    return high_xp + int((level - high_level) * step)


def calculate_level(total_xp: int) -> tuple[int, int, int]:
    level = 1
    while xp_for_level(level + 1) <= total_xp:
        level += 1
    current_level_xp = xp_for_level(level)
    next_level_xp = xp_for_level(level + 1)
    return level, total_xp - current_level_xp, next_level_xp - current_level_xp



COIN_LEVEL_THRESHOLDS = (0, 1_000, 2_500, 4_500, 7_000, 10_000, 14_000, 19_000, 25_000, 32_000)


def calculate_coin_level(total_earned: int) -> tuple[int, int, int]:
    """Return (level, progress within level, coins needed for next level)."""
    earned = max(0, int(total_earned or 0))
    level = 1
    for index, threshold in enumerate(COIN_LEVEL_THRESHOLDS):
        if earned >= threshold:
            level = index + 1
        else:
            break
    current_floor = COIN_LEVEL_THRESHOLDS[level - 1]
    next_floor = COIN_LEVEL_THRESHOLDS[level] if level < len(COIN_LEVEL_THRESHOLDS) else COIN_LEVEL_THRESHOLDS[-1] + 8_000
    return level, earned - current_floor, next_floor - current_floor


def progress_bar(current: int, maximum: int, length: int = 10) -> str:
    if maximum == 0:
        return "░" * length
    filled = int(length * current / maximum)
    return "█" * filled + "░" * (length - filled)


def mention_user(user_id: int, name: str) -> str:
    return f'<a href="tg://user?id={user_id}">{escape(str(name), quote=True)}</a>'


def get_time_until(target: datetime) -> str:
    now = datetime.now(timezone.utc)
    if target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)
    delta = target - now
    if delta.total_seconds() <= 0:
        return "now"
    return format_duration(int(delta.total_seconds()))


def truncate(text: str, max_len: int = 100) -> str:
    return text if len(text) <= max_len else text[:max_len - 3] + "..."


def safe_username(user) -> str:
    if user.username:
        return f"@{user.username}"
    name = user.first_name or ""
    if user.last_name:
        name += f" {user.last_name}"
    return name.strip() or f"User#{user.id}"


PENCE_PER_POUND = 100


def format_gbp(amount: int) -> str:
    """Format stored minor units as virtual pounds (100 pence = £1)."""
    value = int(amount or 0)
    sign = "-" if value < 0 else ""
    value = abs(value)
    return f"{sign}£{value // PENCE_PER_POUND:,}.{value % PENCE_PER_POUND:02d}"


def parse_gbp_amount(value: str) -> int:
    """Parse a user-entered pound amount into integer pence without float math."""
    from decimal import Decimal, InvalidOperation

    try:
        amount = Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        raise ValueError("Invalid pound amount")
    if not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -2:
        raise ValueError("Amount must be positive with at most two decimal places")
    pence = amount * PENCE_PER_POUND
    if pence != pence.to_integral_value():
        raise ValueError("Amount must be representable in pence")
    return int(pence)
