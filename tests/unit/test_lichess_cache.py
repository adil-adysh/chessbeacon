from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.cache import LichessDataCache


def test_cache_miss_hit_and_expiry_expose_fetch_time_and_freshness() -> None:
	now = [10.0]
	cache = LichessDataCache(clock=lambda: now[0])

	assert cache.get(("public", "arenas")) is None
	cache.put(("public", "arenas"), ("arena-1",), ttl_seconds=5)

	entry = cache.get(("public", "arenas"))
	assert entry is not None
	assert entry.value == ("arena-1",)
	assert entry.fetched_at == 10.0
	assert entry.is_fresh is True

	now[0] = 15.0
	entry = cache.get(("public", "arenas"))
	assert entry is not None
	assert entry.is_fresh is False


def test_cache_invalidation_and_prefix_invalidation_are_isolated() -> None:
	cache = LichessDataCache()
	cache.put(("account", "user-1", "challenges"), "one", ttl_seconds=60)
	cache.put(("account", "user-2", "challenges"), "two", ttl_seconds=60)
	cache.put(("public", "arenas"), "public", ttl_seconds=60)

	cache.invalidate_prefix(("account", "user-1"))

	assert cache.get(("account", "user-1", "challenges")) is None
	assert cache.get(("account", "user-2", "challenges")).value == "two"
	cache.invalidate(("public", "arenas"))
	assert cache.get(("public", "arenas")) is None


def test_cache_evicts_least_recently_used_entries_at_capacity() -> None:
	cache = LichessDataCache(capacity=2)
	cache.put(("a",), 1, ttl_seconds=60)
	cache.put(("b",), 2, ttl_seconds=60)
	assert cache.get(("a",)).value == 1
	cache.put(("c",), 3, ttl_seconds=60)

	assert cache.get(("a",)).value == 1
	assert cache.get(("b",)) is None
	assert cache.get(("c",)).value == 3


@pytest.mark.parametrize("key", [(), ("",), ("public", 1)])
def test_cache_rejects_invalid_keys(key) -> None:
	cache = LichessDataCache()
	with pytest.raises(ValueError, match="key"):
		cache.put(key, "value", ttl_seconds=10)


@pytest.mark.parametrize("ttl", [0, -1, float("inf"), float("nan")])
def test_cache_rejects_invalid_ttl(ttl: float) -> None:
	cache = LichessDataCache()
	with pytest.raises(ValueError, match="ttl"):
		cache.put(("public", "arenas"), "value", ttl_seconds=ttl)


@pytest.mark.parametrize("ttl", ["15", True])
def test_cache_rejects_non_numeric_ttl(ttl) -> None:
	cache = LichessDataCache()
	with pytest.raises(TypeError, match="ttl"):
		cache.put(("public", "arenas"), "value", ttl_seconds=ttl)
