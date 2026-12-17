import bot.handlers.ai_chat as ai_chat


def test_group_greeting_variants_are_recognized():
    greetings = [
        "hi", "hiii", "hello", "helo", "hey", "hui hui",
        "good morning", "good afternoon", "good evening", "good night",
        "gm", "gn",
    ]
    assert all(ai_chat._is_group_greeting(value) for value in greetings)


def test_group_greetings_follow_sixty_forty_participation(monkeypatch):
    chat_id, user_id = -100123, 456
    monkeypatch.setattr(ai_chat.random, "random", lambda: 0.59)
    assert ai_chat._should_reply_to_group_message(chat_id, user_id, "hello") is True
    assert ai_chat._should_reply_to_group_message(chat_id, user_id, "good morning") is True
    monkeypatch.setattr(ai_chat.random, "random", lambda: 0.60)
    assert ai_chat._should_reply_to_group_message(chat_id, user_id, "good afternoon") is False


def test_ordinary_group_messages_use_sixty_forty_participation(monkeypatch):
    monkeypatch.setattr(ai_chat.random, "random", lambda: 0.59)
    assert ai_chat._should_reply_to_group_message(-100124, 457, "what's up?") is True
    monkeypatch.setattr(ai_chat.random, "random", lambda: 0.60)
    assert ai_chat._should_reply_to_group_message(-100124, 457, "anyone here?") is False
