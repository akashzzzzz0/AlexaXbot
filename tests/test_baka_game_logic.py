import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from bot.handlers import alexa_games as game


def test_game_scene_collections_have_fifteen_or_more_variants():
    assert len(game._KILL_SCENES) >= 15
    assert len(game._ROB_SUCCESS_SCENES) >= 15
    assert len(game._ROB_FAIL_SCENES) >= 15


def test_robbery_amount_is_a_wallet_percentage_and_never_exceeds_wallet():
    assert game._robbery_amount(10_000, 10) == 1_000
    assert game._robbery_amount(10_000, 30) == 3_000
    assert game._robbery_amount(50, 30) == 15
    assert game._robbery_amount(0, 30) == 0
    assert game._robbery_amount(-100, 30) == 0


def test_protection_star_prices_are_exact():
    assert game.PROTECT_STARS_PRICES == {7: 50, 30: 150}


def test_virtual_protection_duration_and_rob_limits_are_bounded():
    assert game.PROTECT_COIN_COST == 500
    assert game.REVIVE_COIN_COST == 250
    assert game.ROB_COOLDOWN_SECONDS == 30 * 60
    assert game.ROB_DAILY_LIMIT == 5


def test_expired_death_auto_revives_and_clears_deadline():
    now = datetime.now(timezone.utc)
    player = SimpleNamespace(deaths=1, dead_until=now - timedelta(seconds=1))
    assert asyncio.run(game._refresh_life(player, now)) is False
    assert player.deaths == 0
    assert player.dead_until is None


def test_unexpired_death_remains_dead():
    now = datetime.now(timezone.utc)
    player = SimpleNamespace(deaths=1, dead_until=now + timedelta(hours=1))
    assert asyncio.run(game._refresh_life(player, now)) is True
    assert player.deaths == 1


def test_vip_perk_requires_an_active_vip_record():
    now = datetime.now(timezone.utc)
    assert game._vip_active(SimpleNamespace(is_vip=True, vip_expiry=now + timedelta(days=1)), now)
    assert not game._vip_active(SimpleNamespace(is_vip=True, vip_expiry=now - timedelta(seconds=1)), now)
    assert not game._vip_active(SimpleNamespace(is_vip=False, vip_expiry=None), now)


def test_existing_game_commands_remain_single_handlers_and_wallet_only_rob():
    source = Path("bot/handlers/alexa_games.py").read_text(encoding="utf-8")
    for command in ("bal", "kill", "rob", "revive", "protect", "topkill", "toprob", "toprich"):
        assert source.count(f'@router.message(Command("{command}"))') == 1
    rob_source = source.split('@router.message(Command("rob"))', 1)[1].split(
        '@router.message(Command("revive"))', 1
    )[0]
    assert "victim_wallet.balance" in rob_source
    assert "bank_balance" not in rob_source
    assert "ROB_DAILY_LIMIT" in rob_source
    assert "ROB_COOLDOWN_SECONDS" in rob_source

def test_exact_robbery_amount_validation_and_cap():
    assert game.ROB_AMOUNT_MAX == 1_000_000
    assert game._robbery_amount(10_000, 10) == 1_000


def test_coin_values_are_not_scaled_for_display_or_input():
    from bot.utils.helpers import format_money, parse_money
    assert format_money(360) == "360 Coins"
    assert parse_money("360") == 360
    assert parse_money("3.60") is None
