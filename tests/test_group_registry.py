from types import SimpleNamespace

from bot.services.group_registry import membership_is_live


def test_member_and_admin_are_live():
    assert membership_is_live(SimpleNamespace(status="member"))
    assert membership_is_live(SimpleNamespace(status="administrator"))


def test_left_and_kicked_are_not_live():
    assert not membership_is_live(SimpleNamespace(status="left"))
    assert not membership_is_live(SimpleNamespace(status="kicked"))


def test_restricted_status_uses_is_member_flag():
    assert membership_is_live(SimpleNamespace(status="restricted", is_member=True))
    assert not membership_is_live(SimpleNamespace(status="restricted", is_member=False))
