"""Write only the advisor journal, outside all device/control locks."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers.storage import Store

_LOGGER = logging.getLogger(__name__)
type Snapshot = dict[str, Any]


class JournalStorage(Store[Snapshot]):
    """The single writer needs an acknowledgement even when HA only logs a WriteError."""

    async def async_save(self, data: Snapshot) -> None:
        self._written = False
        await super().async_save(data)
        # HA defers saves requested during shutdown to its final-write listener.
        if not self._written and self.hass.state is not CoreState.stopping:
            raise OSError("Heating advisor journal write was not acknowledged")

    async def _async_write_data(self, data: dict) -> None:
        await super()._async_write_data(data)
        self._written = True


class AdvisorStore:
    """Coalesce queued snapshots. Never replace an archive we failed to read."""

    def __init__(self, hass: HomeAssistant, store: Store[Snapshot]) -> None:
        self.hass = hass
        self.store = store
        self.worker: asyncio.Task[None] | None = None
        self.error: str | None = None
        self._unreadable = False
        self._closed = False
        self._pending: Callable[[], Snapshot] | None = None

    async def load(self) -> Snapshot | None:
        try:
            snapshot = await self.store.async_load()
        except Exception:
            self._unreadable = True
            self.error = "助手历史读取失败 · 已暂停保存"
            _LOGGER.exception("Could not read the heating advisor journal")
            return None
        self._unreadable = False
        self.error = None
        return snapshot

    def save(self, snapshot: Callable[[], Snapshot]) -> None:
        if self._closed or self._unreadable:
            return
        self._pending = snapshot
        if self.worker is None or self.worker.done():
            self.worker = self.hass.async_create_task(self._flush(), eager_start=False)

    async def _flush(self) -> None:
        while self._pending is not None:
            snapshot, self._pending = self._pending, None
            try:
                await self.store.async_save(snapshot())
            except Exception:
                if not self.error:
                    _LOGGER.exception("Could not serialize or save the heating advisor journal")
                self.error = "助手历史保存失败 · 暂不提供历史判断"
            else:
                self.error = None

    def stop(self) -> asyncio.Task[None] | None:
        """Invalidate queued jobs synchronously. Unload joins the writer, never a heat cycle."""
        self._closed = True
        self._pending = None
        return self.worker if self.worker and not self.worker.done() else None
