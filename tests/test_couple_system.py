from pathlib import Path
from types import SimpleNamespace

from bot.database.models import Couple, CoupleProposal
from bot.services.couple_service import format_user_mention, make_couple_rows


def test_couple_membership_rows_are_reciprocal():
    first, second = make_couple_rows(101, 202)
    assert (first.user_id, first.partner_id) == (101, 202)
    assert (second.user_id, second.partner_id) == (202, 101)


def test_couple_table_enforces_one_row_and_one_incoming_partner_per_user():
    assert Couple.__table__.c.user_id.primary_key
    assert Couple.__table__.c.partner_id.unique is True
    assert Couple.__table__.c.user_id.foreign_keys
    assert Couple.__table__.c.partner_id.foreign_keys


def test_proposal_table_persists_target_status_and_response_time():
    columns = CoupleProposal.__table__.c
    assert {"proposer_id", "target_id", "status", "created_at", "responded_at"} <= set(columns.keys())


def test_self_pairing_is_rejected_and_mentions_are_html_escaped():
    try:
        make_couple_rows(7, 7)
    except ValueError:
        pass
    else:
        raise AssertionError("self-pairing must be rejected")
    assert format_user_mention(SimpleNamespace(id=8, first_name="<Player>")) == (
        '<a href="tg://user?id=8">&lt;Player&gt;</a>'
    )


def test_couple_commands_and_menus_are_registered():
    handler = Path("bot/handlers/couples.py").read_text(encoding="utf-8")
    help_text = Path("bot/handlers/help.py").read_text(encoding="utf-8")
    games_menu = Path("bot/locales/en.json").read_text(encoding="utf-8")
    command_menu = Path("bot/main.py").read_text(encoding="utf-8")
    assert 'Command("propose", "marry")' in handler
    assert 'Command("divorce")' in handler
    assert 'F.data.startswith("couple:")' in handler
    for command in ("/propose", "/marry", "/divorce", "/profile", "/rob &lt;amount&gt;"):
        assert command in help_text
        assert command in games_menu
    for command in ('("propose",', '("marry",', '("divorce",', '("profile",'):
        assert command in command_menu
