"""Lightweight monitoring: heartbeat + webhook notifier.

``Heartbeat`` writes a small JSON status file on a configurable interval —
external dashboards or systemd watchdogs can read it to confirm the algo
is alive.

``WebhookNotifier`` POSTs JSON payloads to an HTTP endpoint (Slack-style
incoming webhook, Discord, Pager-Duty events API, whatever takes a JSON
body). Failures are logged and never raised — monitoring should never
crash the trading loop.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

logger = logging.getLogger("algorithm.monitoring")


class WebhookNotifier:
    """Best-effort JSON-over-HTTPS notifier. No-op if ``url`` is falsy."""

    def __init__(self, url: Optional[str], timeout: float = 5.0):
        self.url = url
        self.timeout = timeout

    def send(self, payload: Dict[str, Any]) -> None:
        if not self.url:
            return
        try:
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                self.url,
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                if resp.status >= 400:
                    logger.warning("Webhook returned HTTP %s", resp.status)
        except (urllib.error.URLError, OSError) as e:
            logger.warning("Webhook delivery failed: %s", e)

    def alert(self, level: str, message: str, **extra) -> None:
        payload = {"level": level, "message": message, **extra}
        self.send(payload)


class Heartbeat:
    """Periodically writes a status JSON file in a background thread."""

    def __init__(
        self,
        path: str = ".cache/heartbeat.json",
        interval_sec: float = 10.0,
        status_provider=None,
    ):
        self.path = path
        self.interval_sec = interval_sec
        self.status_provider = status_provider  # callable() → dict
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="Heartbeat", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=self.interval_sec + 1)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                payload = {
                    "ts": time.time(),
                    "iso": time.strftime("%Y-%m-%dT%H:%M:%S"),
                }
                if self.status_provider is not None:
                    try:
                        payload.update(self.status_provider() or {})
                    except Exception as e:
                        payload["status_error"] = repr(e)
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(payload, f)
                os.replace(tmp, self.path)
            except Exception as e:
                logger.warning("Heartbeat write failed: %s", e)
            self._stop.wait(self.interval_sec)
