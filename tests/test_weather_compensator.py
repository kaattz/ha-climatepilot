"""Unit tests for the pure weather compensation engine (design doc 7).

These tests must run without Home Assistant: ``weather_compensator`` is a pure
engine, and several tests assert that property directly.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO_ROOT))

# Defensive isolation: see the note in tests/test_heat_source.py. The engine
# itself must not import HA (asserted below); this guard only keeps the *test
# module* importable when the package ``__init__.py`` regresses.
try:  # pragma: no cover - import guard
    import custom_components.climatepilot as _real_package  # noqa: F401
except Exception as _import_error:  # pragma: no cover - defensive fallback
    # Loud, not silent on purpose: the engines are fine, but the integration
    # package just failed to import. Printing it here means the real cause is
    # visible instead of surfacing later as a confusing error in a module
    # that merely happened to import the package first.
    import sys as _sys
    import types

    print(
        f"\n[engine-test isolation] custom_components.climatepilot failed to "
        f"import: {type(_import_error).__name__}: {_import_error}\n"
        f"[engine-test isolation] falling back to a stub so the pure-engine "
        f"tests still run. THE INTEGRATION ITSELF IS BROKEN - see "
        f"tests/test_integration_setup.py for the real failure.\n",
        file=_sys.stderr,
    )

    _parent = sys.modules.get("custom_components")
    if _parent is None:
        _parent = types.ModuleType("custom_components")
        sys.modules["custom_components"] = _parent
    _parent.__path__ = [str(_REPO_ROOT / "custom_components")]  # type: ignore[attr-defined]

    _stub = types.ModuleType("custom_components.climatepilot")
    _stub.__path__ = [str(_REPO_ROOT / "custom_components" / "climatepilot")]  # type: ignore[attr-defined]
    sys.modules["custom_components.climatepilot"] = _stub
    _parent.climatepilot = _stub  # type: ignore[attr-defined]

from custom_components.climatepilot import weather_compensator as wc
from custom_components.climatepilot.const import (
    FEEDBACK_STALE,
    FEEDBACK_UNAVAILABLE,
    FEEDBACK_VALID,
    REASON_RANGE_CLAMP,
    REASON_THROTTLED,
    REASON_TOLERANCE,
    REASON_WEATHER_STALE,
    WEATHER_MODE_APPLY,
    WEATHER_MODE_SUGGEST,
)
from custom_components.climatepilot.models import WeatherCurve
from custom_components.climatepilot.weather_compensator import (
    CompensationResult,
    WeatherCompensator,
    WeatherReading,
)

T0 = datetime(2026, 1, 15, 8, 0, tzinfo=UTC)
CURVE = WeatherCurve()
MODULE_PATH = Path(wc.__file__)


def reading(
    value: float | None, at: datetime | None = T0, quality: str = FEEDBACK_VALID
) -> WeatherReading:
    """Build a reading whose age relative to ``T0`` is zero."""
    return WeatherReading(value=value, updated_at=at, quality=quality)


def compensator(**kwargs) -> WeatherCompensator:
    kwargs.setdefault("mode", WEATHER_MODE_APPLY)
    return WeatherCompensator(CURVE, **kwargs)


# ---------------------------------------------------------------------------
# Module purity / clock discipline
# ---------------------------------------------------------------------------
def test_module_does_not_import_homeassistant() -> None:
    """The engine must stay importable without Home Assistant."""
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    offenders = [name for name in imported if name.split(".")[0] == "homeassistant"]
    assert offenders == [], f"homeassistant imported: {offenders}"


@pytest.mark.parametrize("forbidden", ["now", "utcnow", "today", "time"])
def test_engine_never_reads_the_wall_clock(forbidden: str) -> None:
    """All time must arrive through ``now``; no ambient clock access."""
    source = inspect.getsource(wc)
    assert f"datetime.{forbidden}(" not in source
    assert f"time.{forbidden}(" not in source


# ---------------------------------------------------------------------------
# Curve / clamping
# ---------------------------------------------------------------------------
def test_supply_follows_the_linear_curve() -> None:
    """Outdoor 0C -> 45C and 15C -> 40C per the design doc curve."""
    comp = compensator()
    assert comp.evaluate(reading(0.0), T0).suggested == pytest.approx(45.0)
    assert comp.evaluate(reading(15.0), T0).suggested == pytest.approx(40.0)
    mid = comp.evaluate(reading(7.5), T0).suggested
    assert mid == pytest.approx(42.5)


def test_clamped_at_both_ends_with_reason_code() -> None:
    """Extrapolating past the range clamps and flags REASON_RANGE_CLAMP.

    The curve slopes downwards with rising outdoor temperature, so a very cold
    reading saturates the *upper* supply limit and a mild one the lower limit.
    """
    comp = compensator()
    # -45C extrapolates to 60C before clamping down to supply_max.
    low = comp.evaluate(reading(-45.0), T0)
    assert low.suggested == pytest.approx(CURVE.supply_max)
    assert REASON_RANGE_CLAMP in low.reason_codes

    high = comp.evaluate(reading(40.0), T0)
    assert high.suggested == pytest.approx(CURVE.supply_min)
    assert REASON_RANGE_CLAMP in high.reason_codes


def test_in_range_value_is_not_flagged_as_clamped() -> None:
    comp = compensator()
    result = comp.evaluate(reading(5.0), T0)
    assert REASON_RANGE_CLAMP not in result.reason_codes


def test_night_offset_is_applied() -> None:
    curve = WeatherCurve(night_offset=-2.0)
    comp = WeatherCompensator(curve, mode=WEATHER_MODE_APPLY)
    day = comp.evaluate(reading(7.5), T0, night=False)
    night = comp.evaluate(reading(7.5), T0, night=True)
    assert night.suggested == pytest.approx(day.suggested - 2.0)


# ---------------------------------------------------------------------------
# Safety: stale / unavailable data must never be guessed as 0 C
# ---------------------------------------------------------------------------
def test_stale_value_never_uses_zero_degrees() -> None:
    """A stale reading must not silently become a 0C computation."""
    comp = compensator(stale_after=90.0)
    stale_at = T0 - timedelta(minutes=120)
    result = comp.evaluate(reading(3.0, stale_at), T0)

    assert result.quality == FEEDBACK_STALE
    assert result.outdoor is None
    assert result.should_apply is False
    assert REASON_WEATHER_STALE in result.reason_codes
    # 0C would have produced 45.0 - the engine must not invent that.
    assert result.suggested != pytest.approx(45.0)


def test_stale_data_keeps_last_confirmed_value() -> None:
    """The last confirmed supply target survives a sensor dropout."""
    comp = compensator(stale_after=90.0)
    good = comp.evaluate(reading(10.0), T0)
    assert good.suggested == pytest.approx(41.6667, abs=0.01)

    later = T0 + timedelta(hours=5)
    stale = comp.evaluate(reading(10.0, T0), later)
    assert stale.quality == FEEDBACK_STALE
    assert stale.suggested == pytest.approx(good.suggested)
    assert stale.should_apply is False


def test_missing_timestamp_is_treated_as_stale() -> None:
    """Without a timestamp freshness cannot be proven, so we fail safe."""
    comp = compensator()
    result = comp.evaluate(reading(5.0, None), T0)
    assert result.quality == FEEDBACK_STALE
    assert REASON_WEATHER_STALE in result.reason_codes
    assert result.should_apply is False


@pytest.mark.parametrize(
    "value",
    [None, float("nan"), float("inf"), float("-inf")],
)
def test_unusable_values_are_rejected(value: float | None) -> None:
    comp = compensator()
    result = comp.evaluate(reading(value), T0)
    assert result.should_apply is False
    assert result.quality in (FEEDBACK_STALE, FEEDBACK_UNAVAILABLE)
    assert REASON_WEATHER_STALE in result.reason_codes


def test_unavailable_quality_is_reported_as_unavailable() -> None:
    comp = compensator()
    result = comp.evaluate(reading(None, None, FEEDBACK_UNAVAILABLE), T0)
    assert result.quality == FEEDBACK_UNAVAILABLE
    assert result.suggested is None
    assert result.should_apply is False


def test_first_ever_call_with_stale_data_returns_no_value() -> None:
    """No confirmed value exists yet, so ``suggested`` stays ``None``."""
    comp = compensator()
    result = comp.evaluate(reading(4.0, T0 - timedelta(days=1)), T0)
    assert result.suggested is None
    assert result.outdoor is None
    assert result.quality == FEEDBACK_STALE


def test_age_exactly_at_the_limit_is_still_valid() -> None:
    """The staleness boundary itself is inclusive of valid data."""
    comp = compensator(stale_after=90.0)
    result = comp.evaluate(reading(5.0, T0 - timedelta(minutes=90)), T0)
    assert result.quality == FEEDBACK_VALID
    assert result.outdoor == pytest.approx(5.0)


# ---------------------------------------------------------------------------
# Suggest mode
# ---------------------------------------------------------------------------
def test_suggest_mode_never_applies() -> None:
    """Suggest mode computes a value but must never authorise a write."""
    comp = WeatherCompensator(CURVE, mode=WEATHER_MODE_SUGGEST)
    result = comp.evaluate(reading(0.0), T0)
    assert result.suggested == pytest.approx(45.0)
    assert result.should_apply is False
    assert result.quality == FEEDBACK_VALID


def test_suggest_mode_stays_off_even_with_huge_change() -> None:
    comp = WeatherCompensator(CURVE, mode=WEATHER_MODE_SUGGEST)
    comp.note_applied(45.0, T0)
    result = comp.evaluate(reading(15.0), T0 + timedelta(hours=10))
    assert result.should_apply is False


def test_unknown_mode_defaults_to_not_applying() -> None:
    comp = WeatherCompensator(CURVE, mode="bogus")
    assert comp.evaluate(reading(0.0), T0).should_apply is False


# ---------------------------------------------------------------------------
# Apply mode: hysteresis + min interval
# ---------------------------------------------------------------------------
def test_apply_mode_writes_on_first_evaluation() -> None:
    comp = compensator()
    result = comp.evaluate(reading(0.0), T0)
    assert result.should_apply is True
    assert result.suggested == pytest.approx(45.0)


def test_hysteresis_suppresses_small_changes() -> None:
    """A change smaller than the hysteresis is not worth a boiler write."""
    comp = compensator(hysteresis=1.0, min_interval=0.0)
    comp.note_applied(45.0, T0)

    # 0.2C outdoors -> well under 1.0C of supply movement.
    result = comp.evaluate(reading(0.2), T0 + timedelta(minutes=5))
    assert result.should_apply is False
    assert REASON_TOLERANCE in result.reason_codes


def test_change_at_or_above_hysteresis_applies() -> None:
    comp = compensator(hysteresis=1.0, min_interval=0.0)
    comp.note_applied(45.0, T0)
    # 4C outdoors -> 4/15*5 = 1.333C of supply movement, above hysteresis.
    result = comp.evaluate(reading(4.0), T0 + timedelta(minutes=5))
    assert result.should_apply is True
    assert REASON_TOLERANCE not in result.reason_codes


def test_min_interval_throttles_even_large_changes() -> None:
    comp = compensator(hysteresis=0.0, min_interval=30.0)
    comp.note_applied(45.0, T0)

    result = comp.evaluate(reading(15.0), T0 + timedelta(minutes=29))
    assert result.should_apply is False
    assert REASON_THROTTLED in result.reason_codes

    later = comp.evaluate(reading(15.0), T0 + timedelta(minutes=30))
    assert later.should_apply is True
    assert REASON_THROTTLED not in later.reason_codes


def test_last_applied_is_none_until_noted() -> None:
    comp = compensator()
    assert comp.last_applied is None
    comp.note_applied(44.0, T0)
    assert comp.last_applied == pytest.approx(44.0)


def test_note_applied_coerces_to_float() -> None:
    comp = compensator()
    comp.note_applied(44, T0)  # type: ignore[arg-type]
    assert isinstance(comp.last_applied, float)


def test_tolerance_and_throttle_can_both_be_reported() -> None:
    comp = compensator(hysteresis=5.0, min_interval=30.0)
    comp.note_applied(45.0, T0)
    result = comp.evaluate(reading(0.5), T0 + timedelta(minutes=1))
    assert REASON_TOLERANCE in result.reason_codes
    assert REASON_THROTTLED in result.reason_codes
    assert result.should_apply is False


# ---------------------------------------------------------------------------
# Persistence round-trip
# ---------------------------------------------------------------------------
def test_snapshot_restore_round_trip() -> None:
    comp = compensator()
    comp.evaluate(reading(4.0), T0)
    comp.note_applied(43.0, T0)

    data = comp.snapshot()
    restored = compensator()
    restored.restore(data)

    assert restored.last_applied == pytest.approx(43.0)
    assert restored.snapshot()["last_suggested"] == pytest.approx(comp.snapshot()["last_suggested"])


def test_restore_keeps_stale_fallback_across_restart() -> None:
    """After a restart the last confirmed value still backs a stale reading."""
    comp = compensator(stale_after=90.0)
    good = comp.evaluate(reading(10.0), T0)

    restored = compensator(stale_after=90.0)
    restored.restore(comp.snapshot())

    stale = restored.evaluate(reading(10.0, T0), T0 + timedelta(hours=9))
    assert stale.quality == FEEDBACK_STALE
    assert stale.suggested == pytest.approx(good.suggested)


def test_restore_is_tolerant_of_garbage() -> None:
    comp = compensator()
    comp.restore({})  # empty
    comp.restore({"last_applied": "oops", "last_applied_at": 12345})
    assert comp.last_applied is None
    assert comp.snapshot()["last_applied_at"] is None


def test_restore_rehydrates_the_timestamp_for_throttling() -> None:
    """The throttle clock must survive persistence, not reset to 'never'."""
    comp = compensator(hysteresis=0.0, min_interval=30.0)
    comp.note_applied(45.0, T0)

    restored = compensator(hysteresis=0.0, min_interval=30.0)
    restored.restore(comp.snapshot())

    throttled = restored.evaluate(reading(15.0), T0 + timedelta(minutes=10))
    assert throttled.should_apply is False
    assert REASON_THROTTLED in throttled.reason_codes


def test_result_is_a_frozen_dataclass() -> None:
    result = compensator().evaluate(reading(0.0), T0)
    assert isinstance(result, CompensationResult)
    with pytest.raises((AttributeError, TypeError, dataclasses.FrozenInstanceError)):
        result.suggested = 1.0  # type: ignore[misc]


@pytest.mark.parametrize(("under", "over", "step"), [(1, 0, 1), (0, 2, -1)])
def test_room_feedback_steps_and_cools_down(under, over, step):
    engine = compensator(feedback_enabled=True, feedback_max_trim=1.5)

    def evaluate(minutes, cold=under, hot=over):
        now = T0 + timedelta(minutes=minutes)
        return engine.evaluate(reading(0, now), now, underheating_zones=cold, overheating_zones=hot)

    first = evaluate(0)
    assert first.base_suggested == 45 and first.suggested == 45 + step
    assert wc.REASON_FEEDBACK_TRIM in first.reason_codes
    assert evaluate(59).feedback_trim == step
    conflict = evaluate(60, 1, 1)
    assert conflict.feedback_trim == step
    assert wc.REASON_FEEDBACK_CONFLICT in conflict.reason_codes
    assert evaluate(61, 0, 0).feedback_trim == step
    assert evaluate(62).feedback_trim == step * 1.5
    assert evaluate(122).feedback_trim == step * 1.5


@pytest.mark.parametrize(("temp", "limit"), [(-60, 55), (60, 35)])
def test_trim_before_curve_limits(temp, limit):
    engine = compensator(feedback_enabled=True)
    result = engine.evaluate(
        reading(temp), T0, underheating_zones=int(temp > 0), overheating_zones=int(temp < 0)
    )
    assert result.suggested == limit
    assert REASON_RANGE_CLAMP in result.reason_codes


def test_room_feedback_persistence_resets_and_stale():
    engine = compensator(feedback_enabled=True)
    engine.evaluate(reading(0), T0, overheating_zones=1)
    stale = engine.evaluate(reading(0), T0 + timedelta(hours=2), underheating_zones=1)
    assert stale.feedback_trim == -1 and stale.base_suggested is None
    saved = engine.snapshot()
    restored = compensator(feedback_enabled=True)
    restored.restore(saved)
    assert restored.evaluate(reading(0), T0, underheating_zones=1).feedback_trim == -1
    restored.curve = dataclasses.replace(CURVE, night_offset=-1)
    assert restored.feedback_trim == 0 and restored.snapshot()["last_trim_at"] is None
    restored.restore(saved)
    assert restored.feedback_trim == 0
    disabled = compensator()
    disabled.restore(saved)
    assert disabled.feedback_trim == 0
    restored.restore({"feedback_trim": 12})
    assert restored.feedback_trim == 3


@pytest.mark.parametrize(
    "case", json.loads((Path(__file__).parent / "fixtures/supply_steps.json").read_text())
)
def test_supply_steps_shared_with_panel(case):
    assert (
        wc.snap_supply(
            case["value"], case["low"], case["high"], case["step"], origin=case["origin"]
        )
        == case["expected"]
    )


DEVICE = {"device_min": 40, "device_max": 48, "device_step": 1}


def test_executable_step_drives_hysteresis():
    engine = compensator(min_interval=0)
    engine.note_applied(42, T0)
    result = engine.evaluate(reading(7.5), T0, **DEVICE)
    assert result.raw_suggested == result.suggested == 42.5
    assert result.executable_suggested == 43 and result.should_apply
    assert (result.effective_min, result.effective_max) == (40, 48)
    engine.note_applied(43, T0)
    assert not engine.evaluate(reading(7.5), T0, **DEVICE).should_apply


@pytest.mark.parametrize(
    "device",
    [
        {**DEVICE, "device_min": 56},
        {**DEVICE, "device_max": 34},
        {**DEVICE, "device_step": 0},
        {**DEVICE, "device_step": float("nan")},
        {**DEVICE, "device_min": float("nan")},
        {**DEVICE, "device_max": None},
    ],
)
def test_unusable_supply_range_cannot_write_or_learn(device):
    result = compensator(feedback_enabled=True).evaluate(
        reading(0), T0, underheating_zones=1, **device
    )
    assert result.executable_suggested is None and not result.should_apply
    assert wc.REASON_NO_SUPPLY_SLOT in result.reason_codes
    assert result.feedback_trim == 0


def test_supply_limits_with_no_legal_step():
    engine = compensator(feedback_enabled=True)
    engine.curve = dataclasses.replace(CURVE, supply_min=40.2, supply_max=40.8)
    result = engine.evaluate(reading(13.5), T0, underheating_zones=1, **DEVICE)
    assert not result.should_apply and result.executable_suggested is None
    assert result.feedback_trim == 0


def test_legacy_reverse_slope_does_not_authorise_startup_or_feedback():
    config = {**CURVE.to_dict(), "supply_design": 40, "supply_eco": 45}
    engine = WeatherCompensator(
        WeatherCurve.from_dict(config), mode=WEATHER_MODE_APPLY, feedback_enabled=True
    )
    result = engine.evaluate(reading(3), T0, **DEVICE, underheating_zones=1)
    assert result.outdoor == 3 and result.quality == FEEDBACK_VALID
    assert result.executable_suggested is None and result.suggested is None
    assert result.reason_codes == (wc.REASON_INVALID_CURVE,)
    assert result.feedback_trim == 0 and not result.should_apply


@pytest.mark.parametrize(("outdoor", "under", "over", "limit"), [(14, 0, 1, 40), (-8, 1, 0, 48)])
def test_feedback_saturation_never_accumulates_outward(outdoor, under, over, limit):
    engine = compensator(feedback_enabled=True)
    for hour in range(5):
        now = T0 + timedelta(hours=hour)
        result = engine.evaluate(
            reading(outdoor, now), now, underheating_zones=under, overheating_zones=over, **DEVICE
        )
        assert result.feedback_trim == 0 and result.executable_suggested == limit
        assert result.at_floor == bool(over) and result.at_ceiling == bool(under)
    recovered = engine.evaluate(reading(6, now), now, **DEVICE)
    assert recovered.executable_suggested == 43
    inward = engine.evaluate(
        reading(outdoor, now), now, underheating_zones=over, overheating_zones=under, **DEVICE
    )
    assert inward.feedback_trim == over - under


@pytest.mark.parametrize(("mode", "allowed"), [("apply", False), ("suggest", True)])
def test_disallowed_feedback_is_frozen(mode, allowed):
    engine = compensator(feedback_enabled=True, mode=mode)
    for hour in range(7):
        now = T0 + timedelta(hours=hour)
        result = engine.evaluate(
            reading(6, now), now, overheating_zones=1, feedback_allowed=allowed
        )
        assert result.feedback_trim == 0
    assert engine.snapshot()["last_trim_at"] is None


def test_positive_feedback_decays_once_per_day_and_survives_reload():
    engine = compensator(feedback_enabled=True)
    for hour in (0, 1):
        now = T0 + timedelta(hours=hour)
        engine.evaluate(reading(6, now), now, underheating_zones=1)
    assert engine.feedback_trim == 2
    # A fresh cold sample during cooldown must also postpone decay.
    cold = now + timedelta(minutes=5)
    engine.evaluate(reading(6, cold), cold, underheating_zones=1)
    saved = engine.snapshot()
    assert saved["last_underheat_at"] == cold.isoformat()
    for hours, expected in [(23.99, 2), (24, 1), (25, 1), (47, 1), (48, 0), (72, 0)]:
        engine = compensator(feedback_enabled=True)
        engine.restore(saved)
        at = cold + timedelta(hours=hours)
        assert engine.evaluate(reading(6, at), at).feedback_trim == expected
        saved = engine.snapshot()


def test_legacy_positive_trim_waits_for_an_eligible_cycle_to_decay():
    engine = compensator(feedback_enabled=True)
    engine.restore({"feedback_trim": 2, "last_trim_at": T0.isoformat()})
    now = T0 + timedelta(hours=36)
    before = engine.snapshot()
    engine.evaluate(reading(6, now), now, feedback_allowed=False)
    assert engine.feedback_trim == 2
    assert engine.snapshot()["last_trim_at"] == before["last_trim_at"]
    assert engine.evaluate(reading(6, now), now).feedback_trim == 1


def test_valid_outdoor_never_updates_weather_state():
    engine = compensator(stale_after=90)
    before = engine.snapshot()
    assert engine.valid_outdoor(reading(6), T0 + timedelta(minutes=90)) == 6
    assert engine.valid_outdoor(reading(6), T0 + timedelta(minutes=91)) is None
    assert engine.valid_outdoor(reading(float("nan")), T0) is None
    assert engine.snapshot() == before
