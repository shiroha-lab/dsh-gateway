"""Offline tests for app/model_busy.py.

The upstream call is mocked throughout: per the repo's AGENTS.md, tests must never open
real upstream connections. These cover parsing, the level vocabulary, cache behaviour,
and the pool walk.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import model_busy  # noqa: E402


class ParseTests(unittest.TestCase):
    def test_reads_levels(self):
        payload = {"code": 0, "data": [
            {"model": "glm-5.4", "busy_level": "congested"},
            {"model": "hy4std", "busy_level": "busy"},
        ]}
        self.assertEqual(model_busy.parse_response(payload),
                         {"glm-5.4": "congested", "hy4std": "busy"})

    def test_unknown_level_string_normalizes(self):
        payload = {"code": 0, "data": [{"model": "x", "busy_level": "apocalyptic"}]}
        self.assertEqual(model_busy.parse_response(payload), {"x": "unknown"})

    def test_missing_level_normalizes(self):
        payload = {"code": 0, "data": [{"model": "x"}]}
        self.assertEqual(model_busy.parse_response(payload), {"x": "unknown"})

    def test_rejects_failed_code(self):
        with self.assertRaises(ValueError):
            model_busy.parse_response({"code": 500, "data": []})

    def test_rejects_non_list_data(self):
        with self.assertRaises(ValueError):
            model_busy.parse_response({"code": 0, "data": {}})

    def test_ignores_non_dict_rows(self):
        payload = {"code": 0, "data": ["junk", {"model": "y", "busy_level": "idle"}]}
        self.assertEqual(model_busy.parse_response(payload), {"y": "idle"})


class LabelTests(unittest.TestCase):
    def test_chinese_labels(self):
        self.assertEqual(model_busy.label("idle"), "空闲")
        self.assertEqual(model_busy.label("busy"), "轻微拥堵")
        self.assertEqual(model_busy.label("congested"), "极度拥堵")

    def test_none_is_unknown(self):
        self.assertEqual(model_busy.label(None), "未知")
        self.assertEqual(model_busy.normalize_level(None), "unknown")


class ChunkTests(unittest.TestCase):
    def test_splits_at_50(self):
        ids = [str(i) for i in range(120)]
        chunks = list(model_busy.chunked(ids, model_busy.BUSY_CHUNK))
        self.assertEqual([len(c) for c in chunks], [50, 50, 20])

    def test_empty(self):
        self.assertEqual(list(model_busy.chunked([], 50)), [])


class CacheTests(unittest.TestCase):
    def setUp(self):
        model_busy._CACHE.clear()

    def test_caches_known_levels(self):
        model_busy._cache_put("h", {"a": "busy"})
        self.assertEqual(model_busy._cache_get("h", ["a"]), {"a": "busy"})

    def test_unknown_is_not_cached(self):
        model_busy._cache_put("h", {"a": "unknown"})
        self.assertIsNone(model_busy._cache_get("h", ["a"]))

    def test_partial_cache_misses(self):
        model_busy._cache_put("h", {"a": "busy"})
        self.assertIsNone(model_busy._cache_get("h", ["a", "b"]))

    def test_expiry(self):
        model_busy._cache_put("h", {"a": "busy"})
        model_busy._CACHE["h"]["at"] -= model_busy.BUSY_TTL + 1
        self.assertIsNone(model_busy._cache_get("h", ["a"]))


class AnnotateTests(unittest.TestCase):
    def test_attaches_levels(self):
        models = [{"id": "a"}, {"id": "b"}]
        model_busy.annotate(models, {"a": "congested"})
        self.assertEqual(models[0]["busy_level"], "congested")
        self.assertEqual(models[0]["busy_label"], "极度拥堵")
        self.assertEqual(models[1]["busy_level"], "unknown")


class FakeManager:
    """Stands in for CredentialManager, whose real token entry point is get_headers()."""

    def __init__(self, token, domain="www.codebuddy.cn", uid="100000000000"):
        self._token = token
        self._domain = domain
        self._uid = uid

    def get_headers(self):
        return {"Authorization": "Bearer " + self._token,
                "X-Domain": self._domain,
                "X-User-Id": self._uid}

    def summary(self):
        return {"domain": self._domain, "uid": self._uid}


class FakePool:
    def __init__(self, entries):
        self._entries = entries

    def entries(self):
        return [dict(e) for e in self._entries]

    def _entry_profile(self, entry):
        return entry.get("profile") or "cn-cli"


class PoolWalkTests(unittest.TestCase):
    def setUp(self):
        model_busy._CACHE.clear()

    def test_no_pool_returns_empty(self):
        self.assertEqual(model_busy.levels_for_pool(None, ["a"]), {})

    def test_no_models_returns_empty(self):
        self.assertEqual(model_busy.levels_for_pool(FakePool([]), []), {})

    def test_falls_through_broken_credential(self):
        calls = []

        def fake_fetch(token, ids, **kwargs):
            calls.append(token)
            if token == "bad":
                raise RuntimeError("upstream exploded")
            return {"a": "idle"}

        original = model_busy.fetch_levels
        model_busy.fetch_levels = fake_fetch
        try:
            pool = FakePool([{"cm": FakeManager("bad"), "id": "1"},
                             {"cm": FakeManager("good"), "id": "2"}])
            self.assertEqual(model_busy.levels_for_pool(pool, ["a"]), {"a": "idle"})
        finally:
            model_busy.fetch_levels = original
        self.assertEqual(calls, ["bad", "good"])

    def test_cache_short_circuits_upstream(self):
        calls = []

        def fake_fetch(token, ids, **kwargs):
            calls.append(token)
            return {"a": "busy"}

        original = model_busy.fetch_levels
        model_busy.fetch_levels = fake_fetch
        try:
            pool = FakePool([{"cm": FakeManager("t"), "id": "1"}])
            model_busy.levels_for_pool(pool, ["a"])
            model_busy.levels_for_pool(pool, ["a"])
        finally:
            model_busy.fetch_levels = original
        self.assertEqual(len(calls), 1)

    def test_force_bypasses_a_fresh_cache(self):
        """The console refresh button must show new numbers, not the same ones again.

        Without this, two clicks inside BUSY_TTL would return the cached levels and the
        button would look like it only half worked.
        """
        calls = []
        level = {"value": "idle"}

        def fake_fetch(token, ids, **kwargs):
            calls.append(token)
            return {"a": level["value"]}

        original = model_busy.fetch_levels
        model_busy.fetch_levels = fake_fetch
        try:
            pool = FakePool([{"cm": FakeManager("t"), "id": "1"}])
            first = model_busy.levels_for_pool(pool, ["a"])
            level["value"] = "congested"
            # A plain read still answers from the fresh cache...
            self.assertEqual(model_busy.levels_for_pool(pool, ["a"]), {"a": "idle"})
            # ...but a forced read goes to upstream and picks up the change.
            self.assertEqual(model_busy.levels_for_pool(pool, ["a"], force=True),
                             {"a": "congested"})
        finally:
            model_busy.fetch_levels = original
        self.assertEqual(first, {"a": "idle"})
        self.assertEqual(len(calls), 2)

    def test_detail_forwards_force(self):
        """`detail` is what the admin route calls; it must not swallow the flag."""
        seen = []

        def fake_fetch(token, ids, **kwargs):
            seen.append(len(seen))
            return {"a": "busy" if len(seen) > 1 else "idle"}

        original = model_busy.fetch_levels
        model_busy.fetch_levels = fake_fetch
        try:
            pool = FakePool([{"cm": FakeManager("t"), "id": "1"}])
            model_busy.detail(pool, ["a"])
            view = model_busy.detail(pool, ["a"], force=True)
        finally:
            model_busy.fetch_levels = original
        self.assertEqual(view["levels"], {"a": "busy"})
        self.assertEqual(view["labels"], {"a": "轻微拥堵"})
        self.assertEqual(len(seen), 2)

    def test_all_credentials_broken_raises(self):
        def fake_fetch(token, ids, **kwargs):
            raise RuntimeError("nope")

        original = model_busy.fetch_levels
        model_busy.fetch_levels = fake_fetch
        try:
            pool = FakePool([{"cm": FakeManager("t"), "id": "1"}])
            with self.assertRaises(RuntimeError):
                model_busy.levels_for_pool(pool, ["a"])
        finally:
            model_busy.fetch_levels = original

    def test_passes_real_uid_not_credential_uuid(self):
        """Upstream echoes x-user-id back; a credential uuid there yields an empty answer."""
        seen = {}

        def fake_fetch(token, ids, **kwargs):
            seen.update(kwargs, token=token)
            return {"a": "idle"}

        original = model_busy.fetch_levels
        model_busy.fetch_levels = fake_fetch
        try:
            pool = FakePool([{"cm": FakeManager("tok", uid="100000000000"),
                              "id": "11111111-1111-4111-8111-111111111111"}])
            model_busy.levels_for_pool(pool, ["a"])
        finally:
            model_busy.fetch_levels = original
        self.assertEqual(seen["uid"], "100000000000")
        self.assertEqual(seen["domain"], "www.codebuddy.cn")
        self.assertEqual(seen["token"], "tok")

    def test_missing_token_is_skipped(self):
        """A manager that cannot mint headers must not blow up the whole walk."""
        class Broken:
            def get_headers(self):
                raise RuntimeError("token expired")

            def summary(self):
                return {}

        self.assertEqual(
            model_busy.levels_for_pool(FakePool([{"cm": Broken(), "id": "1"}]), ["a"]), {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
