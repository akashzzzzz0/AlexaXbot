import bot.handlers.ai_chat as ai_chat


def test_group_greeting_variants_are_recognized():
    greetings = [
        "hi", "hiii", "hello", "helo", "hey", "hui hui",
        "good morning", "good afternoon", "good evening", "good night",
        "gm", "gn",
    ]
    assert all(ai_chat._is_group_greeting(value) for value in greetings)


def test_group_greetings_are_always_answered_without_random_silence(monkeypatch):
    chat_id, user_id = -100123, 456
    monkeypatch.setattr(ai_chat.random, "random", lambda: 1.0)

    # Greeting replies are deterministic; the 70/30 policy applies to other messages.
    assert ai_chat._should_reply_to_group_message(chat_id, user_id, "hello") is True
    assert ai_chat._should_reply_to_group_message(chat_id, user_id, "good morning") is True
    assert ai_chat._should_reply_to_group_message(chat_id, user_id, "good afternoon") is True


def test_ordinary_group_messages_use_seventy_thirty_participation(monkeypatch):
    monkeypatch.setattr(ai_chat.random, "random", lambda: 0.69)
    assert ai_chat._should_reply_to_group_message(-100124, 457, "what's up?") is True
    monkeypatch.setattr(ai_chat.random, "random", lambda: 0.70)
    assert ai_chat._should_reply_to_group_message(-100124, 457, "anyone here?") is False
