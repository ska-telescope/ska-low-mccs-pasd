# -*- coding: utf-8 -*-
#
# This file is part of the SKA Low MCCS project
#
#
# Distributed under the terms of the BSD 3-clause new license.
# See LICENSE for more info.
"""This module contains the tests for MccsFNDH."""

from __future__ import annotations

import gc
import json
import unittest.mock
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any, ContextManager
from unittest.mock import patch

import numpy as np
import pytest
import tango
from ska_control_model import (
    AdminMode,
    CommunicationStatus,
    HealthState,
    LoggingLevel,
    PowerState,
    ResultCode,
    TaskStatus,
)
from ska_tango_testing.mock.placeholders import Anything
from ska_tango_testing.mock.tango import MockTangoEventCallbackGroup

from ska_low_mccs_pasd import MccsFNDH
from ska_low_mccs_pasd.pasd_data import PasdData
from tests.harness import PasdTangoTestHarness

# TODO: Weird hang-at-garbage-collection bug
gc.disable()


@pytest.fixture(name="change_event_callbacks")
def change_event_callbacks_fixture() -> MockTangoEventCallbackGroup:
    """
    Return a dictionary of change event callbacks with asynchrony support.

    :return: a collections.defaultdict that returns change event
        callbacks by name.
    """
    return MockTangoEventCallbackGroup(
        "adminMode",
        "healthState",
        "state",
        "attribute",
        "numberOfStuckOnSmartboxPorts",
        "numberOfStuckOffSmartboxPorts",
        timeout=2.0,
        assert_no_error=False,
    )


@pytest.fixture(name="mock_component_manager")
def mock_component_manager_fixture() -> unittest.mock.Mock:
    """
    Return a mock to be used as a component manager for the fndh bus device.

    :return: a mock to be used as a component manager for the
        fndh bus device.
    """
    component_manager = unittest.mock.Mock()
    task_executor = unittest.mock.Mock()
    task_executor.max_queued_tasks = 10
    task_executor.max_executing_tasks = 1
    task_executor.submit.return_value = (TaskStatus.QUEUED, "")
    component_manager._task_executor = task_executor
    return component_manager


@pytest.fixture(name="patched_fndh_device_class")
def patched_fndh_device_class_fixture(
    mock_component_manager: unittest.mock.Mock,
) -> type[MccsFNDH]:
    """
    Return a fndh bus device that is patched with a mock component manager.

    :param mock_component_manager: the mock component manager with
        which to patch the device

    :return: a fndh bus device that is patched with a mock component
        manager.
    """

    class PatchedMccsFNDH(MccsFNDH):
        """A fndh bus device patched with a mock component manager."""

        def __init__(self: PatchedMccsFNDH, *args: Any, **kwargs: Any):
            super().__init__(*args, **kwargs)

        def create_component_manager(
            self: PatchedMccsFNDH,
        ) -> unittest.mock.Mock:
            """
            Return a mock component manager instead of the usual one.

            :return: a mock component manager
            """
            mock_component_manager._component_state_changed_callback = (
                self._component_state_changed_callback
            )
            mock_component_manager._communication_state_changed = (
                self._communication_state_changed
            )

            return mock_component_manager

    return PatchedMccsFNDH


@pytest.fixture(name="use_attributes_for_health")
def use_attributes_for_health_fixture() -> bool | None:
    """
    Return the UseAttributesForHealth property value for the device.

    Tests may override this via ``pytest.mark.parametrize``.

    :return: None, to use the device default.
    """
    return None


@pytest.fixture(name="fndh_device")
def fndh_device_fixture(
    patched_fndh_device_class: type[MccsFNDH],
    station_label: str,
    use_attributes_for_health: bool | None,
) -> tango.DeviceProxy:
    """
    Fixture that returns a proxy to the FNDH Tango device under test.

    :param patched_fndh_device_class: a patches class for use in testing
    :param station_label: The label of the station under test.
    :param use_attributes_for_health: UseAttributesForHealth property value.

    :yield: a proxy to the FNDH Tango device under test.
    """
    with patch("ska_low_mccs_pasd.pasd_utils.Database") as db:
        # pylint: disable=too-many-return-statements
        def my_func(device_name: str, property_name: str) -> list:
            match property_name:
                case "inputvoltagethresholds":
                    return [50.0, 49.0, 45.0, 40.0]
                case "powersupplyoutputvoltagethresholds":
                    return [5.0, 4.9, 4.4, 4.0]
                case "powersupplytemperaturethresholds":
                    return [85.0, 70.0, 0.0, -5.0]
                case "pcbtemperaturethresholds":
                    return [85.0, 70.0, 0.0, -5.0]
                case "femambienttemperaturethresholds":
                    return [60.0, 45.0, 0.0, -5.0]
                case "femcasetemperature1thresholds":
                    return [60.0, 45.0, 0.0, -5.0]
                case "femcasetemperature2thresholds":
                    return [60.0, 45.0, 0.0, -5.0]
                case "femheatsinktemperature1thresholds":
                    return [60.0, 45.0, 0.0, -5.0]
                case "femheatsinktemperature2thresholds":
                    return [60.0, 45.0, 0.0, -5.0]
                case "femcurrenttripthresholds":
                    return [496, 496, 496, 496, 496, 496, 496, 496, 496, 496, 496, 496]
            return []

        db.return_value.get_device_attribute_property = my_func
        harness = PasdTangoTestHarness(station_label=station_label)
        harness.set_fndh_device(
            logging_level=int(LoggingLevel.DEBUG),
            device_class=patched_fndh_device_class,
            use_attributes_for_health=use_attributes_for_health,
        )

        with harness as context:
            yield context.get_fndh_device()


HEALTH_MODEL_NOT_IN_USE = "Health model is not in use"

# A complete payload satisfying MccsFndh_UpdateHealthParams.json, which
# requires every field and forbids additional ones.
VALID_FNDH_HEALTH_PARAMS: dict[str, Any] = {
    "failed_percent_uncontrolled_smartbox": 40,
    "degraded_percent_uncontrolled_smartbox": 20,
    "psu48vvoltage1": [60.0, 55.0, 45.0, 40.0],
    "psu48vcurrent": [18.0, 15.0, -1.0, -2.0],
    "psu48vtemperature1": [100.0, 85.0, 0.0, -5.0],
    "psu48vtemperature2": [100.0, 85.0, 0.0, -5.0],
    "fncbtemperature": [100.0, 85.0, 0.0, -5.0],
    "fncbhumidity": [85, 70, 10, 0],
    "commsgatewaytemperature": [100.0, 85.0, 0.0, -5.0],
    "powermoduletemperature": [100.0, 85.0, 0.0, -5.0],
    "outsidetemperature": [100.0, 85.0, 0.0, -5.0],
    "internalambienttemperature": [100.0, 85.0, 0.0, -5.0],
}


@pytest.mark.parametrize("use_attributes_for_health", [True])
@pytest.mark.parametrize(
    ("attribute_name", "write_value"),
    [
        ("healthRuleVersion", "v1"),
        ("healthModelParams", json.dumps(VALID_FNDH_HEALTH_PARAMS)),
    ],
)
def test_health_model_attributes_not_allowed_without_health_model(
    fndh_device: tango.DeviceProxy,
    attribute_name: str,
    write_value: str,
) -> None:
    """
    Test health model attributes are rejected when health uses attributes.

    :param fndh_device: fixture that provides a proxy to the FNDH device.
    :param attribute_name: the health model attribute under test.
    :param write_value: a valid value to write to the attribute.
    """
    with pytest.raises(tango.DevFailed) as read_error:
        fndh_device.read_attribute(attribute_name)
    assert read_error.value.args[0].reason == "AttributeNotAllowed"
    assert HEALTH_MODEL_NOT_IN_USE in read_error.value.args[0].desc

    with pytest.raises(tango.DevFailed) as write_error:
        fndh_device.write_attribute(attribute_name, write_value)
    assert write_error.value.args[0].reason == "AttributeNotAllowed"
    assert HEALTH_MODEL_NOT_IN_USE in write_error.value.args[0].desc


@pytest.mark.parametrize("use_attributes_for_health", [False])
def test_health_model_attributes_allowed_with_health_model(
    fndh_device: tango.DeviceProxy,
) -> None:
    """
    Test health model attributes work when the health model is in use.

    :param fndh_device: fixture that provides a proxy to the FNDH device.
    """
    fndh_device.healthRuleVersion = "v1"
    assert fndh_device.healthRuleVersion == "v1"
    fndh_device.healthRuleVersion = "v0"
    assert fndh_device.healthRuleVersion == "v0"

    # The schema requires every field, but FndhHealthRules silently drops
    # keys it does not support, so only check keys the device reports.
    supported_keys = json.loads(fndh_device.healthModelParams).keys()
    assert "failed_percent_uncontrolled_smartbox" in supported_keys

    fndh_device.healthModelParams = json.dumps(VALID_FNDH_HEALTH_PARAMS)
    params = json.loads(fndh_device.healthModelParams)
    for key, value in VALID_FNDH_HEALTH_PARAMS.items():
        if key in supported_keys:
            assert params[key] == value


@pytest.fixture(name="healthful_fndh_device")
def healthful_fndh_device_fixture(
    mock_pasdbus: unittest.mock.Mock, station_label: str
) -> tango.DeviceProxy:
    """
    Fixture that returns a proxy to the FNDH Tango device under test.

    :param mock_pasdbus: mocked pasdbus to add to the context.
    :param station_label: The label of the station under test.

    :yield: a proxy to the FNDH Tango device under test.
    """

    class PatchedMccsFNDH(MccsFNDH):
        """A fndh bus device patched with a mock component manager."""

        @tango.server.command
        def CallAttributeCallback(self, argin: str) -> None:
            """
            Patched method to call attribute callback directly.

            :param argin: json-ified dict to call attribute callback with.
            """
            self._attribute_changed_callback(
                **json.loads(argin), attr_quality=tango.AttrQuality.ATTR_VALID
            )

    with patch("ska_low_mccs_pasd.pasd_utils.Database") as db:
        # pylint: disable=too-many-return-statements
        def my_func(device_name: str, property_name: str) -> list:
            match property_name:
                case "inputvoltagethresholds":
                    return [50.0, 49.0, 45.0, 40.0]
                case "powersupplyoutputvoltagethresholds":
                    return [5.0, 4.9, 4.4, 4.0]
                case "powersupplytemperaturethresholds":
                    return [85.0, 70.0, 0.0, -5.0]
                case "pcbtemperaturethresholds":
                    return [85.0, 70.0, 0.0, -5.0]
                case "femambienttemperaturethresholds":
                    return [60.0, 45.0, 0.0, -5.0]
                case "femcasetemperature1thresholds":
                    return [60.0, 45.0, 0.0, -5.0]
                case "femcasetemperature2thresholds":
                    return [60.0, 45.0, 0.0, -5.0]
                case "femheatsinktemperature1thresholds":
                    return [60.0, 45.0, 0.0, -5.0]
                case "femheatsinktemperature2thresholds":
                    return [60.0, 45.0, 0.0, -5.0]
                case "femcurrenttripthresholds":
                    return [496, 496, 496, 496, 496, 496, 496, 496, 496, 496, 496, 496]
            return []

        db.return_value.get_device_attribute_property = my_func
        harness = PasdTangoTestHarness(station_label)
        harness.set_fndh_device(
            logging_level=int(LoggingLevel.DEBUG),
            device_class=PatchedMccsFNDH,
        )
        harness.set_mock_pasd_bus_device(mock_pasdbus)

        with harness as context:
            yield context.get_fndh_device()


@pytest.mark.parametrize(
    (
        "device_command",
        "component_manager_method",
        "device_command_argin",
        "component_manager_method_return",
    ),
    [
        (
            "PowerOnPort",
            "power_on_port",
            4,
            [True, True],
        ),
        (
            "PowerOffPort",
            "power_off_port",
            4,
            [True, True],
        ),
        (
            "SetPortPowers",
            "set_port_powers",
            json.dumps(
                {
                    "port_powers": [False for _ in range(24)],
                    "stay_on_when_offline": True,
                }
            ),
            [True, True],
        ),
    ],
)
def test_command(  # pylint: disable=too-many-arguments, too-many-positional-arguments
    fndh_device: tango.DeviceProxy,
    mock_component_manager: unittest.mock.Mock,
    device_command: str,
    component_manager_method: str,
    device_command_argin: Any,
    component_manager_method_return: Any,
) -> None:
    """
    Test tango command with mocked response from component manager.

    :param fndh_device: fixture that provides a
        :py:class:`tango.DeviceProxy` to the device under test, in a
        :py:class:`tango.test_context.DeviceTestContext`.
    :param mock_component_manager: the mock component manager being
        used by the patched fndh bus device.
    :param device_command: name of the device command under test.
    :param component_manager_method: name of the component manager
        method that is expected to be called when the device
        command is called.
    :param device_command_argin: argument to the device command
    :param component_manager_method_return: return value of the
        component manager method
    """
    method_mock = unittest.mock.Mock(return_value=component_manager_method_return)
    setattr(mock_component_manager, component_manager_method, method_mock)

    command = getattr(fndh_device, device_command)
    if device_command_argin is None:
        command_return = command([])
    else:
        command_return = command(device_command_argin)

    assert ResultCode(command_return[0][0]) == ResultCode.QUEUED


def test_is_port_on(
    fndh_device: tango.DeviceProxy,
) -> None:
    """
    Test the PortPowerState command.

    This unit test is kept very light because all it does is
    read a default value from a dictionary.

    :param fndh_device: fixture that provides a
        :py:class:`tango.DeviceProxy` to the device under test, in a
        :py:class:`tango.test_context.DeviceTestContext`.
    """
    assert fndh_device.PortPowerState(1) == PowerState.UNKNOWN


@pytest.mark.parametrize(
    "config_in, expected_config, context",
    [
        pytest.param(
            {
                "overCurrentThreshold": 12.3,
                "overVoltageThreshold": 45.6,
                "humidityThreshold": 78.9,
            },
            {
                "overCurrentThreshold": 12.3,
                "overVoltageThreshold": 45.6,
                "humidityThreshold": 78.9,
            },
            None,
            id="valid config is entered correctly",
        ),
        pytest.param(
            {"overCurrentThreshold": 12.3, "humidityThreshold": 78.9},
            {
                "overCurrentThreshold": 12.3,
                "overVoltageThreshold": 0.0,
                "humidityThreshold": 78.9,
            },
            None,
            id="missing config data is valid",
        ),
        pytest.param(
            {
                "overCurrentThreshold_wrong_name": 12.3,
                "overVoltageThreshold": 45.6,
                "humidityThreshold": 78.9,
            },
            None,
            pytest.raises(
                tango.DevFailed,
                match="TypeError: MccsFNDH.Configure\\(\\) got an unexpected "
                "keyword argument 'overCurrentThreshold_wrong_name",
            ),
            id="invalid named configs raise validation error",
        ),
        pytest.param(
            {
                "overCurrentThreshold_wrong_name": "some string",
                "overVoltageThreshold": True,
                "humidityThreshold": [78.9, 12.3],
            },
            None,
            pytest.raises(
                tango.DevFailed,
                match="ValidateJSONArgsError: True is not of type 'number'",
            ),
            id="invalid types raise validation error",
        ),
        pytest.param(
            {},
            {
                "overCurrentThreshold": 0.0,
                "overVoltageThreshold": 0.0,
                "humidityThreshold": 0.0,
            },
            None,
            id="empty dict is no op",
        ),
    ],
)
def test_configure(
    fndh_device: tango.DeviceProxy,
    change_event_callbacks: MockTangoEventCallbackGroup,
    config_in: dict,
    expected_config: dict | None,
    context: ContextManager | None,
) -> None:
    """
    Test for Configure.

    :param fndh_device: fixture that provides a
        :py:class:`tango.DeviceProxy` to the device under test, in a
        :py:class:`tango.test_context.DeviceTestContext`.
    :param change_event_callbacks: a callback that
        we can use to change events on device.
    :param config_in: configuration of the device
    :param expected_config: the expected output configuration
    :param context: context in which to invoke the Configure command.
        Useful for asserting whether the command will raise an error or
        not.
    """
    fndh_device.subscribe_event(
        "adminMode",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["adminMode"],
    )
    change_event_callbacks.assert_change_event("adminMode", AdminMode.OFFLINE)
    assert fndh_device.adminMode == AdminMode.OFFLINE

    fndh_device.adminMode = AdminMode.ONLINE
    change_event_callbacks.assert_change_event("adminMode", AdminMode.ONLINE)
    assert fndh_device.adminMode == AdminMode.ONLINE

    with context or nullcontext():
        fndh_device.Configure(json.dumps(config_in))

    if expected_config is not None:
        assert (
            fndh_device.overCurrentThreshold == expected_config["overCurrentThreshold"]
        )
        assert (
            fndh_device.overVoltageThreshold == expected_config["overVoltageThreshold"]
        )
        assert fndh_device.humidityThreshold == expected_config["humidityThreshold"]


def test_threshold_attributes(
    fndh_device: tango.DeviceProxy,
) -> None:
    """
    Test for Configure.

    :param fndh_device: fixture that provides a
        :py:class:`tango.DeviceProxy` to the device under test, in a
        :py:class:`tango.test_context.DeviceTestContext`.
    """
    fndh_device.overCurrentThreshold = 22.0
    assert fndh_device.overCurrentThreshold == 22.0
    fndh_device.overVoltageThreshold = 6.0
    assert fndh_device.overVoltageThreshold == 6.0
    fndh_device.humidityThreshold = 60.0
    assert fndh_device.humidityThreshold == 60.0


def test_ports_with_smartbox(
    fndh_device: tango.DeviceProxy,
) -> None:
    """
    Test that we can update the port configuration.

    :param fndh_device: fixture that provides a
        :py:class:`tango.DeviceProxy` to the device under test, in a
        :py:class:`tango.test_context.DeviceTestContext`.
    """
    assert fndh_device.portsWithSmartbox.tolist() == [1, 2, 3]
    mocked_ports_bad = [i + 1 for i in range(25)]
    with pytest.raises(tango.DevFailed):
        fndh_device.portsWithSmartbox = mocked_ports_bad
    mocked_ports = [i + 1 for i in range(24)]
    fndh_device.portsWithSmartbox = np.array(mocked_ports)
    assert fndh_device.portsWithSmartbox.tolist() == mocked_ports
    # check less than a full station.
    mocked_ports = [i + 1 for i in range(4)]
    fndh_device.portsWithSmartbox = np.array(mocked_ports)
    assert fndh_device.portsWithSmartbox.tolist() == mocked_ports


@pytest.mark.parametrize(
    ("attribute", "max_alarm", "max_warning", "min_warning", "min_alarm"),
    [
        ("Psu48vVoltage1", 51, 49, 46, 41),
        ("Psu48vVoltage2", 51, 49, 46, 41),
        ("Psu48vCurrent", 17, 15, 0, -4),
        ("Psu48vTemperature1", 95, 80, 5, -2),
        ("Psu48vTemperature2", 95, 80, 5, -2),
        ("PanelTemperature", 80, 65, 5, -2),
        ("FncbTemperature", 80, 65, 5, -2),
        ("FncbHumidity", 80, 65, 15, 5),
        ("CommsGatewayTemperature", 80, 65, 5, -2),
        ("PowerModuleTemperature", 80, 65, 5, -2),
        ("OutsideTemperature", 80, 65, 5, -2),
        ("InternalAmbientTemperature", 80, 65, 5, -2),
    ],
)
# pylint: disable=too-many-arguments, too-many-positional-arguments
def test_health(
    healthful_fndh_device: tango.DeviceProxy,
    change_event_callbacks: MockTangoEventCallbackGroup,
    attribute: str,
    max_alarm: float,
    max_warning: float,
    min_warning: float,
    min_alarm: float,
) -> None:
    """
    Test the FNDH health model.

    :param healthful_fndh_device: the  device under test
    :param change_event_callbacks: a collection of change event callbacks.
    :param attribute: the attribute to test health for.
    :param max_alarm: maximum alarm threshold for the attribute.
    :param max_warning: maximum warning threshold for the attribute.
    :param min_warning: minimum warning threshold for the attribute.
    :param min_alarm: minimum alarm threshold for the attribute.
    """
    healthful_fndh_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)

    healthful_fndh_device.subscribe_event(
        "healthState",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["healthState"],
    )
    change_event_callbacks["healthState"].assert_change_event(HealthState.FAILED)

    healthful_fndh_device.subscribe_event(
        "internalAmbientTemperature",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["attribute"],
    )
    change_event_callbacks.assert_change_event("attribute", Anything)

    healthful_fndh_device.adminMode = AdminMode.ONLINE
    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)
    change_event_callbacks["healthState"].assert_change_event(
        HealthState.OK, lookahead=2, consume_nonmatches=True
    )

    # This is a bit reliant on implementation details. This is the last attribute we
    # poll for health, so we wait on a change event for this attribute as a proxy for
    # a full poll cycle completing.
    change_event_callbacks.assert_change_event("attribute", Anything)

    try:
        attribute_config = healthful_fndh_device.get_attribute_config(attribute.lower())
        alarm_config = attribute_config.alarms
        alarm_config.max_warning = str(max_warning)
        alarm_config.max_alarm = str(max_alarm)
        alarm_config.min_warning = str(min_warning)
        alarm_config.min_alarm = str(min_alarm)
        attribute_config.alarms = alarm_config
        healthful_fndh_device.set_attribute_config(attribute_config)
    except tango.DevFailed:
        pytest.xfail("Ran into PyTango monitor lock issue, to be fixed in 10.1.0")
    converter = float if attribute.lower() != "fncbhumidity" else int
    healthful_fndh_device.CallAttributeCallback(
        json.dumps(
            {
                "attr_name": attribute.lower(),
                "attr_value": converter(max_alarm * 1.5),
                "timestamp": datetime.now(timezone.utc).timestamp(),
            }
        )
    )
    change_event_callbacks["healthState"].assert_change_event(HealthState.FAILED)
    assert healthful_fndh_device.state() == tango.DevState.ALARM

    healthful_fndh_device.CallAttributeCallback(
        json.dumps(
            {
                "attr_name": attribute.lower(),
                "attr_value": converter((max_warning + min_warning) / 2),
                "timestamp": datetime.now(timezone.utc).timestamp(),
            }
        )
    )
    change_event_callbacks["healthState"].assert_change_event(HealthState.OK)
    assert healthful_fndh_device.state() == tango.DevState.ON


@pytest.mark.parametrize(
    (
        "pasd_status",
        "health_state",
        "dev_state",
    ),
    [
        ("UNINITIALISED", HealthState.OK, tango.DevState.ON),
        ("OK", HealthState.OK, tango.DevState.ON),
        ("WARNING", HealthState.DEGRADED, tango.DevState.ALARM),
        ("ALARM", HealthState.FAILED, tango.DevState.ALARM),
        ("RECOVERY", HealthState.FAILED, tango.DevState.ALARM),
        ("POWERUP", HealthState.UNKNOWN, tango.DevState.ON),
        ("FAKE_STATUS", HealthState.UNKNOWN, tango.DevState.ON),
    ],
)
def test_pasd_status_health(
    healthful_fndh_device: tango.DeviceProxy,
    change_event_callbacks: MockTangoEventCallbackGroup,
    pasd_status: str,
    health_state: HealthState,
    dev_state: tango.DevState,
) -> None:
    """
    Test pasdstatus converted to correct health state.

    :param healthful_fndh_device: fixture that provides a
        :py:class:`tango.DeviceProxy` to the device under test, in a
        :py:class:`tango.test_context.DeviceTestContext`.
    :param healthful_fndh_device: the smartbox device under test
    :param change_event_callbacks: a collection of change event callbacks.
    :param pasd_status: the PaSD status to simulate.
    :param health_state: the expected health state.
    :param dev_state: the expected device state.
    """
    healthful_fndh_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)

    healthful_fndh_device.subscribe_event(
        "healthState",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["healthState"],
    )
    change_event_callbacks["healthState"].assert_change_event(HealthState.FAILED)

    healthful_fndh_device.subscribe_event(
        "internalAmbientTemperature",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["attribute"],
    )
    change_event_callbacks.assert_change_event("attribute", Anything)

    healthful_fndh_device.adminMode = AdminMode.ONLINE
    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)
    change_event_callbacks["healthState"].assert_change_event(
        HealthState.OK, lookahead=2, consume_nonmatches=True
    )

    # This is a bit reliant on implementation details. This is the last attribute we
    # poll for health, so we wait on a change event for this attribute as a proxy for
    # a full poll cycle completing.
    change_event_callbacks.assert_change_event("attribute", Anything)

    healthful_fndh_device.CallAttributeCallback(
        json.dumps(
            {
                "attr_name": "pasdstatus",
                "attr_value": pasd_status,
                "timestamp": datetime.now(timezone.utc).timestamp(),
            }
        )
    )
    # Device starts in OK, we'll only get an event if its changing.
    if health_state != HealthState.OK:
        change_event_callbacks["healthState"].assert_change_event(health_state)
    else:
        change_event_callbacks["healthState"].assert_not_called()
    assert healthful_fndh_device.healthstate == health_state
    assert healthful_fndh_device.state() == dev_state


def test_stuck_smartbox_ports_follow_ports_stuck_state(
    healthful_fndh_device: tango.DeviceProxy,
    mock_pasdbus: unittest.mock.Mock,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test the stuck port counts follow the PaSD bus's stuck port state.

    The PaSD bus works out which ports are stuck from one poll, and the
    FNDH only has to count the ones that have a smartbox. Ports without
    a smartbox are not counted. The stuck state is delivered to the FNDH
    as a Tango change event from the PaSD bus.

    :param healthful_fndh_device: the device under test.
    :param mock_pasdbus: the mock PaSD bus that the device subscribes to.
    :param change_event_callbacks: a collection of change event callbacks.
    """
    assert list(healthful_fndh_device.portsWithSmartbox) == [1, 2, 3]
    healthful_fndh_device.subscribe_event(
        "numberOfStuckOnSmartboxPorts",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["numberOfStuckOnSmartboxPorts"],
    )
    healthful_fndh_device.subscribe_event(
        "numberOfStuckOffSmartboxPorts",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["numberOfStuckOffSmartboxPorts"],
    )
    change_event_callbacks["numberOfStuckOnSmartboxPorts"].assert_change_event(None)
    change_event_callbacks["numberOfStuckOffSmartboxPorts"].assert_change_event(None)

    healthful_fndh_device.adminMode = AdminMode.ONLINE

    # The device pushes the current value of these attributes again whenever
    # their alarm configuration changes, so allow for a repeat of the
    # previous value ahead of the one we are waiting for.

    # Nothing is stuck.
    all_ok = ["OK"] * PasdData.NUMBER_OF_FNDH_PORTS
    mock_pasdbus.push_change_event("fndhPortsStuckState", all_ok)
    change_event_callbacks["numberOfStuckOnSmartboxPorts"].assert_change_event(
        0, lookahead=3, consume_nonmatches=True
    )
    change_event_callbacks["numberOfStuckOffSmartboxPorts"].assert_change_event(
        0, lookahead=3, consume_nonmatches=True
    )

    # Ports 1 and 2 have a smartbox, and are stuck ON and stuck OFF.
    # Ports 4 and 5 do not have a smartbox, so they are not counted.
    stuck_state = list(all_ok)
    stuck_state[0] = "STUCK_ON"
    stuck_state[1] = "STUCK_OFF"
    stuck_state[3] = "STUCK_ON"
    stuck_state[4] = "STUCK_OFF"
    mock_pasdbus.push_change_event("fndhPortsStuckState", stuck_state)
    change_event_callbacks["numberOfStuckOnSmartboxPorts"].assert_change_event(
        1, lookahead=3, consume_nonmatches=True
    )
    change_event_callbacks["numberOfStuckOffSmartboxPorts"].assert_change_event(
        1, lookahead=3, consume_nonmatches=True
    )

    # The faults clear.
    mock_pasdbus.push_change_event("fndhPortsStuckState", all_ok)
    change_event_callbacks["numberOfStuckOnSmartboxPorts"].assert_change_event(
        0, lookahead=3, consume_nonmatches=True
    )
    change_event_callbacks["numberOfStuckOffSmartboxPorts"].assert_change_event(
        0, lookahead=3, consume_nonmatches=True
    )


def test_cached_power_state_applied_when_communication_established(
    fndh_device: tango.DeviceProxy,
    mock_component_manager: unittest.mock.Mock,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test that the power state held while not communicating is applied later.

    The component manager keeps the power state derived from port
    events while communication is not established, without pushing it
    to the device. The device must apply it when communication becomes
    established.

    :param fndh_device: the device under test.
    :param mock_component_manager: the mock component manager of the device.
    :param change_event_callbacks: a collection of change event callbacks.
    """
    fndh_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)
    fndh_device.adminMode = AdminMode.ONLINE

    mock_component_manager._power_state = PowerState.STANDBY
    mock_component_manager._communication_state_changed(CommunicationStatus.ESTABLISHED)

    change_event_callbacks["state"].assert_change_event(tango.DevState.STANDBY)
    assert fndh_device.state() == tango.DevState.STANDBY


def test_health_after_init(
    healthful_fndh_device: tango.DeviceProxy,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test that the FNDH still pushes health events after the Init command.

    The Init command calls delete_device and then init_device. The device
    must push health events again after init_device.

    :param healthful_fndh_device: the device under test
    :param change_event_callbacks: a collection of change event callbacks.
    """
    healthful_fndh_device.subscribe_event(
        "healthState",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["healthState"],
    )
    change_event_callbacks["healthState"].assert_change_event(HealthState.FAILED)

    healthful_fndh_device.adminMode = AdminMode.ONLINE
    change_event_callbacks["healthState"].assert_change_event(
        HealthState.OK, lookahead=2, consume_nonmatches=True
    )

    healthful_fndh_device.Init()
    change_event_callbacks["healthState"].assert_change_event(HealthState.FAILED)
    change_event_callbacks["healthState"].assert_change_event(
        HealthState.OK, lookahead=2, consume_nonmatches=True
    )
    assert healthful_fndh_device.healthState == HealthState.OK
