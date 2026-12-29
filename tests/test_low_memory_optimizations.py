"""Focused regression coverage for the 256 MB container memory optimizations."""
from collections import deque
from pathlib import Path
from unittest.mock import patch

from bot.database.connection import _pool_options
from bot.services import security_service
from bot.handlers import ai_chat


def test_sqlalchemy_pool_is_small_and_recycled_for_both_supported_dialects():
    expected = {"pool_size": 3, "max_overflow": 2, "pool_recycle": 300}
    sqlite_options = _pool_options("sqlite+aiosqlite:///./alexa.db")
    postgres_options = _pool_options("postgresql+asyncpg://user:pass@host/db")

    assert {key: sqlite_options[key] for key in expected} == expected
    assert {key: postgres_options[key] for key in expected} == expected
    assert "pool_pre_ping" not in sqlite_options
    assert postgres_options["pool_pre_ping"] is True


def test_tracking_queues_keep_only_the_latest_configured_window():
    key = (-100123, 456)
    queue = security_service._bounded_tracking_queue(
        security_service._message_windows, key, 6
    )
    for timestamp in range(20):
        queue.append(float(timestamp))

    assert queue.maxlen == 6
    assert list(queue) == [14.0, 15.0, 16.0, 17.0, 18.0, 19.0]


def test_periodic_tracking_cleanup_removes_expired_keys_and_runs_gc():
    maps = (
        security_service._recent_texts,
        security_service._message_windows,
        security_service._join_windows,
        security_service._leave_windows,
    )
    for mapping in maps:
        mapping.clear()

    security_service._recent_texts["old"] = deque([(100.0, "old message")], maxlen=100)
    security_service._recent_texts["active"] = deque([(9999.0, "recent message")], maxlen=100)
    security_service._message_windows[("old", 1)] = deque([100.0], maxlen=6)
    security_service._message_windows[("active", 2)] = deque([9999.0], maxlen=6)
    security_service._join_windows["old"] = deque([100.0], maxlen=10)
    security_service._leave_windows["old"] = deque([100.0], maxlen=10)

    with patch.object(security_service.gc, "collect") as collect:
        removed = security_service._maybe_cleanup_tracking_state(
            now=10000.0, force=True
        )

    assert removed == 4
    assert "old" not in security_service._recent_texts
    assert "active" in security_service._recent_texts
    assert ("old", 1) not in security_service._message_windows
    assert ("active", 2) in security_service._message_windows
    assert "old" not in security_service._join_windows
    assert "old" not in security_service._leave_windows
    collect.assert_called_once_with()


def test_dockerfile_uses_python_malloc_allocator_and_keeps_bytecode_disabled():
    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    assert "ENV PYTHONMALLOC=malloc" in dockerfile
    assert "ENV PYTHONDONTWRITEBYTECODE=1" in dockerfile



def test_group_admin_status_cache_expires_entries_and_stays_bounded():
    cache = ai_chat._GROUP_ADMIN_STATUS_CACHE
    cache.clear()
    cache[1] = (True, 9.0)
    cache[2] = (False, 20.0)

    assert ai_chat._prune_group_admin_status_cache(now=10.0) == 1
    assert 1 not in cache
    assert cache[2] == (False, 20.0)

    limit = ai_chat._GROUP_ADMIN_STATUS_CACHE_MAX_ENTRIES
    for chat_id in range(limit + 1, (limit * 2) + 2):
        ai_chat._remember_group_admin_status(chat_id, True, now=100.0)
    assert len(cache) == limit
    assert min(cache) > limit


def test_custom_emoji_rotation_cache_is_bounded_without_changing_ids():
    cache = ai_chat._CUSTOM_EMOJI_ROTATION
    cache.clear()
    limit = ai_chat._CUSTOM_EMOJI_ROTATION_MAX_ENTRIES

    for chat_id in range(limit + 1):
        ai_chat._remember_custom_emoji_rotation((chat_id, "🌟"), chat_id)

    assert len(cache) == limit
    assert (0, "🌟") not in cache
    assert cache[(limit, "🌟")] == limit
    assert ai_chat.CUSTOM_EMOJIS["🌟"]  # Owner-provided Telegram IDs remain intact.
