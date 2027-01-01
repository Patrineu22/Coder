"""Background session monitor with automatic control-channel recovery.

Runs a dedicated daemon thread (as required for long-lived monitoring) that
polls BlueZ ``Device1.Connected``, ``MediaPlayer1`` presence and AVCTP socket
liveness. When the link drops, it immediately attempts to reconnect and
re-establish the AVRCP control channel using bounded exponential backoff.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from .bluez import BlueZError
from .models import SessionState
from .session import SessionController, SessionError

logger = logging.getLogger(__name__)

EventCallback = Callable[[str, SessionState], None]


class SessionMonitor(threading.Thread):
    """Watch an authorized session and restore it after link loss."""

    def __init__(
        self,
        controller: SessionController,
        poll_interval: float = 1.5,
        backoff_base: float = 1.0,
        backoff_cap: float = 10.0,
        max_reconnects: int = 20,
        on_event: EventCallback | None = None,
    ) -> None:
        super().__init__(name=f"sentinel-monitor-{controller.address}", daemon=True)
        self.controller = controller
        self.poll_interval = poll_interval
        self.backoff_base = backoff_base
        self.backoff_cap = backoff_cap
        self.max_reconnects = max_reconnects
        self.on_event = on_event or (lambda _event, _state: None)
        self._stop_event = threading.Event()
        self._was_connected = False

    def stop(self, timeout: float = 3.0) -> None:
        self._stop_event.set()
        if self.is_alive() and self is not threading.current_thread():
            self.join(timeout=timeout)

    def _emit(self, event: str) -> None:
        self.on_event(event, self.controller.state)

    def _control_alive(self) -> bool:
        channel = self.controller.control
        if channel is None:
            return False
        try:
            return channel.alive
        except (BlueZError, SessionError, OSError):
            return False

    def run(self) -> None:
        logger.info("session monitor started for %s", self.controller.address)
        attempts = 0
        while not self._stop_event.is_set():
            try:
                info = self.controller.bluez.device_info(self.controller.address)
                acl_up = bool(info and info.connected)
                control_up = acl_up and self._control_alive()

                if control_up:
                    if not self._was_connected:
                        self._was_connected = True
                        self._emit("connected")
                        attempts = 0
                    self.controller.update_state(
                        connected=True,
                        avrcp_connected=True,
                        control_channel=self.controller.control.kind if self.controller.control else "none",
                        a2dp_stream_active=self.controller.bluez.media_transport_active(
                            self.controller.address
                        ),
                        last_error="",
                    )
                else:
                    if self._was_connected:
                        self._was_connected = False
                        logger.warning("link/control channel lost for %s", self.controller.address)
                        self.controller.update_state(
                            connected=acl_up,
                            avrcp_connected=False,
                            control_channel="none",
                        )
                        self._emit("disconnected")

                    if attempts < self.max_reconnects:
                        delay = min(self.backoff_cap, self.backoff_base * (2 ** min(attempts, 4)))
                        if attempts > 0:
                            if self._stop_event.wait(delay):
                                break
                        attempts += 1
                        self._emit("reconnecting")
                        try:
                            self.controller.connect()
                            self.controller.update_state(reconnects=self.controller.state.reconnects + 1)
                            self._was_connected = True
                            attempts = 0
                            self._emit("reconnected")
                        except (SessionError, BlueZError) as exc:
                            logger.warning("reconnect attempt %d failed: %s", attempts, exc)
                            self.controller.update_state(last_error=str(exc), connected=False)
                            self._emit("reconnect_failed")
                    else:
                        logger.error("reconnect budget exhausted for %s", self.controller.address)
                        self._emit("reconnect_exhausted")
                        break
            except Exception as exc:  # keep the monitoring thread alive
                logger.exception("monitor iteration error: %s", exc)
                self.controller.update_state(last_error=str(exc))
            self._stop_event.wait(self.poll_interval)
        logger.info("session monitor stopped for %s", self.controller.address)
