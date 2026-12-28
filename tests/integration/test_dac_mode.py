"""Leave DAC mode, and lose the connection before, during or after it.

Recorded over both connections: DAC mode has the fixed volume 0, and leaving it recalls a
level that is not the one of before. Recorded over Bluetooth: the next input or output has
another level that the device does not report.
"""

from collections.abc import Callable, Mapping
from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from custom_components.topping_control import coordinator
from custom_components.topping_control.protocol import (
    CMD_INPUT,
    CMD_LINE_OUT,
    CMD_MUTE,
    CMD_OUTPUT,
    CMD_VOLUME,
)
from custom_components.topping_control.transport import USB

from .conftest import wait_until
from .test_failover import KINDS, OTHER, Dac, add_entry, failed, taken_over
from .test_failover import dac as dac

# The next input or output recalls -10 dB, but only -20 dB is allowed.
LEVEL, LOUD = 120, 20
MUTED, PREAMP, UNMUTED = (CMD_MUTE, 1), (CMD_LINE_OUT, 0), (CMD_MUTE, 0)
OUTPUTS = ("lo_se", "lo_bal", "hpa_se", "hpa_bal")
ROUTES = pytest.mark.parametrize(
    ("route", "value"), [(CMD_OUTPUT, 4), (CMD_INPUT, 1)], ids=["output", "input"]
)


@pytest.fixture(autouse=True)
def levels(dac: Dac, monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the simulated device keep one level for before and one for after."""
    dac.raw |= {"output_type": 6, "mode": 1, "volume": 0, "is_mute": 0}
    plain = dac.apply
    left = False

    def apply(command: int, data: Mapping[str, object]) -> None:
        nonlocal left
        old = dict(dac.raw)
        plain(command, data)
        if command == CMD_LINE_OUT and old["mode"] != dac.raw["mode"]:
            left = dac.raw["mode"] == 0
            dac.raw["volume"] = LEVEL if left else 0
        elif command in (CMD_INPUT, CMD_OUTPUT) and left:
            left = False
            dac.raw["volume"] = LOUD

    monkeypatch.setattr(dac, "apply", apply)


async def begin(
    hass: HomeAssistant, dac: Dac, kind: str, limit: int = 40, loud: str = "limits"
) -> ConfigEntry:
    dac.plugged = kind == USB
    limits: dict[str, Any] = {f"max_volume_{output}": limit for output in OUTPUTS}
    entry = add_entry(hass, **(limits | {"loud_changes": loud}))
    assert await hass.config_entries.async_setup(entry.entry_id)
    dac.plugged = True
    assert dac.session.kind == kind
    return entry


async def switch(entry: ConfigEntry, dac: Dac) -> None:
    """Lose the connection, and wait for the other one."""
    kind: str = dac.session.kind
    dac.refused.clear()
    dac.plugged = True
    dac.lose(kind)
    await taken_over(entry, dac, OTHER[kind])


def sent(dac: Dac) -> list[tuple[int, object]]:
    return [(command, next(iter(data.values()))) for _, command, data in dac.changes]


async def set_mode(runtime: Any, value: int) -> None:
    await runtime.async_set_setting(CMD_LINE_OUT, value)


@KINDS
@ROUTES
@pytest.mark.parametrize("loud", ["limits", "muted"])
@pytest.mark.parametrize("when", ["before", "after", "both", "never"])
async def test_the_next_route_is_protected_on_the_other_connection(
    hass: HomeAssistant,
    dac: Dac,
    kind: str,
    route: int,
    value: int,
    loud: str,
    when: str,
) -> None:
    """The connection changes before or after the device leaves DAC mode."""
    dac.raw["is_mute"] = 1
    entry = await begin(hass, dac, kind, loud=loud)
    runtime = entry.runtime_data
    if when in ("before", "both"):
        await switch(entry, dac)
    await set_mode(runtime, 0)
    assert runtime.data.raw["volume"] == LEVEL
    await runtime.async_set_mute(0)
    if when in ("after", "both"):
        await switch(entry, dac)
    # A volume change does not end it, as recorded.
    await runtime.async_set_volume(-61)
    assert sent(dac) == [PREAMP, UNMUTED, (CMD_VOLUME, 122)]
    dac.log.clear()
    message = await failed(runtime.async_set_route(route, value))
    if loud == "limits":
        assert "stays muted" in message
        assert sent(dac) == [MUTED, (route, value)]
        assert dac.raw["volume"] == runtime.data.raw["volume"] == LOUD
    else:
        assert "mute the device first" in message
        assert sent(dac) == []
    assert {item[0] for item in dac.changes} <= {dac.session.kind}


@KINDS
async def test_dac_mode_left_at_the_device_without_a_connection(
    hass: HomeAssistant, dac: Dac, kind: str
) -> None:
    entry = await begin(hass, dac, kind, loud="muted")
    dac.refused[OTHER[kind]] = "no_connectable_device"
    dac.lose(kind)
    dac.apply(CMD_LINE_OUT, {"mode": 0})
    del dac.refused[OTHER[kind]]
    entry.runtime_data.reconnect()
    await taken_over(entry, dac, OTHER[kind])
    message = await failed(entry.runtime_data.async_set_route(CMD_OUTPUT, 4))
    assert "mute the device first" in message
    assert dac.changes == []


@KINDS
@pytest.mark.parametrize("value", [0, 1])
@pytest.mark.parametrize("fault", ["unsent", "dropped", "lost"])
@pytest.mark.parametrize("step", ["mute", "mode", "unmute"])
async def test_a_mode_change_that_is_lost(
    hass: HomeAssistant, dac: Dac, kind: str, value: int, fault: str, step: str
) -> None:
    """Whatever is lost, nothing is sent again, and nothing unmutes by itself."""
    if value:
        dac.raw |= {"mode": 0, "volume": LEVEL}
    # 0 dB is allowed, as DAC mode requires.
    entry = await begin(hass, dac, kind, limit=0)
    runtime = entry.runtime_data
    steps = [MUTED, (CMD_LINE_OUT, value), UNMUTED]
    place = ["mute", "mode", "unmute"].index(step)
    if step == "unmute":
        # The fault belongs to the second command with this number.
        plain = dac.apply

        def apply(command: int, data: Mapping[str, object]) -> None:
            plain(command, data)
            if command == CMD_LINE_OUT:
                dac.faults[CMD_MUTE] = fault

        dac.apply = apply  # type: ignore[method-assign]
    else:
        dac.faults[steps[place][0]] = fault
    await failed(set_mode(runtime, value))
    await taken_over(entry, dac, OTHER[kind])
    expected = steps[: place + (fault != "unsent")]
    assert sent(dac) == expected
    assert {item[0] for item in dac.changes} <= {kind}
    done = steps[: place + (fault == "lost")]
    assert dac.raw["is_mute"] == int(MUTED in done and UNMUTED not in done)
    changed = steps[1] in done
    assert dac.raw["mode"] == (value if changed else 1 - value)
    for field in ("mode", "volume", "is_mute"):
        assert runtime.data.raw[field] == dac.raw[field]
    assert not hass.data.get(coordinator._PENDING)
    assert runtime.control_available
    if dac.raw["mode"] == 0 and not value:
        # DAC mode was left, so the next output counts as one with an unknown level.
        assert runtime.recalls(runtime.data, CMD_OUTPUT, 4)


@KINDS
@ROUTES
@pytest.mark.parametrize("fault", ["dropped", "lost"])
async def test_the_next_route_itself_is_lost(
    hass: HomeAssistant, dac: Dac, kind: str, route: int, value: int, fault: str
) -> None:
    dac.raw["is_mute"] = 1
    entry = await begin(hass, dac, kind, loud="muted")
    runtime = entry.runtime_data
    await set_mode(runtime, 0)
    dac.faults[route] = fault
    await failed(runtime.async_set_route(route, value))
    await taken_over(entry, dac, OTHER[kind])
    await wait_until(lambda: runtime.control_available)
    assert sent(dac) == [PREAMP, (route, value)]
    # Protected until the device has really changed it, and its level was read.
    back = {CMD_OUTPUT: 6, CMD_INPUT: 0}[route]
    protected = runtime.recalls(
        runtime.data, route, value if fault == "dropped" else back
    )
    assert protected == (fault == "dropped")
    assert runtime.data.raw["volume"] == (LEVEL if fault == "dropped" else LOUD)
    assert dac.raw["is_mute"] == 1


@KINDS
@pytest.mark.parametrize(
    "forbidden",
    [
        lambda runtime: runtime.async_set_volume(-60),
        lambda runtime: runtime.async_set_route(CMD_OUTPUT, 4),
        lambda runtime: runtime.async_set_route(CMD_INPUT, 2),
    ],
    ids=["volume", "output", "input"],
)
async def test_what_dac_mode_does_not_allow_on_the_other_connection(
    hass: HomeAssistant, dac: Dac, kind: str, forbidden: Callable[[Any], Any]
) -> None:
    entry = await begin(hass, dac, kind, limit=0)
    await switch(entry, dac)
    await failed(forbidden(entry.runtime_data))
    assert dac.changes == []


@KINDS
async def test_dac_mode_needs_the_limit_of_0_db(
    hass: HomeAssistant, dac: Dac, kind: str
) -> None:
    dac.raw |= {"mode": 0, "volume": LEVEL}
    entry = await begin(hass, dac, kind)
    assert "0 dB limit" in await failed(set_mode(entry.runtime_data, 1))
    assert dac.changes == []
