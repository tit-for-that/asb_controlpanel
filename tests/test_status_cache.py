import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app
from status_cache import StatusCache


class StatusCacheTests(unittest.TestCase):
    def test_slow_refresh_keeps_the_snapshot_and_has_one_worker(self):
        entered = threading.Event()
        release = threading.Event()
        first = {"generated_at": "first"}
        second = {"generated_at": "second"}

        def slow():
            entered.set()
            if not release.wait(5):
                raise TimeoutError
            return second, None

        collect = Mock()
        collect.side_effect = lambda: (first, None) if collect.call_count == 1 else slow()
        cache = StatusCache(collect, 10)
        self.assertEqual(cache.get(wait=True)["generated_at"], "first")
        cache.invalidate()
        try:
            self.assertTrue(cache.get()["refreshing"])
            self.assertTrue(entered.wait(5))
            for _ in range(5):
                data = cache.get()
                self.assertEqual(data["generated_at"], "first")
                self.assertTrue(data["refreshing"])
            self.assertEqual(collect.call_count, 2)
        finally:
            release.set()
        self.assertEqual(cache.get(wait=True)["generated_at"], "second")

    def test_rpc_failure_retains_the_last_timestamp_and_reports_the_error(self):
        log = {"recent": []}
        rpc = {"configured": True, "methods": {"peer_id": {"result": {"peer_id": "peer"}}}}
        failed = {"configured": True, "methods": {"peer_id": {"error": "timeout"}}}
        with patch.object(app, "service_status", return_value={"active": "active"}), \
                patch.object(app, "rpc_all", side_effect=[rpc, failed, rpc]), \
                patch.object(app, "log_summary", return_value=log):
            cache = StatusCache(app._collect_status, 10)
            valid = cache.get(wait=True)
            cache.invalidate()
            stale = cache.get(wait=True)
            self.assertEqual(stale["generated_at"], valid["generated_at"])
            self.assertEqual(stale["rpc"], rpc)
            self.assertEqual(stale["refresh_error"], "No se pudo consultar el RPC del atomic_xmr")
            cache.invalidate()
            self.assertIsNone(cache.get(wait=True)["refresh_error"])

    def test_cold_cache_reports_loading_then_retries_after_an_error(self):
        ready = threading.Event()
        recover = {"generated_at": "ready"}

        def collect():
            if not ready.wait(5):
                raise TimeoutError
            raise OSError("test")

        cache = StatusCache(collect, 10)
        try:
            self.assertEqual(cache.get(), {"refreshing": True, "refresh_error": None})
        finally:
            ready.set()
        failed = cache.get(wait=True)
        self.assertNotIn("generated_at", failed)
        self.assertTrue(failed["refresh_error"])
        cache.collect = lambda: (recover, None)
        cache.invalidate()
        self.assertEqual(cache.get(wait=True)["generated_at"], "ready")
