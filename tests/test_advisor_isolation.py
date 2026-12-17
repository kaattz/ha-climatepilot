"""Replay identical HA control inputs with no observer, healthy and failed observers."""

import asyncio
from contextlib import nullcontext
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from test_coordinator_smoke import (
    BOILER,
    LIVING,
    MASTER,
    T0,
    calls_to,
    run_cycle,
    set_state,
    verified_controller,
)
from test_coordinator_smoke import hass as hass
from test_heating_reminder import install, result
from test_heating_reminder import weather as weather
from test_heating_switches import setup, switch, written

from custom_components.climatepilot.advisor_runtime import AdvisorRuntime


async def block_write(advisor, release):
    started = asyncio.Event()

    async def blocked(data):
        started.set()
        await release.wait()

    advisor.journal.store.async_save = blocked
    advisor.persist()
    await asyncio.wait_for(started.wait(), 2)


async def test_control_writes_are_independent_of_advisor_latency_and_failure(hass):
    sequences = []
    for variant in ("disabled", "normal", "slow", "failed"):
        co = verified_controller(hass)
        set_state(hass, BOILER, "off", {**hass.states.get(BOILER).attributes, "temperature": 52})
        hass._climatepilot_calls.clear()
        release = asyncio.Event()
        if variant != "disabled":
            co._start_advisor()
            await hass.async_block_till_done()
            journal = co.advisor.journal
            assert not journal.error
            if variant == "slow":
                await block_write(co.advisor, release)
            elif variant == "failed":
                journal.store.async_save = AsyncMock(side_effect=OSError("disk full"))
                co.advisor.persist()
                await journal.worker
                assert journal.error
        try:
            async with asyncio.timeout(4):
                for seconds in (0, 61, 241):
                    await run_cycle(co, T0 + timedelta(seconds=seconds))
                    await asyncio.sleep(0)
            sequences.append((calls_to(hass, "climate"), co.state_machine.heat_requested))
        finally:
            release.set()
            await hass.async_block_till_done()
            if co.advisor:
                co.advisor.stop()
    assert all(sequence == sequences[0] for sequence in sequences[1:])
    assert {data["entity_id"] for _, data in sequences[0][0]} == {BOILER, LIVING, MASTER}
    assert {service for service, _ in sequences[0][0]} == {"set_hvac_mode", "set_temperature"}


async def test_last_close_and_restore_do_not_wait_for_advisor_disk(hass):
    trials = []
    for variant in ("disabled", "normal", "slow"):
        co = setup(hass)
        hass._climatepilot_calls.clear()
        release = asyncio.Event()
        if variant != "disabled":
            co._start_advisor()
            await hass.async_block_till_done()
            if variant == "slow":
                await block_write(co.advisor, release)
        try:
            async with asyncio.timeout(4):
                await switch(co, True)
                await switch(co, False, "master_bedroom")
                await switch(co, False)
            assert co.control_mode == "paused" and not co.heating_controls["on"]
            assert co.heating_controls["restore_count"] == 1
        finally:
            release.set()
            await hass.async_block_till_done()
            if co.advisor:
                co.advisor.stop()
        count = len(written(hass))
        replacement = setup(hass)
        await replacement._async_restore_state()
        if variant != "disabled":
            replacement._start_advisor()
            await hass.async_block_till_done()
        await run_cycle(replacement)
        assert len(written(hass)) == count
        await switch(replacement, True)
        assert written(hass)[count:] == [(LIVING, "heat")]
        trials.append(calls_to(hass, "climate"))
        if replacement.advisor:
            replacement.advisor.stop()
    assert trials[0] == trials[1] == trials[2]


async def test_notification_dedup_survives_advisor_failure(hass, weather):
    co = install(hass)
    with patch.object(co, "_start_advisor"):
        co.async_setup_listeners()
    await hass.async_block_till_done()
    assert co.heating_reminder == result()
    assert len(weather["added"]) == 1
    co.async_shutdown_listeners()

    for broken in (False, True):
        co = install(hass)
        fault = patch.object(AdvisorRuntime, "frame", side_effect=ValueError("bad sample"))
        with fault if broken else nullcontext():
            co.async_setup_listeners()
            await hass.async_block_till_done()
            assert bool(co.advisor.error) == broken
            assert co.heating_reminder == result()
            assert len(weather["added"]) == 1
            co.async_shutdown_listeners()
    assert not calls_to(hass, "climate")
