"""Instantánea del panel con una sola actualización en segundo plano."""
import threading
import time

import i18n


class StatusCache:
    def __init__(self, collect, max_age):
        self.collect = collect
        self.max_age = max_age
        self.condition = threading.Condition()
        self.snapshot = None
        self.last_attempt = None
        self.error = None
        self.refreshing = False

    def invalidate(self):
        with self.condition:
            self.last_attempt = None

    def get(self, *, wait=False):
        with self.condition:
            if not self.refreshing and (self.last_attempt is None or time.monotonic() - self.last_attempt >= self.max_age):
                self.refreshing = True
                self.last_attempt = time.monotonic()
                threading.Thread(target=self._refresh, daemon=True).start()
            if wait:
                self.condition.wait_for(lambda: not self.refreshing)
            return {**(self.snapshot or {}), "refreshing": self.refreshing, "refresh_error": self.error}

    def _refresh(self):
        snapshot = None
        try:
            snapshot, error = self.collect()
        except Exception:
            error = i18n.tr("estado.srv.stale_actualizar")
        with self.condition:
            if snapshot is not None and (not error or self.snapshot is None):
                self.snapshot = snapshot
            self.error = error
            if self.last_attempt is not None:
                self.last_attempt = time.monotonic()
            self.refreshing = False
            self.condition.notify_all()
