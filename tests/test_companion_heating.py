"""Local clock and thermostat replays for companion heating."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from custom_components.climatepilot.companion_heating import CompanionHeating

NOW = datetime(2026, 12, 18, 14, 5, 55, tzinfo=UTC)
CONFIG = {
    "mode": "sync",
    "zone_id": "living",
    "trigger_ids": ["guest", "master"],
    "cap": 22,
    "max_minutes": 60,
    "cooldown_minutes": 30,
}


def at(seconds):
    return NOW + timedelta(seconds=seconds)


def decide(engine, seconds=0, **changes):
    data = {
        "zone_id": "living",
        "entity_id": "climate.living",
        "trigger_id": "guest",
        "normal": 19,
        "actual": 19,
        "current": 19,
        "step": 0.5,
        "cap": 26,
        "request": False,
    }
    return engine.evaluate(at(seconds), **{**data, **changes})


def sent(**overrides):
    engine = CompanionHeating({**CONFIG, **overrides})
    assert decide(engine).target == 19.5
    engine.issued(NOW, "first", at(90))
    return engine


def confirmed(engine, seconds=1, **changes):
    return decide(engine, seconds, **{"actual": 19.5, "confirmed_id": "first", **changes})


def test_smart_consumes_once_and_only_counts_real_writes():
    engine = CompanionHeating({**CONFIG, "mode": "smart"})
    assert decide(engine).target is None
    trial = decide(engine, low_load=True)
    assert trial.phase == "trial" and trial.consumed and trial.target == 19.5
    assert engine.has_session and not engine.dump().get("session")
    recheck = decide(engine, 1)
    assert recheck.phase == "trial" and not recheck.consumed
    assert not decide(engine, 2, trigger_id=None).target
    assert not engine.has_session and not engine.cooldown_until
    assert not decide(engine, 3).target


@pytest.mark.parametrize(
    "changes",
    [
        {"zone_id": "master"},
        {"trigger_id": None},
        {"trigger_id": "living"},
        {"trigger_id": "other"},
        {"current": 22},
        {"current": 20},
        {"normal": 22, "actual": 22},
        {"cap": 19.4},
        {"step": 0},
        {"step": 2},
        {"step": 0.1},
        {"normal": 19.2, "actual": 19.2},
        {"actual": None},
        {"normal": None},
        {"current": float("nan")},
        {"request": None},
        {"request": True},
        {"manual": True},
        {"block": "持续强光且正在升温"},
        {"block": "照度读数过期"},
        {"pending": True},
        {"can_restore": False},
    ],
)
def test_entry_requires_a_single_trigger_and_safe_room(changes):
    engine = CompanionHeating(CONFIG)
    result = decide(engine, **changes)
    assert result.target is None and result.reason and not engine.has_session


def test_off_does_not_block_normal_schedule():
    result = decide(CompanionHeating({}), low_load=True)
    assert result.phase == "off" and result.target is None and not result.hold


def test_setpoint_and_actual_call_are_independent_from_service_success():
    engine = sent()
    for kwargs in ({"pending": True}, {"request": True}, {"actual": 19.5, "confirmed_id": "older"}):
        waiting = decide(engine, 1, **kwargs)
        assert waiting.phase == "confirming" and waiting.hold
        assert waiting.wake_at == at(90)
    first = confirmed(engine, 3)
    assert first.phase == "waiting" and first.target == 19.5
    assert first.wake_at == at(183) and first.hold
    assert confirmed(engine, 182).phase == "waiting"
    second = confirmed(engine, 183)
    assert second.phase == "trial" and not second.hold and second.target == 20
    assert confirmed(engine, 184).target == 20
    engine.issued(at(184), "second", at(274))
    assert confirmed(engine, 185, pending=True).phase == "confirming"
    assert decide(engine, 186, actual=20, confirmed_id="second").phase == "waiting"
    stop = decide(engine, 366, actual=20, confirmed_id="second")
    assert stop.phase == "restoring" and not stop.hold and stop.target is None
    assert "未发出" in stop.reason
    assert engine.cooldown_until == at(366 + 1800)
    assert decide(engine, 368).phase == "restored"
    assert not engine.has_session
    assert decide(engine, 2165).phase == "cooldown"
    assert decide(engine, 2166).phase == "trial"


def test_confirmation_timeout_never_advances_to_second_trial():
    engine = sent()
    decision = decide(engine, 91)
    assert decision.target is None and "超时" in decision.reason
    assert engine.has_session
    assert confirmed(engine, 94, request=True).phase == "restoring"
    assert decide(engine, 96).phase == "restored"


def test_confirmation_and_request_deadlines_use_the_matching_echo_time():
    engine = sent()
    assert confirmed(engine, 91, confirmed_at=at(89)).wake_at == at(269)
    assert confirmed(engine, 269).target == 20
    engine = sent()
    assert confirmed(engine, 92, confirmed_at=at(90), request=True).phase == "active"
    engine = sent()
    late = confirmed(engine, 92, confirmed_at=at(91), request=True)
    assert late.phase == "restoring" and late.target is None
    assert confirmed(engine, 280).phase == "restoring"


def test_first_step_gains_demand_during_write_throttle():
    engine = sent()
    confirmed(engine)
    assert confirmed(engine, 181).phase == "trial"
    ready = confirmed(engine, 182, request=True)
    assert ready.phase == "active" and ready.target == 19.5


def test_recheck_temperature_before_second_step_and_keep_dispatch_ownership():
    engine = sent()
    confirmed(engine)
    assert confirmed(engine, 181, current=20).phase == "restoring"
    engine = sent()
    confirmed(engine)
    assert confirmed(engine, 181).phase == "trial"
    engine.issued(at(181), "second", at(271))
    engine.failed(at(182), "状态保存失败", sent=False)
    assert engine.request_id == "first"
    assert confirmed(engine, 183).phase == "restoring"
    assert decide(engine, 245).phase == "restored"


@pytest.mark.parametrize(
    ("step", "cap", "target"), [(1, 26, 20), (0.5, 19.8, 19.5), (0.5, 19.5, 19.5)]
)
def test_limited_to_room_cap_and_one_degree_above_normal(step, cap, target):
    engine = CompanionHeating(CONFIG)
    assert decide(engine, step=step, cap=cap).target == target
    engine.issued(NOW, "first", at(90))
    assert confirmed(engine, step=step, cap=cap, actual=target).phase == "waiting"
    assert confirmed(engine, 181, step=step, cap=cap, actual=target).phase == "restoring"


@pytest.mark.parametrize(
    "changes",
    [
        {"request": False},
        {"trigger_id": None},
        {"trigger_id": "master"},
        {"block": "强光升温保护"},
        {"current": 22},
        {"normal": 21},
        {"slot": "new"},
        {"cap": 19},
        {"step": 1},
    ],
)
def test_active_requires_original_bedroom_and_unchanged_conditions(changes):
    engine = sent()
    active = confirmed(engine, request=True)
    assert active.phase == "active" and active.target == 19.5 and active.hold
    assert active.wake_at == at(3600)
    stop = confirmed(engine, 30, **{"request": True, **changes})
    assert stop.phase == "restoring" and stop.target is None and not stop.hold


def test_time_limit_starts_on_first_dispatch_without_extension():
    engine = CompanionHeating({**CONFIG, "max_minutes": 5})
    assert decide(engine).phase == "trial"
    engine.issued(at(60), "first", at(150))
    confirmed(engine, 61)
    assert confirmed(engine, 241).target == 20
    engine.issued(at(242), "second", at(332))
    response = {"actual": 20, "confirmed_id": "second", "request": True}
    assert decide(engine, 243, **response).wake_at == at(360)
    assert decide(engine, 360, **response).phase == "restoring"


def test_restart_restores_only_normal_target_and_keeps_cooldown():
    engine = sent()
    confirmed(engine, request=True)
    data = json.loads(json.dumps(engine.dump()))
    reboot = CompanionHeating({**CONFIG, "mode": "off"})
    reboot.restore(data, at(7))
    assert reboot.zone_id == "living" and reboot.entity_id == "climate.living"
    assert reboot.request_id == "first"
    blocked = confirmed(reboot, 10, can_restore=False)
    assert blocked.phase == "restore_blocked" and blocked.hold
    restored = confirmed(reboot, 11, normal=22, request=True)
    assert restored.phase == "restoring" and not restored.hold and restored.target is None
    assert decide(reboot, 72, actual=22, normal=22).phase == "restored"
    later = CompanionHeating(CONFIG)
    later.restore(reboot.dump(), at(90))
    assert not later.has_session and decide(later, 90).phase == "cooldown"


def test_reboot_between_sent_command_and_late_readback():
    engine = sent()
    reboot = CompanionHeating(CONFIG)
    reboot.restore(engine.dump(), at(2))
    assert decide(reboot, 4).target is None and reboot.has_session
    result = decide(reboot, 10, actual=19.5)
    assert result.phase == "restoring" and not result.hold
    assert decide(reboot, 71).phase == "restored"


def test_user_intervention_and_rebinding_do_not_replay_old_setpoint():
    engine = sent()
    result = decide(engine, 2, actual=21, manual=True)
    assert result.phase == "manual" and result.target is None and not engine.has_session
    engine = sent()
    result = confirmed(engine, 3, entity_id="climate.replacement")
    assert result.hold and result.target is None and not engine.has_session


def test_unexpected_readback_pauses_recovery_without_overwriting_it():
    engine = sent()
    confirmed(engine, request=True)
    decision = decide(engine, 3, actual=21)
    assert decision.hold and decision.phase == "restore_blocked"
    assert decide(engine, 4, actual=21, manual=True).phase == "manual"


def test_write_failure_preserves_late_echo_but_not_unsent_trial():
    engine = sent()
    engine.failed(at(1), "写入失败")
    assert decide(engine, 2).target is None and engine.has_session
    assert confirmed(engine, 120).phase == "restoring"
    assert decide(engine, 185).phase == "restored"
    engine = sent()
    engine.failed(at(1), "保存失败", sent=False)
    assert not engine.has_session and not engine.cooldown_until
