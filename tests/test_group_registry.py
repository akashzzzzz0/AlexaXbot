from types import SimpleNamespace

from bot.services.group_registry import membership_is_live, sync_group_metadata


def test_member_and_admin_are_live():
    assert membership_is_live(SimpleNamespace(status="member"))
    assert membership_is_live(SimpleNamespace(status="administrator"))


def test_left_and_kicked_are_not_live():
    assert not membership_is_live(SimpleNamespace(status="left"))
    assert not membership_is_live(SimpleNamespace(status="kicked"))


def test_restricted_status_uses_is_member_flag():
    assert membership_is_live(SimpleNamespace(status="restricted", is_member=True))
    assert not membership_is_live(SimpleNamespace(status="restricted", is_member=False))


def test_group_title_and_username_are_refreshed_on_existing_row():
    group = SimpleNamespace(id=-100123, title="Old title", username="old_name", type="supergroup")
    chat = SimpleNamespace(title="New title", username="new_name", type="supergroup")

    assert sync_group_metadata(group, chat)
    assert group.id == -100123
    assert group.title == "New title"
    assert group.username == "new_name"


def test_removed_public_username_is_cleared():
    group = SimpleNamespace(id=-100123, title="Group", username="old_name", type="supergroup")
    chat = SimpleNamespace(title="Group", username=None, type="supergroup")

    assert sync_group_metadata(group, chat)
    assert group.username is None
