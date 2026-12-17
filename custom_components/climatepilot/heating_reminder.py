"""Read-only heating advice, independent of weather compensation and boiler control."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import fsum, isfinite
from typing import TYPE_CHECKING, Any

from homeassistant.components import persistent_notification
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTemperature
from homeassistant.core import Event, callback
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
)
from homeassistant.helpers.storage import Store
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import CONF_HEATING_REMINDER_WEATHER_ENTITY, DOMAIN, HVAC_MODE_HEAT, HVAC_MODE_OFF
from .options_flow import supports_daily_forecast

if TYPE_CHECKING:
    from .coordinator import ClimatePilotCoordinator

_LOGGER = logging.getLogger(__name__)
INDOOR_LIMIT = 18.0
DAILY_LIMIT = 12.0
FORECAST_TIMEOUT = 15
type RoomReading = tuple[str | None, float | None, str | None]


@dataclass(frozen=True)
class Forecast:
    """Two daily highs indexed by the local day when the query was made."""

    today: date
    highs: tuple[float, float] | None = None
    reason: str = "forecast_unavailable"

    @property
    def warm(self) -> bool:
        return self.highs is not None and min(self.highs) > DAILY_LIMIT


def _celsius(value: float, unit: str) -> float:
    # Drop only conversion noise, e.g. 64.4 °F becomes 18.000000000000004.
    if unit == UnitOfTemperature.CELSIUS:
        return value
    return round(TemperatureConverter.convert(value, unit, UnitOfTemperature.CELSIUS), 12)


def _local_date(value: str, now: datetime) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value)
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(now.tzinfo).date() if stamp.tzinfo else None
    except (ValueError, OverflowError):
        return None


def daily_forecast(rows: Any, unit: str | None, now: datetime) -> Forecast:
    """Use local calendar dates; daily providers do not agree on index zero."""
    today = now.date()
    if not isinstance(unit, str) or unit not in TemperatureConverter.VALID_UNITS:
        return Forecast(today, reason="unsupported_unit")
    dates = (today + timedelta(days=1), today + timedelta(days=2))
    incomplete = Forecast(today, reason="forecast_incomplete")
    if not isinstance(rows, list):
        return incomplete
    highs = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = _local_date(row.get("datetime"), now)
        if day not in dates:
            continue
        high = row.get("temperature")
        if day in highs or type(high) not in (int, float) or not isfinite(high):
            return incomplete
        highs[day] = _celsius(high, unit)
    if len(highs) != 2:
        return incomplete
    return Forecast(today, (highs[dates[0]], highs[dates[1]]))


def _missing(reason: str) -> dict[str, str]:
    return {"status": "insufficient", "reason": reason}


def evaluate(
    rooms: list[RoomReading], boiler: str | None, blocked: bool, forecast: Forecast
) -> dict[str, Any] | None:
    """Do not infer off from demand, a paused controller or a missing device."""
    if blocked or boiler == HVAC_MODE_HEAT or any(mode == HVAC_MODE_HEAT for mode, _, _ in rooms):
        return None
    if not rooms:
        return _missing("no_rooms")
    if boiler != HVAC_MODE_OFF:
        return _missing("boiler_unavailable")
    temperatures = []
    for mode, temp, unit in rooms:
        if mode != HVAC_MODE_OFF:
            return _missing("room_unavailable")
        if temp is None or not isfinite(temp):
            return _missing("missing_temperature")
        if not isinstance(unit, str) or unit not in TemperatureConverter.VALID_UNITS:
            return _missing("unsupported_unit")
        temperatures.append(_celsius(temp, unit))
    if forecast.highs is None:
        return _missing(forecast.reason)
    if fsum(temperatures) / len(rooms) > INDOOR_LIMIT or max(forecast.highs) > DAILY_LIMIT:
        return None
    return {
        "status": "suggest",
        "tomorrow": (forecast.today + timedelta(days=1)).isoformat(),
        "day_after": (forecast.today + timedelta(days=2)).isoformat(),
        "tomorrow_high": forecast.highs[0],
        "day_after_high": forecast.highs[1],
    }


class HeatingReminder:
    """One observer per entry. Only the notification latch survives a restart."""

    def __init__(self, co: ClimatePilotCoordinator, entity_id: str) -> None:
        self.co = co
        self.hass = co.hass
        self._initial_options = co.entry.options
        self.entity_id = entity_id
        self.notification_id = f"{DOMAIN}_heating_reminder_{co.system_id}"
        self.store = Store[bool](co.hass, 1, self.notification_id)
        self.forecast = Forecast(co._now().date())
        self._sent: bool | None = None
        self._notice_error = False
        self._dismiss_failed = False
        self._fetch: asyncio.Task | None = None
        self._worker: asyncio.Task | None = None
        self._dirty = False
        self._closed = False

    @callback
    def start(self) -> None:
        # Local top of hour includes midnight even in non-integral UTC offsets.
        unsub = self.co._unsubscribers
        unsub.append(async_track_time_change(self.hass, self.refresh, minute=0, second=0))
        unsub.append(
            async_track_state_change_event(self.hass, [self.entity_id], self._source_changed)
        )
        remaining = self.co._startup_grace - (self.co._now() - self.co._started_at).total_seconds()
        if remaining > 0:
            unsub.append(async_call_later(self.hass, remaining, self.recheck))
        self.refresh()

    def _current(self) -> bool:
        entry = self.co.entry
        key = CONF_HEATING_REMINDER_WEATHER_ENTITY
        return not self._closed and entry.options.get(key, entry.data.get(key)) == self.entity_id

    def _available(self) -> bool:
        state = self.hass.states.get(self.entity_id)
        return bool(
            state
            and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            and supports_daily_forecast(self.hass, self.entity_id)
        )

    @callback
    def _source_changed(self, event: Event) -> None:
        old = event.data["old_state"]
        new = event.data["new_state"]
        if (
            old is None
            or new is None
            or old.state in (STATE_UNKNOWN, STATE_UNAVAILABLE)
            or new.state in (STATE_UNKNOWN, STATE_UNAVAILABLE)
            or any(
                old.attributes.get(k) != new.attributes.get(k)
                for k in ("temperature_unit", "supported_features")
            )
        ):
            if self._fetch:
                self._fetch.cancel()
                self._fetch = None
            self.forecast = Forecast(self.co._now().date())
            self.refresh()

    @callback
    def refresh(self, _now: datetime | None = None) -> None:
        if not self._current():
            return
        today = self.co._now().date()
        if not self._available():
            self.forecast = Forecast(today)
            self.recheck()
            return
        if self._fetch and not self._fetch.done():
            return
        self._fetch = self.hass.async_create_task(self._query(), eager_start=False)
        if self.forecast.today != today:
            self.recheck()

    async def _query(self) -> None:
        now = self.co._now()
        forecast = Forecast(now.date())
        try:
            state = self.hass.states.get(self.entity_id)
            unit = state.attributes.get("temperature_unit") if state else None
            async with asyncio.timeout(FORECAST_TIMEOUT):
                response = await self.hass.services.async_call(
                    "weather",
                    "get_forecasts",
                    {"entity_id": self.entity_id, "type": "daily"},
                    blocking=True,
                    return_response=True,
                )
            forecast = daily_forecast(response[self.entity_id]["forecast"], unit, now)
        except Exception:
            _LOGGER.warning("Could not load daily weather for heating reminder", exc_info=True)
        if not self._current() or self._fetch is not asyncio.current_task():
            return
        self._fetch = None
        if now.date() != self.co._now().date():
            self.refresh()
            return
        self.forecast = forecast
        self.recheck()

    def _report(self) -> dict[str, Any] | None:
        co = self.co
        if not self._current() or co._heating.pending or co._heating.error:
            return None
        rooms = []
        for zone in co.zones.values():
            snap = co.adapter.snapshot(zone.entity_id)
            state = self.hass.states.get(zone.entity_id)
            # Native climate states use HA's configured display unit.
            unit = (
                state.attributes.get("temperature_unit", self.hass.config.units.temperature_unit)
                if state
                else None
            )
            rooms.append((snap.state, snap.current_temperature, unit))
        boiler = co.adapter.snapshot(co.boiler_entity).state if co.boiler_entity else None
        today = co._now().date()
        forecast = (
            self.forecast if self._available() and self.forecast.today == today else Forecast(today)
        )
        return evaluate(rooms, boiler, co.state_machine.heat_requested, forecast)

    @callback
    def recheck(self, _now: datetime | None = None) -> None:
        """Coalesce state events and defer all I/O past the control cycle."""
        if not self._current():
            return
        self._dirty = True
        if self._worker is None or self._worker.done():
            self._worker = self.hass.async_create_task(self._process(), eager_start=False)

    async def _process(self) -> None:
        while self._dirty and self._current():
            self._dirty = False
            try:
                report = self._report()
                if report and report["status"] == "suggest" and not self.co._grace_elapsed:
                    # A reload must not clear the unread notice from the previous
                    # instance merely because startup protection is active.
                    report = None
                else:
                    await self._sync_notification(report)
            except Exception:
                _LOGGER.exception("Heating reminder unavailable")
                self._dismiss()
                report = _missing("reminder_unavailable")
            if not self._current() or self._dirty:
                continue
            if self._dismiss_failed and (not report or report["status"] != "suggest"):
                report = {"status": "dismiss_failed", "notification_error": True}
            elif report and (self._notice_error or self._dismiss_failed):
                report = {**report, "notification_error": True}
            if self.co.heating_reminder != report:
                self.co.heating_reminder = report
                self.co.async_update_listeners()

    async def _save(self, sent: bool) -> None:
        await self.store.async_save(sent)
        # HA Store may log a write error without propagating it.
        if await self.store.async_load() is not sent:
            raise OSError("Heating reminder state was not saved")
        self._sent = sent

    async def _sync_notification(self, report: dict[str, Any] | None) -> None:
        suggest = bool(report and report["status"] == "suggest")
        if not suggest:
            # During rollover retain the generic notice until the new forecast
            # arrives. A room opening still withdraws it immediately.
            if (
                self._fetch
                and self.forecast.today != self.co._now().date()
                and report == _missing("forecast_unavailable")
            ):
                return
            self._dismiss()
        try:
            if self._sent is None:
                saved = await self.store.async_load()
                if saved is not None and not isinstance(saved, bool):
                    raise ValueError("Invalid heating reminder state")
                self._sent = bool(saved)
            if not self._current():
                return
            if (
                self._sent
                and self.forecast.warm
                and self.forecast.today == self.co._now().date()
                and self._available()
            ):
                await self._save(False)
                self._notice_error = False
            if not suggest or self._sent:
                return
            await self._save(True)
            if not self.co._grace_elapsed or self._report() != report:
                await self._save(False)
                self._dirty = True
                return
            persistent_notification.async_create(
                self.hass,
                "建议开启地暖。详情见采暖总览。",
                title="开暖提醒",
                notification_id=self.notification_id,
            )
            self._notice_error = False
        except Exception:
            self._notice_error = True
            _LOGGER.exception("Cannot confirm heating reminder delivery")

    def _dismiss(self) -> None:
        try:
            persistent_notification.async_dismiss(self.hass, self.notification_id)
            self._dismiss_failed = False
        except Exception:
            self._dismiss_failed = True
            _LOGGER.exception("Cannot dismiss heating reminder")

    @callback
    def stop(self) -> asyncio.Task[None] | None:
        # A settings save reloads the entry even when the source is unchanged.
        # The replacement will re-evaluate the existing notice after loading.
        keep_notice = self._current() and self.co.entry.options != self._initial_options
        self._closed = True
        if self._fetch:
            self._fetch.cancel()
        if not keep_notice:
            self._dismiss()
        return self._worker if self._worker and not self._worker.done() else None
