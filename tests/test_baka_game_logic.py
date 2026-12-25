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


def test_virtual_protection_and_revive_costs_are_bounded():
    assert game.PROTECT_COIN_COST == 500
    assert game.REVIVE_COIN_COST == 250


def test_kill_and_rob_have_no_cooldown_or_daily_limit():
    source = Path("bot/handlers/alexa_games.py").read_text(encoding="utf-8")
    rob_source = source.split('@router.message(Command("rob"))', 1)[1].split(
        '@router.message(Command("revive"))', 1
    )[0]
    assert "ROB_COOLDOWN_SECONDS" not in source
    assert "ROB_DAILY_LIMIT" not in source
    assert "last_rob_at" not in rob_source
    assert "rob_attempt" not in rob_source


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
    assert "ROB_DAILY_LIMIT" not in rob_source
    assert "ROB_COOLDOWN_SECONDS" not in rob_source

def test_exact_robbery_amount_validation_and_cap():
    assert game.ROB_AMOUNT_MAX == 1_000_000
    assert game._robbery_amount(10_000, 10) == 1_000


def test_coin_values_are_not_scaled_for_display_or_input():
    from bot.utils.helpers import format_money, parse_money
    assert format_money(360) == "$360"
    assert parse_money("360") == 360
    assert parse_money("3.60") is None



def test_game_premium_schema_and_prices():
    from bot.database.models import User
    assert "game_premium_until" in User.__table__.c
    assert User.__table__.c.game_premium_until.nullable
    assert game._game_premium_active(
        SimpleNamespace(game_premium_until=datetime.now(timezone.utc) + timedelta(days=1))
    )
    assert not game._game_premium_active(SimpleNamespace(game_premium_until=None))


def test_shield_check_and_purchase_callbacks_are_private_premium_gated():
    source = Path("bot/handlers/alexa_games.py").read_text(encoding="utf-8")
    assert 'F.data.startswith("check_shield:")' in source
    assert 'F.data.in_({"buy_game_prem:3", "buy_game_prem:7"})' in source
    assert "show_alert=True" in source
    assert "Buy 3 Days ($12K)" in source
    assert "Buy Weekly ($25K)" in source


def test_balance_is_compact_and_has_no_inline_buttons():
    source = Path("bot/handlers/alexa_games.py").read_text(encoding="utf-8")
    bal = source.split('@router.message(Command("bal"))', 1)[1].split(
        '@router.message(Command("profile"))', 1
    )[0]
    assert "balance_lines = [" in bal
    assert "if game_profile.equipped_title:" in bal
    assert "if game_profile.equipped_badge:" in bal
    assert 'balance_lines = ["<blockquote>"] if has_purchased_profile_item else []' in bal
    assert 'if has_purchased_profile_item:' in bal
    assert 'balance_lines.append("</blockquote>")' in bal
    assert 'spender_box = (await top_spender_box(db_session)).strip()' in bal
    assert 'balance_lines.append(spender_box)' in bal
    assert 'balance_lines.extend([' in bal
    assert 'balance_lines.extend(["", suggestion])' not in bal
    assert "<b>Name:</b>" in bal
    assert "<b>Title:</b>" in bal
    assert "<b>Badge:</b>" in bal
    assert "<b>Total Net Worth:</b>" in bal
    assert "<b>Rank:</b>" in bal
    assert "<b>Level:</b>" in bal
    assert "<b>Kills:</b>" in bal
    assert "<b>Status:</b>" in bal
    assert "<b>Robs:</b>" in bal
    assert "if partner:" not in bal
    assert '<b>Wallet:</b>' not in bal
    assert '<b>Bank:</b>' not in bal
    assert '<b>Shield:</b>' not in bal
    assert '<b>Death timer:</b>' not in bal
    assert "reply_markup=" not in bal
    assert "format_display_name(account, game_profile, link=False)" in bal
    assert "escape(game_profile.equipped_title)" in bal
    assert "escape(game_profile.equipped_badge)" in bal


def test_check_time_button_only_appears_when_kill_is_blocked_by_shield():
    source = Path("bot/handlers/alexa_games.py").read_text(encoding="utf-8")
    kill = source.split('@router.message(Command("kill"))', 1)[1].split(
        '@router.message(Command("rob"))', 1
    )[0]
    rob = source.split('@router.message(Command("rob"))', 1)[1].split(
        '@router.message(Command("revive"))', 1
    )[0]
    assert 'reply_markup=_shield_keyboard(target.id)' in kill
    assert 'reply_markup=_shield_keyboard(target.id)' not in rob
