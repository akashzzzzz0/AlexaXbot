from bot.handlers.ai_chat import _is_group_greeting, _local_greeting_reply


def test_greetings_are_recognized_with_case_and_punctuation():
    for text in ("Helo", "HELLO!", "Hey", "Hii", "Alexa", "Good morning", "Good afternoon", "Good evening", "Good night"):
        assert _is_group_greeting(text)


def test_common_greetings_have_local_replies_without_provider_calls():
    for text in ("hi", "helo", "hello", "hey", "hii", "Alexa", "good morning", "good afternoon", "good evening", "good night"):
        assert _local_greeting_reply(text)


def test_non_greeting_is_not_intercepted():
    assert _local_greeting_reply("tu mere kya help karegi") is None



def test_local_greetings_still_process_when_owner_ai_chat_is_off():
    from bot.handlers.ai_chat import _should_process_chat_message

    for greeting in ("hello", "helo", "hey", "hii", "good morning", "good night"):
        assert _should_process_chat_message(greeting, chat_enabled=False)

    for greeting in ("how are you?", "hru", "what's up", "kya haal hai"):
        assert _should_process_chat_message(greeting, chat_enabled=False)

    assert not _should_process_chat_message("tell me a story", chat_enabled=False)
    assert _should_process_chat_message("tell me a story", chat_enabled=True)


def test_social_checkins_and_combined_greetings_are_recognized():
    from bot.handlers.ai_chat import _is_group_greeting

    for text in (
        "How are you?", "how r u", "hru", "What's up", "wassup",
        "Kya haal hai", "Kaise ho", "Hi how are you", "Hello, how r u?",
    ):
        assert _is_group_greeting(text), text


def test_social_checkins_get_a_local_reply_without_provider_calls():
    for text in ("how are you?", "hru", "what's up", "kya haal hai", "hi how are you"):
        assert _local_greeting_reply(text)


def test_group_greetings_follow_the_70_30_reply_chance_without_repeat_cooldown():
    from unittest.mock import patch
    from bot.handlers.ai_chat import _should_reply_to_group_message

    # A greeting is not blocked by a repeat cooldown; it still follows the
    # configured 70/30 group participation chance.
    with patch("bot.handlers.ai_chat.random.random", return_value=0.5):
        assert _should_reply_to_group_message(-100123, 456, "hi")
        assert _should_reply_to_group_message(-100123, 456, "hello")
        assert _should_reply_to_group_message(-100123, 456, "how are you?")
