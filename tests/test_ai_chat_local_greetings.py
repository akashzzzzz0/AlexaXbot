from bot.handlers.ai_chat import _is_group_greeting, _local_greeting_reply


def test_greetings_are_recognized_with_case_and_punctuation():
    for text in ("Helo", "HELLO!", "Hey", "Hii", "Alexa", "Good morning", "Good afternoon", "Good evening", "Good night"):
        assert _is_group_greeting(text)


def test_common_greetings_have_local_replies_without_provider_calls():
    for text in ("hi", "helo", "hello", "hey", "hii", "Alexa", "good morning", "good afternoon", "good evening", "good night"):
        assert _local_greeting_reply(text)


def test_non_greeting_is_not_intercepted():
    assert _local_greeting_reply("tu mere kya help karegi") is None
