"""Weather slots use local forecast hours and independent room evidence."""

import asyncio
from datetime import UTC, datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.climatepilot.daytime_heating import DaytimeHeating, hourly, summarize
from custom_components.climatepilot.daytime_settings import DEFAULT_DAYTIME
from custom_components.climatepilot.models import Schedule, ScheduleSlot

NOW = datetime(2026, 12, 18, 9, tzinfo=timezone(timedelta(hours=8)))
HOUR = timedelta(hours=1)
DAY = 24 * HOUR
SLOT = (NOW, NOW + 8 * HOUR)
PRIMARY = "weather.primary"
BACKUP = "weather.secondary"
LUX = "sensor.balcony"
SCHEDULE = Schedule(
    (
        ScheduleSlot(time(9), 19, weather=True),
        ScheduleSlot(time(17), 22),
    )
)


def rows(temp=6, condition="sunny", start=NOW, size=8):
    return [
        {
            "datetime": (start + i * HOUR).replace(minute=48).astimezone(UTC).isoformat(),
            "temperature": temp,
            "condition": condition,
        }
        for i in range(size)
    ]


def combined(points, unit="°C", now=NOW):
    return summarize(hourly(points, unit, now), SLOT, now, PRIMARY)


def test_local_hours_are_deduplicated_and_not_mixed_between_days():
    points = rows(50, "rainy", size=6)
    fc = combined([*points, *rows(100, start=NOW + DAY)], "°F")
    assert (fc.mean, fc.column) == (10, 2)
    assert combined(points[:5] * 3) is None
    assert combined(rows(), "unknown") is None
    assert combined(rows(condition="unknown")) is None
    assert combined(rows(temp=float("nan"))) is None
    assert combined(rows(temp=True)) is None
    assert combined([{**p, "datetime": "2026-12-18T09:00:00"} for p in rows()]) is None
    assert combined(rows(), now=NOW + 6 * HOUR) is None
    assert combined(rows()[4:], now=NOW + 4 * HOUR).mean == 6


def test_non_integral_slot_weights_both_hours_by_overlap():
    start = NOW + timedelta(minutes=55)
    period = start, start + HOUR
    hours = {NOW: (16, 0), NOW + HOUR: (-2, 2)}
    # A fully prefetched short slot includes five sunny and 55 rainy minutes.
    fc = summarize(hours, period, NOW, PRIMARY)
    assert (fc.mean, fc.column) == (-0.5, 2)
    assert summarize({NOW: hours[NOW]}, period, NOW, PRIMARY) is None
    assert summarize(hours, period, start + timedelta(minutes=1), PRIMARY) is None


def test_partial_hour_coverage_requires_two_thirds_of_slot():
    hours = {NOW + HOUR: (6, 0)}
    start = NOW + timedelta(minutes=40)
    assert summarize(hours, (start, start + HOUR), NOW, PRIMARY).mean == 6
    start -= timedelta(minutes=1)
    assert summarize(hours, (start, start + HOUR), NOW, PRIMARY) is None


def test_late_start_requires_three_actual_hours_remaining():
    cutoff = SLOT[1] - 3 * HOUR
    assert combined(rows(), now=cutoff).mean == 6
    assert combined(rows(), now=cutoff + timedelta(seconds=1)) is None


@pytest.mark.parametrize(
    "key,value",
    [
        ("precipitation", 0.1),
        ("precipitation_probability", 60),
        ("cloud_coverage", 70),
    ],
)
def test_hourly_weather_shares(key, value):
    points = rows()
    for p in points[:2]:
        p[key] = value
    assert combined(points).column == 0
    points[2][key] = value
    assert combined(points).column == 1
    points[3][key] = value
    assert combined(points).column == 2


class Setup:
    def __init__(self, points=None, *, schedule=SCHEDULE, **settings):
        self.now = NOW
        self.rows = {PRIMARY: rows() if points is None else points, BACKUP: []}
        self.schedule = schedule
        self.entities = {
            entity: SimpleNamespace(
                state="sunny", attributes={"temperature_unit": "°C", "supported_features": 2}
            )
            for entity in self.rows
        }
        self.calls = []
        self.tasks = []
        self.hass = SimpleNamespace(
            states=self.entities,
            services=SimpleNamespace(async_call=self.call),
            async_create_task=self.task,
        )
        self.zones = {name: SimpleNamespace(entity_id="climate." + name) for name in ("a", "b")}
        self.config = {
            **DEFAULT_DAYTIME,
            "mode": "preview",
            "weather_entity": PRIMARY,
            "backup_entity": BACKUP,
            "lux_entity": LUX,
            **settings,
        }
        self.async_request_refresh = AsyncMock()
        self.engine = DaytimeHeating(self, self.config)

    def _now(self):
        return self.now

    def zone_schedule(self, zid):
        return self.schedule

    def task(self, coroutine, **kwargs):
        self.tasks.append(asyncio.create_task(coroutine))
        return self.tasks[-1]

    async def call(self, domain, service, data, *, blocking, return_response):
        assert (domain, service, data["type"]) == ("weather", "get_forecasts", "hourly")
        assert blocking and return_response
        entity = data["entity_id"]
        self.calls.append(entity)
        if isinstance(self.rows[entity], Exception):
            raise self.rows[entity]
        return {entity: {"forecast": self.rows[entity]}}

    def observe(self, minutes=0, outdoor=6, lux=10000):
        self.now = NOW + timedelta(minutes=minutes)
        self.entities[LUX] = SimpleNamespace(
            state=str(lux), attributes={"unit_of_measurement": "lx"}, last_reported=self.now
        )
        self.engine.update(self.now, outdoor)

    async def load(self, minutes=0, **kwargs):
        self.observe(minutes, **kwargs)
        await asyncio.gather(*self.tasks)

    def decide(self, indoor=20.5, *, zid="a", request=True, sun=True, step=0.5, skip=None):
        return self.engine.decide(
            zid,
            self.now,
            self.schedule,
            indoor=indoor,
            reported_at=self.now,
            request=request,
            sun_exposed=sun,
            step=step,
            skip=skip,
        )


@pytest.mark.parametrize(
    "temp,weather,base",
    [
        (4.99, "sunny", 22),
        (5, "sunny", 21),
        (6, "sunny", 21),
        (9.99, "partlycloudy", 21.5),
        (10, "rainy", 21.5),
        (13, "rainy", 20.5),
        (16, "sunny", 19),
    ],
)
async def test_matrix_and_separate_tomorrow_preview(temp, weather, base):
    s = Setup([*rows(temp, weather), *rows(14, start=NOW + DAY)])
    await s.load(-60, outdoor=15)
    result = s.decide()
    assert result["target"] is None
    assert result["next"]["slot"] == "09:00"
    assert result["next"]["base"] == base
    await s.load(outdoor=15)
    result = s.decide()
    assert result["target"] == result["base"] == base
    assert result["tomorrow"]["base"] == 19
    assert result["tomorrow"]["mean"] == 14
    assert BACKUP not in s.calls
    s.async_request_refresh.assert_not_called()


@pytest.mark.parametrize(
    "preset,cloudy,sunny,cold_floor",
    [("eco", 20, 19, 20.5), ("balanced", 21, 19, 21), ("comfort", 21.5, 20, 21.5)],
)
async def test_preferences_apply_to_today_tomorrow_and_cold_floor(
    preset, cloudy, sunny, cold_floor
):
    s = Setup([*rows(11, "partlycloudy"), *rows(14, "sunny", start=NOW + DAY)], preset=preset)
    await s.load(outdoor=15)
    result = s.decide(indoor=21)
    assert result["target"] == result["base"] == cloudy
    assert result["tomorrow"]["base"] == sunny
    s = Setup(rows(14, "sunny"), preset=preset)
    await s.load(outdoor=6)
    result = s.decide(indoor=21)
    assert result["base"] == sunny
    assert result["target"] == result["cold_floor"] == cold_floor


async def test_no_fetch_off_and_no_control_on_missing_weather():
    s = Setup(mode="off")
    await s.load()
    assert not s.calls
    assert s.decide()["target"] is None
    s = Setup(rows(size=3))
    s.rows[BACKUP] = rows(size=4, start=NOW + 4 * HOUR)
    await s.load()
    assert s.decide()["target"] is None
    assert s.calls == [PRIMARY, BACKUP]


async def test_timeout_fallback_coalescing_and_cancellation():
    s = Setup(TimeoutError(), mode="auto")
    s.rows[BACKUP] = rows(10, "rainy")
    s.observe()
    await s.load()
    assert s.calls == [PRIMARY, BACKUP]
    s.async_request_refresh.assert_awaited_once()
    assert s.decide()["source"] == BACKUP
    s = Setup()
    s.observe()
    pending = s.engine.stop()
    await asyncio.gather(pending, return_exceptions=True)
    assert pending.cancelled()


async def test_actual_cold_guard_and_its_delayed_release():
    s = Setup(rows(14))
    await s.load()
    assert s.decide(sun=False)["target"] == 21
    for minutes in [15, 30, 44, 45]:
        s.observe(minutes, outdoor=11)
        assert s.decide(sun=False)["target"] == (19 if minutes == 45 else 21)
    s.observe(46, outdoor=None)
    assert "室外" in s.decide()["reason"]
    assert s.decide(indoor=None)["target"] is None
    assert s.decide(skip="手动优先")["reason"] == "手动优先"


async def test_probe_outage_keeps_cold_floor_and_restarts_warm_timer():
    s = Setup(rows(14))
    await s.load(outdoor=6)
    assert s.decide()["target"] == 21
    s.observe(2, outdoor=11)
    s.observe(15, outdoor=None)
    report = s.decide()
    assert report["target"] == 21
    assert "室外实测无效" in report["reason"]
    s.observe(16, outdoor=10.5)
    assert s.decide()["target"] == 21
    for minute in (17, 46, 47):
        s.observe(minute, outdoor=11)
        assert s.decide()["target"] == (19 if minute == 47 else 21)


async def warming(s, **kwargs):
    await s.load()
    for minute in (0, 2, 5, 15, 25, 28, 30):
        s.observe(minute)
        result = s.decide(20.2 if minute < 25 else 20.6, **kwargs)
    return result


async def test_direct_sun_only_and_return_when_cooling():
    s = Setup()
    assert (await warming(s))["target"] == 20.5
    assert s.decide(zid="b", sun=False)["target"] == 21
    s.observe(35)
    assert s.decide(20.6, request=False)["target"] == 20.5
    s.observe(40)
    assert s.decide(20.4)["target"] == 21
    s.observe(41)
    assert s.decide(20.6)["target"] == 21


@pytest.mark.parametrize(
    "kwargs", [{"sun": False}, {"request": False}, {"request": None}, {"step": 1}]
)
async def test_no_lowering_without_eligibility(kwargs):
    assert (await warming(Setup(), **kwargs))["target"] == 21


async def test_spike_and_unchanged_room_do_not_count_as_warming():
    s = Setup()
    await s.load()
    for minute in (0, 2, 5, 15, 25, 28, 30):
        s.observe(minute)
        assert s.decide(20.6 if minute == 30 else 20.2)["target"] == 21
        assert s.decide(20.6, zid="b")["target"] == 21


async def test_weak_light_hysteresis_and_room_guard():
    s = Setup(rows(14))
    await s.load(outdoor=15, lux=1000)
    for minute in (0, 15, 30, 44, 45):
        s.observe(minute, outdoor=15, lux=1000)
        assert s.decide()["target"] == (20 if minute == 45 else 19)
        assert s.decide(19.8, zid="b", sun=False)["target"] == 20
    for minute in (46, 60, 75, 90, 91):
        await s.load(minute, outdoor=15, lux=3000)
        assert s.decide()["target"] == (19 if minute == 91 else 20)
        assert s.decide(20.6, zid="b", sun=False)["target"] == (19 if minute >= 76 else 20)


async def test_forecast_latch_restart_config_change_and_early_return():
    s = Setup(rows(10, "rainy"))
    await s.load()
    assert s.decide()["target"] == 21.5
    assert "before_restore" not in s.decide()
    saved = s.engine.dump()
    s.rows[PRIMARY] = rows(14)
    await s.load(70)
    assert s.decide()["target"] == 21.5
    s.engine = DaytimeHeating(s, s.config)
    s.engine.restore(saved)
    await s.load(360)
    decision = s.decide()
    assert decision["before_restore"] == 21.5
    assert decision["target"] == 22
    s = Setup(rows(10, "rainy"), early_restore=False)
    s.engine.restore(saved)
    await s.load(360)
    assert s.decide()["target"] is None
    await s.load(480)
    assert s.decide()["target"] is None


async def test_sunlight_can_fade_temporarily_but_not_forever():
    s = Setup()
    assert (await warming(s))["target"] == 20.5
    for minute in (31, 45, 50, 51):
        s.observe(minute, lux=3000)
        assert s.decide(20.7)["target"] == (21 if minute == 51 else 20.5)
    await s.load(60)
    assert s.decide(20.7)["target"] == 21


async def test_stale_lux_and_invalid_request_cancel_sunlight():
    s = Setup()
    assert (await warming(s))["target"] == 20.5
    assert s.decide(20.6, request=None)["target"] == 21
    s = Setup()
    assert (await warming(s))["target"] == 20.5
    s.entities[LUX].last_reported = NOW - HOUR
    s.engine.update(s.now, 6)
    assert s.decide(20.6)["target"] == 21
    assert "照度" in s.decide(20.6)["reason"]


async def test_only_confirmed_integer_steps_and_no_restart_of_solar_reduction():
    s = Setup()
    await s.load()
    for minute in (0, 2, 5, 15, 25, 28, 30):
        s.observe(minute)
        current = s.decide(20 if minute < 25 else 21)
        assert s.decide(20 if minute < 30 else 21, zid="b")["target"] == 21
    assert current["target"] == 20.5
    saved = s.engine.dump()
    s.engine = DaytimeHeating(s, s.config)
    s.engine.restore(saved)
    assert (await warming(s))["target"] == 21


async def test_distinct_weather_intervals_use_their_own_floor_and_preview():
    schedule = Schedule(
        (
            ScheduleSlot(time(9), 21.5, weather=True),
            ScheduleSlot(time(12), 22),
            ScheduleSlot(time(13), 19, weather=True),
            ScheduleSlot(time(17), 22),
        )
    )
    s = Setup([*rows(size=3), *rows(10, "rainy", start=NOW + 4 * HOUR, size=4)], schedule=schedule)
    await s.load()
    result = s.decide()
    assert result["base"] == 21
    assert result["target"] == result["next"]["base"] == 21.5
    assert result["next"]["slot"] == "13:00"
    await s.load(180)
    assert s.decide()["target"] is None
    await s.load(240)
    assert s.decide()["condition"] == "阴雨"


async def test_cross_midnight_slot_non_integral_start_and_end():
    schedule = Schedule(
        (
            ScheduleSlot(time(21, 30), 19, weather=True),
            ScheduleSlot(time(4, 30), 22),
        )
    )
    s = Setup(rows(6, start=NOW + 12 * HOUR, size=8), schedule=schedule)
    await s.load(12 * 60 + 30)
    assert s.decide()["slot"] == "21:30"
    await s.load(15 * 60 + 30)
    assert s.decide()["target"] == 21
    await s.load(19 * 60 + 30)
    assert s.decide()["target"] is None


async def test_midnight_keeps_the_active_forecast_with_less_than_three_hours_left():
    schedule = Schedule(
        (ScheduleSlot(time(21, 30), 19, weather=True), ScheduleSlot(time(1, 30), 22))
    )
    s = Setup(rows(6, start=NOW + 12 * HOUR, size=8), schedule=schedule, early_restore=False)
    for minute in (750, 780, 840, 885, 900, 915):
        await s.load(minute)
        assert s.decide()["target"] == 21
    # A different binding cannot inherit the prior room's locked forecast.
    s.zones["a"].entity_id = "climate.replaced"
    assert s.decide()["target"] is None
    await s.load(990)
    assert s.decide()["slot"] is None


@pytest.mark.parametrize("gap, expected", [(5, 20), (60, 19)])
async def test_restored_weak_adjustment_requires_recent_light_evidence(gap, expected):
    s = Setup(rows(14), early_restore=False)
    for minute in (0, 15, 30, 45):
        await s.load(minute, outdoor=15, lux=1000)
        s.decide()
    assert s.decide()["target"] == 20
    saved = s.engine.dump()
    s.engine = DaytimeHeating(s, s.config)
    s.engine.restore(saved)
    await s.load(45 + gap, outdoor=15, lux=10000)
    decision = s.decide()
    assert decision["target"] == expected
    assert decision["companion_blocked"] is (expected == 20)


async def test_preview_does_not_block_and_old_preview_does_not_control_a_new_slot():
    s = Setup()
    s.refresh_daytime_preview = Mock()
    await s.load(-3 * 60)
    assert s.decide()["next"]["base"] == 21
    s.rows[PRIMARY] = rows(10, "rainy")
    s.observe()
    assert s.decide()["waiting"]
    await asyncio.gather(*s.tasks)
    assert s.decide()["target"] == 21.5
    assert s.refresh_daytime_preview.call_count == 2
    s.async_request_refresh.assert_not_called()


async def test_source_unit_changes_precipitation_threshold():
    s = Setup([{**p, "precipitation": 0.01} for p in rows()])
    s.entities[PRIMARY].attributes["precipitation_unit"] = "in"
    await s.load()
    assert s.decide()["condition"] == "阴雨"


async def test_changed_room_and_date_ignore_cached_forecast():
    s = Setup()
    await s.load()
    assert s.decide()["target"] == 21
    saved = s.engine.dump()
    s = Setup([])
    s.engine.restore(saved)
    s.zones["a"].entity_id = "climate.new_room"
    await s.load()
    assert s.decide()["target"] is None
    s = Setup([])
    s.now = NOW + DAY
    s.engine.restore(saved)
    await s.load(24 * 60)
    assert s.decide()["target"] is None


async def test_backup_coverage_for_tomorrow_never_replaces_live_source():
    s = Setup()
    s.rows[BACKUP] = [*rows(10, "rainy"), *rows(14, start=NOW + DAY)]
    await s.load()
    result = s.decide()
    assert result["source"] == PRIMARY
    assert result["tomorrow"]["source"] == BACKUP
    assert result["backup"] is False
    assert result["tomorrow"]["backup"] is True
    for minute in (10, 20, 30, 40, 50):
        s.observe(minute)
    assert s.calls == [PRIMARY, BACKUP]
    s.rows[PRIMARY] = []
    await s.load(60)
    assert s.decide()["source"] == PRIMARY
    assert s.decide()["target"] == 21


async def test_short_slot_valid_when_fully_forecast_but_not_when_restarted_late():
    schedule = Schedule(
        (
            ScheduleSlot(time(9), 19, weather=True),
            ScheduleSlot(time(11), 22),
        )
    )
    s = Setup(rows(size=2), schedule=schedule)
    await s.load()
    assert s.decide()["target"] == 21
    s = Setup(rows(size=2), schedule=schedule)
    await s.load(60)
    assert s.decide()["target"] is None


async def test_unreported_continuous_brightness_is_not_a_valid_solar_signal():
    s = Setup()
    await s.load()
    s.decide(20.2)
    for minute in (20, 21):
        s.now = NOW + minute * timedelta(minutes=1)
        s.engine.update(s.now, 6)
        s.decide(20.2)
    for minute in (35, 45, 48, 50):
        s.observe(minute)
        assert s.decide(20.6)["target"] == 21


async def test_protection_floors_round_up_on_whole_degree_devices():
    s = Setup(rows(14), protection=20.5)
    await s.load(outdoor=15)
    assert s.decide(20, step=1)["target"] == 21
    assert s.decide(20, zid="b", step=0.5)["target"] == 20.5
    s = Setup(rows(14), preset="eco")
    await s.load()
    assert s.decide(21, step=1)["target"] == 21


async def test_hour_rollover_discards_out_of_date_response_but_still_refreshes():
    s = Setup(mode="auto")
    s.observe(-1)
    s.now = NOW
    await asyncio.gather(*s.tasks)
    s.async_request_refresh.assert_awaited_once()
    s.rows[PRIMARY] = rows(10, "rainy")
    await s.load()
    assert s.decide()["target"] == 21.5
