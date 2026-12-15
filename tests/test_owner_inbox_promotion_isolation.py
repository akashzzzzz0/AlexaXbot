@@ -0,0 +1,98 @@
+import asyncio
+from types import SimpleNamespace
+
+from bot.config import settings
+from bot.handlers.group_promotion import (
+    answer_promotion_status,
+    receive_group_promotion_link,
+    _send_owner_request,
+)
+from bot.handlers.owner import _send_owner_dm_message
+
+
+def test_owner_authored_inbox_links_are_not_promotion_submissions(monkeypatch):
+    owner_id = 8936537852
+    monkeypatch.setattr(settings, "BOT_OWNER_ID", owner_id)
+    monkeypatch.setattr(settings, "OWNER_ID", 0)
+    message = SimpleNamespace(
+        from_user=SimpleNamespace(id=owner_id),
+        text="https://t.me/example_group",
+    )
+
+    # Returns before accessing the database or Telegram.
+    assert asyncio.run(receive_group_promotion_link(message, db_session=None)) is None
+
+
+def test_owner_promotion_followups_are_not_intercepted(monkeypatch):
+    owner_id = 8936537852
+    monkeypatch.setattr(settings, "BOT_OWNER_ID", owner_id)
+    monkeypatch.setattr(settings, "OWNER_ID", 0)
+    message = SimpleNamespace(
+        from_user=SimpleNamespace(id=owner_id),
+        text="promotion status please",
+    )
+
+    # Inbox replies containing promotion-related words are not status queries.
+    assert asyncio.run(answer_promotion_status(message, db_session=None)) is None
+
+
+def test_owner_inbox_link_reply_targets_the_selected_dm_user():
+    user_id = 123456789
+    link = "https://t.me/example_group"
+
+    class FakeBot:
+        def __init__(self):
+            self.kwargs = None
+
+        async def send_message(self, **kwargs):
+            self.kwargs = kwargs
+            return "sent"
+
+    bot = FakeBot()
+    message = SimpleNamespace(
+        bot=bot,
+        text=link,
+        entities=[],
+    )
+
+    result = asyncio.run(_send_owner_dm_message(message, user_id, reply_to_message_id=77))
+
+    assert result == "sent"
+    assert bot.kwargs["chat_id"] == user_id
+    assert bot.kwargs["text"] == link
+    assert bot.kwargs["reply_parameters"].message_id == 77
+
+
+
+def test_promotion_owner_gets_short_actionable_alert_even_with_unresolved_group(monkeypatch):
+    owner_id = 8936537852
+    monkeypatch.setattr(settings, "BOT_OWNER_ID", owner_id)
+    monkeypatch.setattr(settings, "OWNER_ID", 0)
+
+    class FakeBot:
+        def __init__(self):
+            self.messages = []
+
+        async def send_message(self, *args, **kwargs):
+            self.messages.append((args, kwargs))
+            return "sent"
+
+    bot = FakeBot()
+    request = SimpleNamespace(
+        id=44,
+        user_id=123456,
+        group_id=-123,
+        group_title="Unresolved private invite link",
+        group_link="https://t.me/+exampleInviteHash",
+    )
+
+    asyncio.run(_send_owner_request(bot, request, group_resolved=False))
+
+    assert len(bot.messages) == 2
+    alert_args, alert_kwargs = bot.messages[0]
+    assert alert_args[0] == owner_id
+    assert "NEW FREE GROUP PROMOTION REQUEST" in alert_args[1]
+    assert len(alert_args[1]) < 4096
+    assert alert_kwargs["reply_markup"] is not None
+    assert "Verify Group" in str(alert_kwargs["reply_markup"])
+    assert "LIVE VERIFICATION REPORT" in bot.messages[1][0][1]