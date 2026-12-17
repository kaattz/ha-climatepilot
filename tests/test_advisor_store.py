"""The derived journal is disposable, independent and single-writer."""

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from custom_components.climatepilot.advisor_store import AdvisorStore


@pytest.fixture
def journal():
    hass = MagicMock()
    hass.async_create_task.side_effect = lambda c, **kw: asyncio.create_task(c)
    store = AsyncMock()
    store.async_load.return_value = None
    return AdvisorStore(hass, store)


async def test_last_snapshot_wins_without_parallel_saves(journal):
    entered, finish = asyncio.Event(), asyncio.Event()
    snapshots = []

    async def write(data):
        snapshots.append(data)
        entered.set()
        await finish.wait()

    journal.store.async_save.side_effect = write
    journal.save(lambda: {"count": 1})
    await entered.wait()
    journal.save(lambda: {"count": 2})
    journal.save(lambda: {"count": 3})
    assert snapshots == [{"count": 1}]
    finish.set()
    await journal.worker
    assert snapshots == [{"count": 1}, {"count": 3}]
    assert journal.error is None


async def test_unload_drains_started_write_but_disarms_late_callbacks(journal):
    started, release = asyncio.Event(), asyncio.Event()
    disk = {}

    async def slow_write(data):
        started.set()
        await release.wait()
        disk.update(data)

    journal.store.async_save.side_effect = slow_write
    journal.save(lambda: {"old": 1})
    await started.wait()
    journal.save(lambda: {"queued": 2})
    waiting = journal.stop()
    assert not waiting.done()
    release.set()
    await waiting
    assert disk == {"old": 1}

    # This fixture owns the isolated disk. There is no production clear API.
    journal.store.async_load.side_effect = lambda: disk.copy() or None
    journal.store.async_remove.side_effect = OSError("read-only test disk")
    with pytest.raises(OSError, match="read-only"):
        await journal.store.async_remove()
    assert await AdvisorStore(journal.hass, journal.store).load() == {"old": 1}
    journal.store.async_remove.side_effect = disk.clear
    await journal.store.async_remove()
    journal.save(lambda: {"late": 3})
    assert journal.store.async_save.await_count == 1
    reopened = AdvisorStore(journal.hass, journal.store)
    assert await reopened.load() is None


async def test_failed_load_never_overwrites_an_unread_archive(journal):
    journal.store.async_load.side_effect = OSError("busy")
    assert await journal.load() is None
    assert journal.error
    journal.save(lambda: {"count": 1})
    journal.store.async_save.assert_not_awaited()
    journal.store.async_load.side_effect = None
    journal.store.async_load.return_value = {"count": 17}
    assert await journal.load() == {"count": 17}
    assert journal.error is None


async def test_failed_serialization_and_write_are_visible_and_recover(journal):
    journal.save(MagicMock(side_effect=ValueError("bad data")))
    await journal.worker
    assert journal.error
    journal.store.async_save.side_effect = OSError("full")
    journal.save(lambda: {"count": 1})
    await journal.worker
    assert journal.error
    journal.store.async_save.side_effect = None
    journal.save(lambda: {"count": 2})
    await journal.worker
    journal.store.async_save.assert_awaited_with({"count": 2})
    assert journal.error is None
