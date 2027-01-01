import bot.handlers.ai_chat as ai_chat


def test_group_greeting_variants_are_recognized():
    greetings = [
        "hi", "hiii", "hello", "helo", "hey", "hui hui",
        "good morning", "good afternoon", "good evening", "good night",
        "gm", "gn",
    ]
    assert all(ai_chat._is_group_greeting(value) for value in greetings)


def test_group_greetings_remain_eligible(monkeypatch):
    chat_id, user_id = -100123, 456
    monkeypatch.setattr(ai_chat.random, "random", lambda: 1.0)
    assert ai_chat._should_reply_to_group_message(chat_id, user_id, "hello") is True
    assert ai_chat._should_reply_to_group_message(chat_id, user_id, "good morning") is True
    assert ai_chat._should_reply_to_group_message(chat_id, user_id, "good afternoon") is True


def test_ordinary_group_messages_use_thirty_five_percent_participation(monkeypatch):
    monkeypatch.setattr(ai_chat.random, "random", lambda: 0.34)
    assert ai_chat._should_reply_to_group_message(-100124, 457, "what's up?") is True
    monkeypatch.setattr(ai_chat.random, "random", lambda: 0.35)
    assert ai_chat._should_reply_to_group_message(-100124, 457, "anyone here?") is False


def test_non_admin_group_messages_only_allow_greetings():
    assert ai_chat._is_group_greeting("Hi") is True
    assert ai_chat._is_group_greeting("Hello") is True
    assert ai_chat._is_group_greeting("Good morning") is True
    assert ai_chat._is_group_greeting("Can you explain this?") is False
    assert ai_chat._is_group_greeting("Tell me a joke") is False


def test_group_ai_requires_admin_status():
    import asyncio
    from types import SimpleNamespace

    class FakeBot:
        id = 999

        async def get_chat_member(self, chat_id, user_id):
            assert chat_id == -100123
            assert user_id == 999
            return SimpleNamespace(status="administrator")

    message = SimpleNamespace(
        chat=SimpleNamespace(id=-100123),
        bot=FakeBot(),
    )
    ai_chat._GROUP_ADMIN_STATUS_CACHE.pop(-100123, None)
    assert asyncio.run(ai_chat._is_bot_group_admin(message)) is True


def test_group_ai_fails_closed_when_bot_is_not_admin():
    import asyncio
    from types import SimpleNamespace

    class FakeBot:
        id = 999

        async def get_chat_member(self, chat_id, user_id):
            return SimpleNamespace(status="member")

    message = SimpleNamespace(
        chat=SimpleNamespace(id=-100124),
        bot=FakeBot(),
    )
    ai_chat._GROUP_ADMIN_STATUS_CACHE.pop(-100124, None)
    assert asyncio.run(ai_chat._is_bot_group_admin(message)) is False


def test_my_chat_member_update_refreshes_admin_gate():
    import asyncio
    from types import SimpleNamespace

    event = SimpleNamespace(
        chat=SimpleNamespace(id=-100125, type="supergroup"),
        new_chat_member=SimpleNamespace(status="member"),
    )
    asyncio.run(ai_chat.refresh_group_admin_status(event))
    assert ai_chat._GROUP_ADMIN_STATUS_CACHE[-100125][0] is False

    event.new_chat_member.status = "administrator"
    asyncio.run(ai_chat.refresh_group_admin_status(event))
    assert ai_chat._GROUP_ADMIN_STATUS_CACHE[-100125][0] is True
