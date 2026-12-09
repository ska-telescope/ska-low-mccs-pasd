# -*- coding: utf-8 -*-
#
# This file is part of the SKA Low MCCS project
#
#
# Distributed under the terms of the BSD 3-clause new license.
# See LICENSE for more info.
"""This module contains the tests for MccsPasdBus."""

# pylint: disable=too-many-lines
from __future__ import annotations

import gc
import json
import random

import pytest
import tango
from ska_control_model import AdminMode, HealthState, ResultCode, SimulationMode
from ska_low_pasd_driver import FndhSimulator, SmartboxSimulator
from ska_low_pasd_driver.pasd_bus_conversions import (
    FndhAlarmFlags,
    PasdConversionUtility,
    SmartboxAlarmFlags,
)
from ska_low_pasd_driver.pasd_bus_simulator import PasdHardwareSimulator
from ska_tango_testing.mock.placeholders import Anything, OneOf
from ska_tango_testing.mock.tango import MockTangoEventCallbackGroup

from ska_low_mccs_pasd import MccsPasdBus
from ska_low_mccs_pasd.pasd_data import PasdData
from tests.harness import INPUT_VOLTAGE_THRESHOLDS, PasdTangoTestHarness

# TODO: Weird hang-at-garbage-collection bug
gc.disable()

FEM_CURRENT_TRIP_THRESHOLD = 300


@pytest.fixture(name="change_event_callbacks")
def change_event_callbacks_fixture(
    smartbox_id: int,
) -> MockTangoEventCallbackGroup:
    """
    Return a dictionary of change event callbacks with asynchrony support.

    :param smartbox_id: id of the smartbox being addressed.

    :return: a collections.defaultdict that returns change event
        callbacks by name.
    """
    return MockTangoEventCallbackGroup(
        "adminMode",
        "healthState",
        "lrcFinished",
        "state",
        "fndhStatus",
        "fndhLedPattern",
        "fndhPortsPowerSensed",
        "fndhPortsPowerControl",
        "fndhPortsStuckState",
        "fndhOutsideTemperatureThresholds",
        "fndhFailedPollCount",
        "smartboxFailedPollCount",
        f"smartbox{smartbox_id}LedPattern",
        f"smartbox{smartbox_id}PortBreakersTripped",
        f"smartbox{smartbox_id}PortsPowerSensed",
        f"smartbox{smartbox_id}AlarmFlags",
        f"smartbox{smartbox_id}PcbTemperatureThresholds",
        f"smartbox{smartbox_id}FemCurrentTripThresholds",
        f"smartbox{smartbox_id}InputVoltageThresholds",
        timeout=45.0,
        assert_no_error=False,
    )


@pytest.fixture(name="pasd_bus_device")
def pasd_bus_device_fixture(
    mock_pasd_hw_simulators: dict[int, PasdHardwareSimulator],
    station_label: str,
) -> tango.DeviceProxy:
    """
    Fixture that returns a proxy to the PaSD bus Tango device under test.

    :param mock_pasd_hw_simulators:
        the FNDH and smartbox simulator backends that the TCP server will front,
        each wrapped with a mock so that we can assert calls.
    :param station_label: The label of the station under test.
    :yield: a proxy to the PaSD bus Tango device under test.
    """
    harness = PasdTangoTestHarness(station_label=station_label)
    harness.set_pasd_bus_simulator(mock_pasd_hw_simulators)
    harness.set_pasd_bus_device(
        station_label=station_label, polling_rate=0.1, device_polling_rate=0.1
    )
    with harness as context:
        pasd_bus_device = context.get_pasd_bus_device()
        pasd_bus_device.simulationMode = SimulationMode.TRUE
        yield pasd_bus_device


@pytest.fixture(name="patched_pasd_bus_device")
def patched_pasd_bus_device_fixture(
    mock_pasd_hw_simulators: dict[int, PasdHardwareSimulator],
    station_label: str,
) -> tango.DeviceProxy:
    """
    Fixture that returns a PaSD bus device that can be given poll responses.

    :param mock_pasd_hw_simulators:
        the FNDH and smartbox simulator backends that the TCP server will front,
        each wrapped with a mock so that we can assert calls.
    :param station_label: The label of the station under test.
    :yield: a proxy to the PaSD bus Tango device under test.
    """

    class PatchedMccsPasdBus(MccsPasdBus):
        """A PaSD bus device that can be given the response to a poll."""

        @tango.server.command
        def CallDeviceStateCallback(self, argin: str) -> None:
            """
            Give the device the response to a poll, as if the poller had received it.

            :param argin: json-ified dict of the device id and the response.
            """
            response = json.loads(argin)
            self._pasd_device_state_callback(response.pop("device_id"), **response)

    harness = PasdTangoTestHarness(station_label=station_label)
    harness.set_pasd_bus_simulator(mock_pasd_hw_simulators)
    harness.set_pasd_bus_device(
        station_label=station_label,
        polling_rate=0.1,
        device_polling_rate=0.1,
        device_class=PatchedMccsPasdBus,
    )
    with harness as context:
        pasd_bus_device = context.get_pasd_bus_device()
        pasd_bus_device.simulationMode = SimulationMode.TRUE
        yield pasd_bus_device


@pytest.fixture(name="smartbox_ids")
def smartbox_ids_fixture() -> list[int]:
    """
    Return the smartbox_ids to be set on the pasd_bus_device.

    :return: the list of smartbox_ids for each FNDH port.
    """
    # Initialize the list to 0 (i.e. no smartbox connected)
    ids = [0] * PasdData.NUMBER_OF_FNDH_PORTS
    ids[0] = 1
    ids[1] = 2
    ids[2] = 3
    ids[3] = 7
    ids[12] = PasdData.MAX_NUMBER_OF_SMARTBOXES_PER_STATION
    return ids


@pytest.fixture(name="change_event_callbacks_multiple_smartboxes")
def change_event_callbacks_multiple_smartboxes_fixture(
    smartbox_ids: list[int],
) -> MockTangoEventCallbackGroup:
    """
    Return a dictionary of change event callbacks with asynchrony support.

    :param smartbox_ids: list of smartbox IDs being addressed.

    :return: a collections.defaultdict that returns change event
        callbacks by name.
    """
    attributes = [
        "adminMode",
        "healthState",
        "state",
        "fndhPortsPowerSensed",
    ]
    for smartbox_id in smartbox_ids:
        if smartbox_id != 0:
            attributes.append(f"smartbox{smartbox_id}FirmwareVersion")
            attributes.append(f"smartbox{smartbox_id}InputVoltage")
            attributes.append(f"smartbox{smartbox_id}AlarmFlags")
            attributes.append(f"smartbox{smartbox_id}Uptime")

    return MockTangoEventCallbackGroup(
        *attributes,
        timeout=45.0,
        assert_no_error=False,
    )


@pytest.fixture(name="pasd_bus_device_using_smartbox_ids")
def pasd_bus_device_using_smartbox_ids_fixture(
    mock_pasd_hw_simulators: dict[int, PasdHardwareSimulator],
    smartbox_ids: list[int],
    station_label: str,
) -> tango.DeviceProxy:
    """
    Fixture that returns a proxy to the PaSD bus Tango device under test.

    :param mock_pasd_hw_simulators:
        the FNDH and smartbox simulator backends that the TCP server will front,
        each wrapped with a mock so that we can assert calls.
    :param smartbox_ids: list of smartbox IDs to set on the PaSD bus device.
    :param station_label: The label of the station under test.
    :yield: a proxy to the PaSD bus Tango device under test.
    """
    harness = PasdTangoTestHarness(station_label=station_label)
    harness.set_pasd_bus_simulator(mock_pasd_hw_simulators)
    harness.set_pasd_bus_device(
        station_label=station_label,
        polling_rate=0.1,
        device_polling_rate=0.1,
        smartbox_ids=smartbox_ids,
    )
    with harness as context:
        pasd_bus_device = context.get_pasd_bus_device()
        pasd_bus_device.simulationMode = SimulationMode.TRUE
        yield pasd_bus_device


def test_communication(  # pylint: disable=too-many-statements
    pasd_bus_device: tango.DeviceProxy,
    fndh_simulator: FndhSimulator,
    smartbox_simulator: SmartboxSimulator,
    smartbox_id: int,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test the Tango device's communication with the PaSD bus.

    :param pasd_bus_device: a proxy to the PaSD bus device under test.
    :param fndh_simulator: the FNDH simulator under test
    :param smartbox_simulator: the smartbox simulator under test.
    :param smartbox_id: id of the smartbox being addressed.
    :param change_event_callbacks: dictionary of mock change event
        callbacks with asynchrony support
    """
    assert pasd_bus_device.adminMode == AdminMode.OFFLINE

    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)

    pasd_bus_device.subscribe_event(
        "healthState",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["healthState"],
    )

    change_event_callbacks["healthState"].assert_change_event(
        OneOf(HealthState.UNKNOWN, HealthState.FAILED)
    )
    assert pasd_bus_device.healthState in (HealthState.UNKNOWN, HealthState.FAILED)

    # This is a bit of a cheat.
    # It's an implementation-dependent detail that
    # this is one of the last attributes to be read from the simulator.
    # We subscribe events on this attribute because we know that
    # once we have an updated value for this attribute,
    # we have an updated value for all of them.
    pasd_bus_device.subscribe_event(
        f"smartbox{smartbox_id}AlarmFlags",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks[f"smartbox{smartbox_id}AlarmFlags"],
    )
    change_event_callbacks[f"smartbox{smartbox_id}AlarmFlags"].assert_change_event(None)

    pasd_bus_device.adminMode = AdminMode.ONLINE  # type: ignore[assignment]

    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)
    # The HealthRecorder subscribes from its own thread. If it subscribes between
    # adminMode ONLINE and communication ESTABLISHED, it reads INVALID quality and
    # publishes UNKNOWN before OK.
    change_event_callbacks["healthState"].assert_change_event(
        HealthState.OK, lookahead=2, consume_nonmatches=True
    )
    assert pasd_bus_device.healthState == HealthState.OK

    change_event_callbacks[f"smartbox{smartbox_id}AlarmFlags"].assert_change_event(
        Anything
    )

    assert (
        pasd_bus_device.fndhModbusRegisterMapRevisionNumber
        == FndhSimulator.MODBUS_REGISTER_MAP_REVISION
    )
    assert pasd_bus_device.fndhPcbRevisionNumber == FndhSimulator.PCB_REVISION
    assert (
        pasd_bus_device.fndhCpuId
        == PasdConversionUtility.convert_cpu_id(FndhSimulator.CPU_ID)[0]
    )
    assert (
        pasd_bus_device.fndhChipId
        == PasdConversionUtility.convert_chip_id(FndhSimulator.CHIP_ID)[0]
    )
    assert (
        pasd_bus_device.fndhFirmwareVersion
        == PasdConversionUtility.convert_firmware_version(
            [FndhSimulator.DEFAULT_FIRMWARE_VERSION]
        )[0]
    )
    assert (
        pasd_bus_device.fndhUptime
        <= PasdConversionUtility.convert_uptime(fndh_simulator.uptime)[0]
    )
    assert pasd_bus_device.fndhSysAddress == FndhSimulator.SYS_ADDRESS
    assert pasd_bus_device.fndhStatus == "OK"
    assert pasd_bus_device.fndhLedPattern == "service: OFF, status: GREENSLOW"
    assert (
        pasd_bus_device.fndhPsu48vVoltage1
        == PasdConversionUtility.scale_volts(FndhSimulator.DEFAULT_PSU48V_VOLTAGE_1)[0]
    )
    assert (
        pasd_bus_device.fndhPsu48vVoltage2
        == PasdConversionUtility.scale_volts(FndhSimulator.DEFAULT_PSU48V_VOLTAGE_2)[0]
    )
    assert (
        pasd_bus_device.fndhPsu48vCurrent
        == PasdConversionUtility.scale_48vcurrents(
            [FndhSimulator.DEFAULT_PSU48V_CURRENT]
        )[0]
    )
    assert (
        pasd_bus_device.fndhPsu48vTemperature1
        == PasdConversionUtility.scale_signed_16bit(
            FndhSimulator.DEFAULT_PSU48V_TEMPERATURE_1
        )[0]
    )
    assert (
        pasd_bus_device.fndhPsu48vTemperature2
        == PasdConversionUtility.scale_signed_16bit(
            FndhSimulator.DEFAULT_PSU48V_TEMPERATURE_2
        )[0]
    )
    assert (
        pasd_bus_device.fndhPanelTemperature
        == PasdConversionUtility.scale_signed_16bit(
            [FndhSimulator.DEFAULT_PANEL_TEMPERATURE]
        )[0]
    )
    assert (
        pasd_bus_device.fndhFncbTemperature
        == PasdConversionUtility.scale_signed_16bit(
            [FndhSimulator.DEFAULT_FNCB_TEMPERATURE]
        )[0]
    )
    assert pasd_bus_device.fndhFncbHumidity == FndhSimulator.DEFAULT_FNCB_HUMIDITY
    assert (
        pasd_bus_device.fndhCommsGatewayTemperature
        == PasdConversionUtility.scale_signed_16bit(
            [FndhSimulator.DEFAULT_COMMS_GATEWAY_TEMPERATURE]
        )[0]
    )
    assert (
        pasd_bus_device.fndhPowerModuleTemperature
        == PasdConversionUtility.scale_signed_16bit(
            [FndhSimulator.DEFAULT_POWER_MODULE_TEMPERATURE]
        )[0]
    )
    assert (
        pasd_bus_device.fndhOutsideTemperature
        == PasdConversionUtility.scale_signed_16bit(
            [FndhSimulator.DEFAULT_OUTSIDE_TEMPERATURE]
        )[0]
    )
    assert (
        pasd_bus_device.fndhInternalAmbientTemperature
        == PasdConversionUtility.scale_signed_16bit(
            [FndhSimulator.DEFAULT_INTERNAL_AMBIENT_TEMPERATURE]
        )[0]
    )
    assert list(pasd_bus_device.fndhPortForcings) == fndh_simulator.port_forcings
    assert (
        list(pasd_bus_device.fndhPortsDesiredPowerOnline)
        == fndh_simulator.ports_desired_power_when_online
    )
    assert (
        list(pasd_bus_device.fndhPortsDesiredPowerOffline)
        == fndh_simulator.ports_desired_power_when_offline
    )
    assert (
        list(pasd_bus_device.fndhPortsPowerSensed) == fndh_simulator.ports_power_sensed
    )
    assert (
        list(pasd_bus_device.fndhPortsPowerControl)
        == fndh_simulator.ports_power_control
    )
    assert list(
        pasd_bus_device.fndhPsu48vVoltage1Thresholds
    ) == PasdConversionUtility.scale_volts(fndh_simulator.psu48v_voltage_1_thresholds)
    assert list(
        pasd_bus_device.fndhPsu48vVoltage2Thresholds
    ) == PasdConversionUtility.scale_volts(fndh_simulator.psu48v_voltage_2_thresholds)
    assert list(
        pasd_bus_device.fndhPsu48vCurrentThresholds
    ) == PasdConversionUtility.scale_48vcurrents(
        fndh_simulator.psu48v_current_thresholds
    )
    assert list(
        pasd_bus_device.fndhPsu48vTemperature1Thresholds
    ) == PasdConversionUtility.scale_signed_16bit(
        fndh_simulator.psu48v_temperature_1_thresholds
    )
    assert list(
        pasd_bus_device.fndhPsu48vTemperature2Thresholds
    ) == PasdConversionUtility.scale_signed_16bit(
        fndh_simulator.psu48v_temperature_2_thresholds
    )
    assert list(
        pasd_bus_device.fndhPanelTemperatureThresholds
    ) == PasdConversionUtility.scale_signed_16bit(
        fndh_simulator.panel_temperature_thresholds
    )
    assert list(
        pasd_bus_device.fndhFncbTemperatureThresholds
    ) == PasdConversionUtility.scale_signed_16bit(
        fndh_simulator.fncb_temperature_thresholds
    )
    assert (
        list(pasd_bus_device.fndhFncbHumidityThresholds)
        == fndh_simulator.fncb_humidity_thresholds
    )
    assert list(
        pasd_bus_device.fndhCommsGatewayTemperatureThresholds
    ) == PasdConversionUtility.scale_signed_16bit(
        fndh_simulator.comms_gateway_temperature_thresholds
    )
    assert list(
        pasd_bus_device.fndhPowerModuleTemperatureThresholds
    ) == PasdConversionUtility.scale_signed_16bit(
        fndh_simulator.power_module_temperature_thresholds
    )
    assert list(
        pasd_bus_device.fndhOutsideTemperatureThresholds
    ) == PasdConversionUtility.scale_signed_16bit(
        fndh_simulator.outside_temperature_thresholds
    )
    assert list(
        pasd_bus_device.fndhInternalAmbientTemperatureThresholds
    ) == PasdConversionUtility.scale_signed_16bit(
        fndh_simulator.internal_ambient_temperature_thresholds
    )
    assert pasd_bus_device.fndhWarningFlags == FndhAlarmFlags.NONE.name
    assert pasd_bus_device.fndhAlarmFlags == FndhAlarmFlags.NONE.name
    assert (
        getattr(
            pasd_bus_device,
            f"smartbox{smartbox_id}ModbusRegisterMapRevisionNumber",
        )
        == SmartboxSimulator.MODBUS_REGISTER_MAP_REVISION
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}PcbRevisionNumber")
        == SmartboxSimulator.PCB_REVISION
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}CpuId")
        == PasdConversionUtility.convert_cpu_id(SmartboxSimulator.CPU_ID)[0]
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}ChipId")
        == PasdConversionUtility.convert_chip_id(SmartboxSimulator.CHIP_ID)[0]
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}FirmwareVersion")
        == PasdConversionUtility.convert_firmware_version(
            [SmartboxSimulator.DEFAULT_FIRMWARE_VERSION]
        )[0]
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}Uptime")
        <= PasdConversionUtility.convert_uptime(smartbox_simulator.uptime)[0]
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}Status")
        == SmartboxSimulator.DEFAULT_STATUS.name
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}LedPattern")
        == "service: OFF, status: YELLOWFAST"
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}InputVoltage")
        == PasdConversionUtility.scale_volts([SmartboxSimulator.DEFAULT_INPUT_VOLTAGE])[
            0
        ]
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}PowerSupplyOutputVoltage")
        == PasdConversionUtility.scale_volts(
            [SmartboxSimulator.DEFAULT_POWER_SUPPLY_OUTPUT_VOLTAGE]
        )[0]
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}PowerSupplyTemperature")
        == PasdConversionUtility.scale_signed_16bit(
            [SmartboxSimulator.DEFAULT_POWER_SUPPLY_TEMPERATURE]
        )[0]
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}PcbTemperature")
        == PasdConversionUtility.scale_signed_16bit(
            [SmartboxSimulator.DEFAULT_PCB_TEMPERATURE]
        )[0]
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}FemAmbientTemperature")
        == PasdConversionUtility.scale_signed_16bit(
            [SmartboxSimulator.DEFAULT_FEM_AMBIENT_TEMPERATURE]
        )[0]
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}FemCaseTemperature1")
        == PasdConversionUtility.scale_signed_16bit(
            SmartboxSimulator.DEFAULT_FEM_CASE_TEMPERATURE_1
        )[0]
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}FemCaseTemperature2")
        == PasdConversionUtility.scale_signed_16bit(
            SmartboxSimulator.DEFAULT_FEM_CASE_TEMPERATURE_2
        )[0]
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}FemHeatsinkTemperature1")
        == PasdConversionUtility.scale_signed_16bit(
            SmartboxSimulator.DEFAULT_FEM_HEATSINK_TEMPERATURE_1
        )[0]
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}FemHeatsinkTemperature2")
        == PasdConversionUtility.scale_signed_16bit(
            SmartboxSimulator.DEFAULT_FEM_HEATSINK_TEMPERATURE_2
        )[0]
    )
    assert (
        list(getattr(pasd_bus_device, f"smartbox{smartbox_id}PortForcings"))
        == smartbox_simulator.port_forcings
    )
    assert (
        list(getattr(pasd_bus_device, f"smartbox{smartbox_id}PortBreakersTripped"))
        == smartbox_simulator.port_breakers_tripped
    )
    assert (
        list(
            getattr(
                pasd_bus_device,
                f"smartbox{smartbox_id}PortsDesiredPowerOnline",
            )
        )
        == smartbox_simulator.ports_desired_power_when_online
    )
    assert (
        list(
            getattr(
                pasd_bus_device,
                f"smartbox{smartbox_id}PortsDesiredPowerOffline",
            )
        )
        == smartbox_simulator.ports_desired_power_when_offline
    )
    assert (
        list(getattr(pasd_bus_device, f"smartbox{smartbox_id}PortsPowerSensed"))
        == smartbox_simulator.ports_power_sensed
    )
    assert (
        list(getattr(pasd_bus_device, f"smartbox{smartbox_id}PortsCurrentDraw"))
        == smartbox_simulator.ports_current_draw
    )
    assert list(
        getattr(pasd_bus_device, f"smartbox{smartbox_id}InputVoltageThresholds")
    ) == PasdConversionUtility.scale_volts(smartbox_simulator.input_voltage_thresholds)
    assert list(
        getattr(
            pasd_bus_device,
            f"smartbox{smartbox_id}PowerSupplyOutputVoltageThresholds",
        )
    ) == PasdConversionUtility.scale_volts(
        smartbox_simulator.power_supply_output_voltage_thresholds
    )
    assert list(
        getattr(
            pasd_bus_device,
            f"smartbox{smartbox_id}PowerSupplyTemperatureThresholds",
        )
    ) == PasdConversionUtility.scale_signed_16bit(
        smartbox_simulator.power_supply_temperature_thresholds
    )
    assert list(
        getattr(pasd_bus_device, f"smartbox{smartbox_id}PcbTemperatureThresholds")
    ) == PasdConversionUtility.scale_signed_16bit(
        smartbox_simulator.pcb_temperature_thresholds
    )
    assert list(
        getattr(
            pasd_bus_device,
            f"smartbox{smartbox_id}FemAmbientTemperatureThresholds",
        )
    ) == PasdConversionUtility.scale_signed_16bit(
        smartbox_simulator.fem_ambient_temperature_thresholds
    )
    assert list(
        getattr(
            pasd_bus_device,
            f"smartbox{smartbox_id}FemCaseTemperature1Thresholds",
        )
    ) == PasdConversionUtility.scale_signed_16bit(
        smartbox_simulator.fem_case_temperature_1_thresholds
    )
    assert list(
        getattr(
            pasd_bus_device,
            f"smartbox{smartbox_id}FemCaseTemperature2Thresholds",
        )
    ) == PasdConversionUtility.scale_signed_16bit(
        smartbox_simulator.fem_case_temperature_2_thresholds
    )
    assert list(
        getattr(
            pasd_bus_device,
            f"smartbox{smartbox_id}FemHeatsinkTemperature1Thresholds",
        )
    ) == PasdConversionUtility.scale_signed_16bit(
        smartbox_simulator.fem_heatsink_temperature_1_thresholds
    )
    assert list(
        getattr(
            pasd_bus_device,
            f"smartbox{smartbox_id}FemHeatsinkTemperature2Thresholds",
        )
    ) == PasdConversionUtility.scale_signed_16bit(
        smartbox_simulator.fem_heatsink_temperature_2_thresholds
    )
    assert (
        list(getattr(pasd_bus_device, f"smartbox{smartbox_id}FemCurrentTripThresholds"))
        == smartbox_simulator.fem_current_trip_thresholds
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}WarningFlags")
        == SmartboxAlarmFlags.NONE.name
    )
    assert (
        getattr(pasd_bus_device, f"smartbox{smartbox_id}AlarmFlags")
        == SmartboxAlarmFlags.NONE.name
    )


def test_abort(
    pasd_bus_device: tango.DeviceProxy,
    fndh_simulator: FndhSimulator,
    smartbox_id: int,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test that Abort clears pending FNDH and smartbox port power changes.

    :param pasd_bus_device: a proxy to the PaSD bus device under test.
    :param fndh_simulator: the FNDH simulator under test.
    :param smartbox_id: id of the smartbox being addressed.
    :param change_event_callbacks: dictionary of mock change event
        callbacks with asynchrony support
    """
    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)

    pasd_bus_device.subscribe_event(
        "fndhPortsPowerSensed",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["fndhPortsPowerSensed"],
    )
    change_event_callbacks.assert_change_event("fndhPortsPowerSensed", None)

    pasd_bus_device.subscribe_event(
        "lrcFinished",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["lrcFinished"],
    )

    pasd_bus_device.adminMode = AdminMode.ONLINE  # type: ignore[assignment]

    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)
    change_event_callbacks.assert_change_event(
        "fndhPortsPowerSensed", fndh_simulator.ports_power_sensed, lookahead=2
    )
    # Drain the initial lrcFinished subscription event (empty before any LRC completes)
    change_event_callbacks.assert_change_event("lrcFinished", Anything)

    # Queue FNDH port power changes, as FieldStation On does via set_fndh_port_powers
    fndh_port_powers: list[bool | None] = [True] * PasdData.NUMBER_OF_FNDH_PORTS
    pasd_bus_device.SetFndhPortPowers(
        json.dumps({"port_powers": fndh_port_powers, "stay_on_when_offline": False})
    )

    # Queue smartbox port power changes, as FieldStation On does via
    # set_smartbox_port_powers
    smartbox_port_powers: list[bool | None] = [True] * PasdData.NUMBER_OF_SMARTBOX_PORTS
    pasd_bus_device.SetSmartboxPortPowers(
        json.dumps(
            {
                "smartbox_number": smartbox_id,
                "port_powers": smartbox_port_powers,
                "stay_on_when_offline": False,
            }
        )
    )

    [[result_code], [task_id]] = pasd_bus_device.Abort()
    assert ResultCode(result_code) == ResultCode.STARTED

    call = change_event_callbacks.assert_change_event(
        "lrcFinished", Anything, lookahead=3
    )
    lrc_info = json.loads(call["attribute_value"][-1])
    assert lrc_info["uid"] == task_id
    assert lrc_info["status"] == "COMPLETED"
    assert lrc_info["result"] == [int(ResultCode.OK), "Abort completed OK"]


def test_set_fndh_port_powers(
    pasd_bus_device: tango.DeviceProxy,
    fndh_simulator: FndhSimulator,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test the Tango device can be used to turn FNDH ports on and off.

    :param pasd_bus_device: a proxy to the PaSD bus device under test.
    :param fndh_simulator: the FNDH simulator under test
    :param change_event_callbacks: dictionary of mock change event
        callbacks with asynchrony support
    """
    assert pasd_bus_device.adminMode == AdminMode.OFFLINE

    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)

    pasd_bus_device.subscribe_event(
        "fndhPortsPowerSensed",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["fndhPortsPowerSensed"],
    )
    change_event_callbacks.assert_change_event("fndhPortsPowerSensed", None)

    pasd_bus_device.adminMode = AdminMode.ONLINE  # type: ignore[assignment]

    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)

    pasd_bus_device.InitializeFndh()
    change_event_callbacks.assert_change_event(
        "fndhPortsPowerSensed", fndh_simulator.ports_power_sensed
    )

    for i in range(1, 5):
        print(f"\nTest iteration {i}")
        fndh_ports_power_sensed = list(pasd_bus_device.fndhPortsPowerSensed)

        desired_port_powers: list[bool | None] = random.choices(
            [True, False, None], k=len(fndh_ports_power_sensed)
        )

        expected_fndh_ports_power_sensed = list(fndh_ports_power_sensed)

        json_arg = {
            "port_powers": desired_port_powers,
            "stay_on_when_offline": False,
        }
        pasd_bus_device.SetFndhPortPowers(json.dumps(json_arg))

        for j, desired in enumerate(desired_port_powers):
            if desired is not None:
                expected_fndh_ports_power_sensed[j] = desired
                change_event_callbacks.assert_change_event(
                    "fndhPortsPowerSensed", expected_fndh_ports_power_sensed
                )


def test_fndh_led_pattern(
    pasd_bus_device: tango.DeviceProxy,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test the Tango device can be used to set the FNDH LED pattern.

    :param pasd_bus_device: a proxy to the PaSD bus device under test.
    :param change_event_callbacks: dictionary of mock change event
        callbacks with asynchrony support
    """
    assert pasd_bus_device.adminMode == AdminMode.OFFLINE

    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)

    pasd_bus_device.subscribe_event(
        "fndhLedPattern",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["fndhLedPattern"],
    )
    change_event_callbacks.assert_change_event("fndhLedPattern", None)

    pasd_bus_device.adminMode = AdminMode.ONLINE  # type: ignore[assignment]

    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)

    change_event_callbacks.assert_change_event(
        "fndhLedPattern", "service: OFF, status: GREENSLOW"
    )

    # Check for validation error
    json_argument = json.dumps({"pattern": "SERVICE"})
    with pytest.raises(tango.DevFailed) as exception:
        pasd_bus_device.SetFndhLedPattern(json_argument)
    assert "ValidateJSONArgsError" in str(exception.value)

    # Set correct values
    json_argument = json.dumps({"pattern": "FAST"})
    pasd_bus_device.SetFndhLedPattern(json_argument)
    change_event_callbacks.assert_change_event(
        "fndhLedPattern", "service: FAST, status: GREENSLOW"
    )


def test_fndh_low_pass_filters(
    pasd_bus_device: tango.DeviceProxy,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test the Tango device can be used to set the FNDH LED pattern.

    :param pasd_bus_device: a proxy to the PaSD bus device under test.
    :param change_event_callbacks: dictionary of mock change event
        callbacks with asynchrony support
    """
    pasd_bus_device.simulationMode = SimulationMode.FALSE
    assert pasd_bus_device.adminMode == AdminMode.OFFLINE
    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)
    pasd_bus_device.adminMode = AdminMode.ONLINE
    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)

    # Check for validation errors
    json_argument = json.dumps({"cutoff": 0.09})
    with pytest.raises(tango.DevFailed) as exception:
        pasd_bus_device.SetFndhLowPassFilters(json_argument)
    assert "ValidateJSONArgsError" in str(exception.value)
    json_argument = json.dumps({"cutoff": 1000.1})
    with pytest.raises(tango.DevFailed) as exception:
        pasd_bus_device.SetFndhLowPassFilters(json_argument)
    assert "ValidateJSONArgsError" in str(exception.value)

    # Set correct values
    json_argument = json.dumps({"cutoff": 10.0})
    pasd_bus_device.SetFndhLowPassFilters(json_argument)
    json_argument = json.dumps({"cutoff": 10.0, "extra_sensors": True})
    pasd_bus_device.SetFndhLowPassFilters(json_argument)


def test_fndh_port_faults(
    pasd_bus_device: tango.DeviceProxy,
    fndh_simulator: FndhSimulator,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test the Tango device can be used to reset a smartbox port's breaker.

    :param pasd_bus_device: a proxy to the PaSD bus device under test.
    :param fndh_simulator: the smartbox simulator under test.
    :param change_event_callbacks: dictionary of mock change event
        callbacks with asynchrony support
    """
    fndh_ports_connected = fndh_simulator.ports_connected
    connected_fndh_port = fndh_ports_connected.index(True) + 1

    # Confirm a connected port is turned on
    assert fndh_simulator.turn_port_on(connected_fndh_port) is None
    # Simulate over current condition and check
    assert fndh_simulator.simulate_port_over_current(connected_fndh_port)
    fndh_ports_power_sensed = fndh_simulator.ports_power_sensed
    assert fndh_ports_power_sensed[connected_fndh_port - 1] is False
    fndh_ports_power_control = fndh_simulator.ports_power_control
    assert fndh_ports_power_control[connected_fndh_port - 1] is False

    assert pasd_bus_device.adminMode == AdminMode.OFFLINE

    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)
    pasd_bus_device.subscribe_event(
        "fndhPortsPowerSensed",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["fndhPortsPowerSensed"],
    )
    change_event_callbacks.assert_change_event("fndhPortsPowerSensed", None)
    pasd_bus_device.subscribe_event(
        "fndhPortsPowerControl",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["fndhPortsPowerControl"],
    )
    change_event_callbacks.assert_change_event("fndhPortsPowerControl", None)

    pasd_bus_device.adminMode = AdminMode.ONLINE  # type: ignore[assignment]

    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)

    change_event_callbacks.assert_change_event(
        "fndhPortsPowerSensed", fndh_ports_power_sensed, lookahead=2
    )
    change_event_callbacks.assert_change_event(
        "fndhPortsPowerControl", fndh_ports_power_control, lookahead=2
    )

    # Revert over current condition and check
    assert fndh_simulator.simulate_port_over_current(connected_fndh_port, False)
    fndh_ports_power_sensed[connected_fndh_port - 1] = True
    change_event_callbacks.assert_change_event(
        "fndhPortsPowerSensed", fndh_ports_power_sensed, lookahead=2
    )

    # Test port stuck on condition
    assert fndh_simulator.simulate_port_stuck_on(connected_fndh_port)
    assert fndh_simulator.simulate_port_forcing(False)

    fndh_ports_power_sensed = fndh_simulator.ports_power_sensed
    assert fndh_ports_power_sensed[connected_fndh_port - 1]
    fndh_ports_power_control = fndh_simulator.ports_power_control
    assert fndh_ports_power_control[connected_fndh_port - 1] is False

    change_event_callbacks.assert_change_event(
        "fndhPortsPowerSensed", fndh_ports_power_sensed, lookahead=2
    )
    change_event_callbacks.assert_change_event(
        "fndhPortsPowerControl", fndh_ports_power_control, lookahead=2
    )


def test_fndh_ports_stuck_state(
    pasd_bus_device: tango.DeviceProxy,
    fndh_simulator: FndhSimulator,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test the bus reports which FNDH ports are stuck ON or OFF, from one poll.

    The sensed and control port powers are read together, so comparing
    them here cannot see the transient mismatch that the FNDH sees when
    it receives them as two separate events.

    :param pasd_bus_device: a proxy to the PaSD bus device under test.
    :param fndh_simulator: the FNDH simulator under test.
    :param change_event_callbacks: dictionary of mock change event
        callbacks with asynchrony support
    """
    connected_ports = [
        port
        for port, connected in enumerate(fndh_simulator.ports_connected, start=1)
        if connected
    ]
    stuck_on_port, stuck_off_port = connected_ports[:2]

    # Sensed ON with the control line OFF is stuck ON; sensed OFF with the
    # control line ON is stuck OFF.
    assert fndh_simulator.simulate_port_stuck_on(stuck_on_port)
    assert fndh_simulator.simulate_port_stuck_off(stuck_off_port)
    assert fndh_simulator.ports_power_sensed[stuck_on_port - 1] is True
    assert fndh_simulator.ports_power_control[stuck_on_port - 1] is False
    assert fndh_simulator.ports_power_sensed[stuck_off_port - 1] is False
    assert fndh_simulator.ports_power_control[stuck_off_port - 1] is True

    # Tango delivers a string array attribute's value as a tuple.
    all_ok = ["OK"] * PasdData.NUMBER_OF_FNDH_PORTS
    both_stuck = list(all_ok)
    both_stuck[stuck_on_port - 1] = "STUCK_ON"
    both_stuck[stuck_off_port - 1] = "STUCK_OFF"

    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)
    pasd_bus_device.subscribe_event(
        "fndhPortsStuckState",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["fndhPortsStuckState"],
    )
    change_event_callbacks.assert_change_event("fndhPortsStuckState", None)

    pasd_bus_device.adminMode = AdminMode.ONLINE  # type: ignore[assignment]
    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)

    change_event_callbacks.assert_change_event(
        "fndhPortsStuckState", tuple(both_stuck), lookahead=2
    )

    # Both faults clear.
    assert fndh_simulator.simulate_port_stuck_on(stuck_on_port, False)
    assert fndh_simulator.simulate_port_stuck_off(stuck_off_port, False)
    change_event_callbacks.assert_change_event(
        "fndhPortsStuckState", tuple(all_ok), lookahead=3
    )


def test_fndh_ports_stuck_state_invalid_when_ports_read_fails(
    patched_pasd_bus_device: tango.DeviceProxy,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test the stuck state is marked invalid when the FNDH ports can't be read.

    It is derived from the sensed and control port powers, so it is
    marked invalid at the same time as they are.

    :param patched_pasd_bus_device: a proxy to the PaSD bus device under test,
        which can be given the response to a poll.
    :param change_event_callbacks: dictionary of mock change event
        callbacks with asynchrony support
    """
    pasd_bus_device = patched_pasd_bus_device
    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)
    for attribute_name in ("fndhPortsPowerSensed", "fndhPortsStuckState"):
        pasd_bus_device.subscribe_event(
            attribute_name,
            tango.EventType.CHANGE_EVENT,
            change_event_callbacks[attribute_name],
        )
        change_event_callbacks.assert_change_event(attribute_name, None)

    pasd_bus_device.adminMode = AdminMode.ONLINE  # type: ignore[assignment]
    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)
    change_event_callbacks.assert_change_event(
        "fndhPortsStuckState",
        ("OK",) * PasdData.NUMBER_OF_FNDH_PORTS,
        lookahead=2,
    )

    # The response to a read of the FNDH's ports is an error, which names
    # the attributes that could not be read.
    pasd_bus_device.CallDeviceStateCallback(
        json.dumps(
            {
                "device_id": PasdData.FNDH_DEVICE_ID,
                "error": {"code": "read", "detail": "Modbus exception."},
                "attributes": [
                    "port_forcings",
                    "ports_desired_power_when_online",
                    "ports_desired_power_when_offline",
                    "ports_power_sensed",
                    "ports_power_control",
                ],
            }
        )
    )

    # The attributes that are read from the registers are marked invalid ...
    change_event_callbacks["fndhPortsPowerSensed"].assert_against_call(
        attribute_quality=tango.AttrQuality.ATTR_INVALID, lookahead=15
    )
    # ... and so is the stuck state that is derived from them.
    change_event_callbacks["fndhPortsStuckState"].assert_against_call(
        attribute_quality=tango.AttrQuality.ATTR_INVALID, lookahead=15
    )


def test_set_smartbox_port_powers(
    pasd_bus_device: tango.DeviceProxy,
    smartbox_simulator: SmartboxSimulator,
    smartbox_id: int,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test the Tango device can be used to turn smartbox ports on and off.

    :param pasd_bus_device: a proxy to the PaSD bus device under test.
    :param smartbox_simulator: the smartbox simulator under test.
    :param smartbox_id: id of the smartbox being addressed.
    :param change_event_callbacks: dictionary of mock change event
        callbacks with asynchrony support
    """
    assert pasd_bus_device.adminMode == AdminMode.OFFLINE

    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)

    pasd_bus_device.subscribe_event(
        f"smartbox{smartbox_id}PortsPowerSensed",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks[f"smartbox{smartbox_id}PortsPowerSensed"],
    )
    change_event_callbacks.assert_change_event(
        f"smartbox{smartbox_id}PortsPowerSensed", None
    )

    pasd_bus_device.adminMode = AdminMode.ONLINE  # type: ignore[assignment]

    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)

    pasd_bus_device.InitializeSmartbox(smartbox_id)
    change_event_callbacks.assert_change_event(
        f"smartbox{smartbox_id}PortsPowerSensed",
        smartbox_simulator.ports_power_sensed,
    )

    for i in range(1, 5):
        print(f"\nTest iteration {i}")
        ports_power_sensed = list(
            getattr(pasd_bus_device, f"smartbox{smartbox_id}PortsPowerSensed")
        )

        desired_port_powers: list[bool | None] = random.choices(
            [True, False, None], k=len(ports_power_sensed)
        )

        expected_ports_power_sensed = list(ports_power_sensed)
        for i, desired in enumerate(desired_port_powers):
            if desired is not None:
                expected_ports_power_sensed[i] = desired

        json_arg = {
            "smartbox_number": smartbox_id,
            "port_powers": desired_port_powers,
            "stay_on_when_offline": False,
        }
        pasd_bus_device.SetSmartboxPortPowers(json.dumps(json_arg))
        change_event_callbacks.assert_change_event(
            f"smartbox{smartbox_id}PortsPowerSensed", expected_ports_power_sensed
        )


def test_reset_smartbox_port_breaker(
    pasd_bus_device: tango.DeviceProxy,
    smartbox_simulator: SmartboxSimulator,
    smartbox_id: int,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test the Tango device can be used to reset a smartbox port's breaker.

    :param pasd_bus_device: a proxy to the PaSD bus device under test.
    :param smartbox_simulator: the smartbox simulator under test.
    :param smartbox_id: id of the smartbox being addressed.
    :param change_event_callbacks: dictionary of mock change event
        callbacks with asynchrony support
    """
    smartbox_ports_connected = smartbox_simulator.ports_connected
    connected_smartbox_port = smartbox_ports_connected.index(True) + 1

    assert smartbox_simulator.initialize()
    assert smartbox_simulator.turn_port_on(connected_smartbox_port)
    assert smartbox_simulator.simulate_port_over_current(connected_smartbox_port)
    smartbox_port_breakers_tripped = smartbox_simulator.port_breakers_tripped
    assert smartbox_port_breakers_tripped[connected_smartbox_port - 1]
    # All of the above just to set up the simulator
    # so that one of its port breakers has tripped

    assert pasd_bus_device.adminMode == AdminMode.OFFLINE

    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)

    pasd_bus_device.subscribe_event(
        f"smartbox{smartbox_id}PortBreakersTripped",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks[f"smartbox{smartbox_id}PortBreakersTripped"],
    )
    change_event_callbacks.assert_change_event(
        f"smartbox{smartbox_id}PortBreakersTripped", None
    )

    pasd_bus_device.adminMode = AdminMode.ONLINE  # type: ignore[assignment]

    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)

    change_event_callbacks.assert_change_event(
        f"smartbox{smartbox_id}PortBreakersTripped",
        smartbox_port_breakers_tripped,
    )

    json_argument = json.dumps(
        {
            "smartbox_number": smartbox_id,
            "port_number": connected_smartbox_port,
        }
    )
    print("Reset breaker command sending")
    pasd_bus_device.ResetSmartboxPortBreaker(json_argument)
    print("Reset breaker command sent")
    smartbox_port_breakers_tripped[connected_smartbox_port - 1] = False
    change_event_callbacks.assert_change_event(
        f"smartbox{smartbox_id}PortBreakersTripped",
        smartbox_port_breakers_tripped,
    )


def test_smartbox_led_pattern(
    pasd_bus_device: tango.DeviceProxy,
    smartbox_id: int,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test the Tango device can be used to set a smartbox's LED pattern.

    :param pasd_bus_device: a proxy to the PaSD bus device under test.
    :param smartbox_id: id of the smartbox being addressed.
    :param change_event_callbacks: dictionary of mock change event
        callbacks with asynchrony support
    """
    assert pasd_bus_device.adminMode == AdminMode.OFFLINE

    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)

    pasd_bus_device.subscribe_event(
        f"smartbox{smartbox_id}LedPattern",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks[f"smartbox{smartbox_id}LedPattern"],
    )
    change_event_callbacks.assert_change_event(f"smartbox{smartbox_id}LedPattern", None)

    pasd_bus_device.adminMode = AdminMode.ONLINE  # type: ignore[assignment]

    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)
    change_event_callbacks.assert_change_event(
        f"smartbox{smartbox_id}LedPattern", "service: OFF, status: YELLOWFAST"
    )

    # Check for validation error
    json_argument = json.dumps({"smartbox_number": smartbox_id, "pattern": "SERVICE"})
    with pytest.raises(tango.DevFailed) as exception:
        pasd_bus_device.SetSmartboxLedPattern(json_argument)
    assert "ValidateJSONArgsError" in str(exception.value)

    # Set correct values
    json_argument = json.dumps({"smartbox_number": smartbox_id, "pattern": "FAST"})
    pasd_bus_device.SetSmartboxLedPattern(json_argument)
    change_event_callbacks.assert_change_event(
        f"smartbox{smartbox_id}LedPattern", "service: FAST, status: YELLOWFAST"
    )


def test_smartbox_low_pass_filters(
    pasd_bus_device: tango.DeviceProxy,
    smartbox_id: int,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test the Tango device can be used to set a smartbox's LED pattern.

    :param pasd_bus_device: a proxy to the PaSD bus device under test.
    :param smartbox_id: id of the smartbox being addressed.
    :param change_event_callbacks: dictionary of mock change event
        callbacks with asynchrony support
    """
    pasd_bus_device.simulationMode = SimulationMode.FALSE
    assert pasd_bus_device.adminMode == AdminMode.OFFLINE
    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)
    pasd_bus_device.adminMode = AdminMode.ONLINE
    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)

    # Check for validation errors
    json_argument = json.dumps({"smartbox_number": smartbox_id, "cutoff": 0.09})
    with pytest.raises(tango.DevFailed) as exception:
        pasd_bus_device.SetSmartboxLowPassFilters(json_argument)
    assert "ValidateJSONArgsError" in str(exception.value)
    json_argument = json.dumps({"smartbox_number": smartbox_id, "cutoff": 1000.1})
    with pytest.raises(tango.DevFailed) as exception:
        pasd_bus_device.SetSmartboxLowPassFilters(json_argument)
    assert "ValidateJSONArgsError" in str(exception.value)

    # Set correct values
    json_argument = json.dumps({"smartbox_number": smartbox_id, "cutoff": 10.0})
    pasd_bus_device.SetSmartboxLowPassFilters(json_argument)
    json_argument = json.dumps(
        {"smartbox_number": smartbox_id, "cutoff": 10.0, "extra_sensors": True}
    )
    pasd_bus_device.SetSmartboxLowPassFilters(json_argument)


def test_set_fndh_thresholds(
    pasd_bus_device: tango.DeviceProxy,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test the Tango device can be used to set an FNDH's alarm thresholds.

    :param pasd_bus_device: a proxy to the PaSD bus device under test.
    :param change_event_callbacks: dictionary of mock change event
        callbacks with asynchrony support
    """
    assert pasd_bus_device.adminMode == AdminMode.OFFLINE

    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)

    pasd_bus_device.subscribe_event(
        "fndhOutsideTemperatureThresholds",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["fndhOutsideTemperatureThresholds"],
    )
    change_event_callbacks.assert_change_event("fndhOutsideTemperatureThresholds", None)

    pasd_bus_device.adminMode = AdminMode.ONLINE  # type: ignore[assignment]

    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)

    pasd_bus_device.fndhOutsideTemperatureThresholds = [80, 70, 40, 30]

    change_event_callbacks.assert_change_event(
        "fndhOutsideTemperatureThresholds", [80, 70, 40, 30]
    )


def test_set_smartbox_thresholds(
    pasd_bus_device: tango.DeviceProxy,
    smartbox_id: int,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test the Tango device can be used to set a smartbox's alarm thresholds.

    :param pasd_bus_device: a proxy to the PaSD bus device under test.
    :param smartbox_id: id of the smartbox being addressed.
    :param change_event_callbacks: dictionary of mock change event
        callbacks with asynchrony support
    """
    assert pasd_bus_device.adminMode == AdminMode.OFFLINE

    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)

    pasd_bus_device.subscribe_event(
        f"smartbox{smartbox_id}PcbTemperatureThresholds",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks[f"smartbox{smartbox_id}PcbTemperatureThresholds"],
    )
    change_event_callbacks.assert_change_event(
        f"smartbox{smartbox_id}PcbTemperatureThresholds", None
    )

    pasd_bus_device.adminMode = AdminMode.ONLINE  # type: ignore[assignment]

    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)

    setattr(
        pasd_bus_device,
        f"smartbox{smartbox_id}PcbTemperatureThresholds",
        [55, 50, 20, 0],
    )

    change_event_callbacks.assert_change_event(
        f"smartbox{smartbox_id}PcbTemperatureThresholds", [55, 50, 20, 0]
    )


def test_set_thresholds_on_initialise(
    pasd_bus_device: tango.DeviceProxy,
    smartbox_id: int,
    fndh_simulator: FndhSimulator,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test the threshold overrides are set when a smartbox is initialised.

    :param pasd_bus_device: a proxy to the PaSD bus device under test.
    :param smartbox_id: id of the smartbox being addressed.
    :param fndh_simulator: the fndh simulator under test
    :param change_event_callbacks: dictionary of mock change event
        callbacks with asynchrony support
    """
    assert pasd_bus_device.adminMode == AdminMode.OFFLINE

    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)

    pasd_bus_device.subscribe_event(
        "fndhPortsPowerSensed",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["fndhPortsPowerSensed"],
    )
    change_event_callbacks.assert_change_event("fndhPortsPowerSensed", None)

    pasd_bus_device.subscribe_event(
        f"smartbox{smartbox_id}FemCurrentTripThresholds",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks[f"smartbox{smartbox_id}FemCurrentTripThresholds"],
    )
    change_event_callbacks.assert_change_event(
        f"smartbox{smartbox_id}FemCurrentTripThresholds", None
    )

    pasd_bus_device.subscribe_event(
        f"smartbox{smartbox_id}InputVoltageThresholds",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks[f"smartbox{smartbox_id}InputVoltageThresholds"],
    )
    change_event_callbacks.assert_change_event(
        f"smartbox{smartbox_id}InputVoltageThresholds", None
    )

    pasd_bus_device.adminMode = AdminMode.ONLINE  # type: ignore[assignment]

    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)

    # Make sure the default simulated value is different from the
    # test harness device configuration
    assert (
        SmartboxSimulator.DEFAULT_PORT_CURRENT_THRESHOLD != FEM_CURRENT_TRIP_THRESHOLD
    )
    assert (
        SmartboxSimulator.DEFAULT_INPUT_VOLTAGE_THRESHOLDS != INPUT_VOLTAGE_THRESHOLDS
    )

    # Set different values for the threshold overrides
    # and make sure they have been written
    setattr(
        pasd_bus_device,
        f"smartbox{smartbox_id}FemCurrentTripThresholds",
        [15] * PasdData.NUMBER_OF_SMARTBOX_PORTS,
    )

    change_event_callbacks.assert_change_event(
        f"smartbox{smartbox_id}FemCurrentTripThresholds",
        [15] * PasdData.NUMBER_OF_SMARTBOX_PORTS,
        lookahead=5,
        consume_nonmatches=True,
    )

    setattr(
        pasd_bus_device,
        f"smartbox{smartbox_id}InputVoltageThresholds",
        [60, 50, 40, 30],
    )

    change_event_callbacks.assert_change_event(
        f"smartbox{smartbox_id}InputVoltageThresholds",
        [60, 50, 40, 30],
        lookahead=5,
        consume_nonmatches=True,
    )

    # Switch the smartbox off
    pasd_bus_device.InitializeFndh()
    change_event_callbacks.assert_change_event(
        "fndhPortsPowerSensed",
        fndh_simulator.ports_power_sensed,
        lookahead=5,
        consume_nonmatches=True,
    )
    port_powers = [False] + [None] * (len(fndh_simulator.ports_power_sensed) - 1)
    expected_fndh_ports_power_sensed = list(fndh_simulator.ports_power_sensed)
    expected_fndh_ports_power_sensed[0] = False
    json_arg = {
        "port_powers": port_powers,
        "stay_on_when_offline": False,
    }
    pasd_bus_device.SetFndhPortPowers(json.dumps(json_arg))
    change_event_callbacks.assert_change_event(
        "fndhPortsPowerSensed", expected_fndh_ports_power_sensed, lookahead=3
    )

    # Switch the smartbox on again
    port_powers[0] = True
    expected_fndh_ports_power_sensed[0] = True
    json_arg = {
        "port_powers": port_powers,
        "stay_on_when_offline": False,
    }
    pasd_bus_device.SetFndhPortPowers(json.dumps(json_arg))
    change_event_callbacks.assert_change_event(
        "fndhPortsPowerSensed", expected_fndh_ports_power_sensed, lookahead=3
    )

    pasd_bus_device.InitializeSmartbox(smartbox_id)

    # The thresholds configured as device properties
    # should have been automatically written to the smartbox
    change_event_callbacks.assert_change_event(
        f"smartbox{smartbox_id}FemCurrentTripThresholds",
        [496] * PasdData.NUMBER_OF_SMARTBOX_PORTS,
        lookahead=3,
    )
    change_event_callbacks.assert_change_event(
        f"smartbox{smartbox_id}InputVoltageThresholds",
        INPUT_VOLTAGE_THRESHOLDS,
        lookahead=3,
    )


# pylint: disable=too-many-locals, too-many-statements
def test_only_poll_on_smartboxes(
    pasd_bus_device_using_smartbox_ids: tango.DeviceProxy,
    smartbox_ids: list[int],
    smartbox_simulator: SmartboxSimulator,
    change_event_callbacks_multiple_smartboxes: MockTangoEventCallbackGroup,
) -> None:
    """
    Test that only smartboxes for powered ports are polled.

    NB: This only applies when the device property SmartboxIDs
    has been set.

    :param pasd_bus_device_using_smartbox_ids: a proxy to the
        PaSD bus device under test.
    :param smartbox_ids: the SmartboxIDs property set on the PaSD bus device.
    :param smartbox_simulator: the Smartbox simulator under test.
    :param change_event_callbacks_multiple_smartboxes: dictionary of mock
        change event callbacks with asynchrony support
    """
    # Rename fixtures for readability
    pasd_bus_device = pasd_bus_device_using_smartbox_ids
    change_event_callbacks = change_event_callbacks_multiple_smartboxes

    # Record the current uptime to compare against later
    starting_uptime = PasdConversionUtility.convert_uptime(smartbox_simulator.uptime)[0]

    assert pasd_bus_device.adminMode == AdminMode.OFFLINE

    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)

    pasd_bus_device.subscribe_event(
        "fndhPortsPowerSensed",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["fndhPortsPowerSensed"],
    )
    change_event_callbacks["fndhPortsPowerSensed"].assert_change_event(None)

    # This is a bit of a cheat.
    # It's an implementation-dependent detail that
    # this is one of the last attributes to be read from the simulator.
    # We subscribe events on this attribute because we know that
    # once we have an updated value for this attribute,
    # we have an updated value for all of them.
    last_smartbox_id = max(smartbox_ids)
    pasd_bus_device.subscribe_event(
        f"smartbox{last_smartbox_id}AlarmFlags",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks[f"smartbox{last_smartbox_id}AlarmFlags"],
    )
    change_event_callbacks[f"smartbox{last_smartbox_id}AlarmFlags"].assert_change_event(
        None
    )

    pasd_bus_device.adminMode = AdminMode.ONLINE  # type: ignore[assignment]

    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)

    pasd_bus_device.InitializeFndh()
    change_event_callbacks["fndhPortsPowerSensed"].assert_change_event(Anything)

    # Turn on all the attached smartboxes except one (not the last one as we're using
    # that to detect when polling has finished)
    desired_port_powers: list[bool] = [smartbox_id != 0 for smartbox_id in smartbox_ids]
    isolated_sb_index, isolated_sb_id = random.choice(
        [
            (i, smartbox_id)
            for i, smartbox_id in enumerate(smartbox_ids)
            if smartbox_id not in (0, last_smartbox_id)
        ]
    )
    pasd_bus_device.subscribe_event(
        f"smartbox{isolated_sb_id}Uptime",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks[f"smartbox{isolated_sb_id}Uptime"],
    )
    change_event_callbacks[f"smartbox{isolated_sb_id}Uptime"].assert_change_event(None)
    desired_port_powers[isolated_sb_index] = False

    port_powers = list(pasd_bus_device.fndhportspowersensed)
    json_arg = {
        "port_powers": desired_port_powers,
        "stay_on_when_offline": False,
    }
    pasd_bus_device.SetFndhPortPowers(json.dumps(json_arg))
    for j, desired in enumerate(desired_port_powers):
        if desired is not None:
            port_powers[j] = desired
            change_event_callbacks["fndhPortsPowerSensed"].assert_change_event(
                port_powers
            )

    # Wait for the last smartbox's attributes to be updated
    change_event_callbacks[f"smartbox{last_smartbox_id}AlarmFlags"].assert_against_call(
        lookahead=5
    )

    # Check that attributes for only powered on smartboxes
    # have been updated
    expected_firmware_version = PasdConversionUtility.convert_firmware_version(
        [SmartboxSimulator.DEFAULT_FIRMWARE_VERSION]
    )[0]
    expected_input_voltage = PasdConversionUtility.scale_volts(
        [SmartboxSimulator.DEFAULT_INPUT_VOLTAGE]
    )[0]
    for smartbox_id in smartbox_ids:
        if smartbox_id not in [0, isolated_sb_id]:
            assert (
                getattr(pasd_bus_device, f"smartbox{smartbox_id}FirmwareVersion")
                == expected_firmware_version
            )
            assert (
                getattr(pasd_bus_device, f"smartbox{smartbox_id}InputVoltage")
                == expected_input_voltage
            )
            uptime = getattr(pasd_bus_device, f"smartbox{smartbox_id}Uptime")
            assert uptime > starting_uptime
        elif smartbox_id == isolated_sb_id:
            with pytest.raises(tango.DevFailed):
                getattr(pasd_bus_device, f"smartbox{smartbox_id}FirmwareVersion")
            with pytest.raises(tango.DevFailed):
                getattr(pasd_bus_device, f"smartbox{smartbox_id}InputVoltage")
            with pytest.raises(tango.DevFailed):
                getattr(pasd_bus_device, f"smartbox{smartbox_id}Uptime")
            change_event_callbacks[
                f"smartbox{isolated_sb_id}Uptime"
            ].assert_not_called()

    # Turn on the remaining smartbox and check its Uptime attribute is updated
    desired_port_powers[isolated_sb_index] = True
    json_arg = {
        "port_powers": desired_port_powers,
        "stay_on_when_offline": False,
    }
    pasd_bus_device.SetFndhPortPowers(json.dumps(json_arg))
    change_event_callbacks["fndhPortsPowerSensed"].assert_change_event(
        desired_port_powers, lookahead=30
    )
    change_event_callbacks[f"smartbox{isolated_sb_id}Uptime"].assert_against_call(
        lookahead=5
    )
    uptime = getattr(pasd_bus_device, f"smartbox{isolated_sb_id}Uptime")
    assert uptime > starting_uptime

    # Turn the smartbox back off and check its attributes are marked invalid.
    desired_port_powers[isolated_sb_index] = False
    json_arg = {
        "port_powers": desired_port_powers,
        "stay_on_when_offline": False,
    }
    pasd_bus_device.SetFndhPortPowers(json.dumps(json_arg))
    change_event_callbacks["fndhPortsPowerSensed"].assert_change_event(
        desired_port_powers, lookahead=30
    )

    change_event_callbacks[f"smartbox{isolated_sb_id}Uptime"].assert_against_call(
        attribute_quality=tango.AttrQuality.ATTR_INVALID, lookahead=5
    )

    for attribute_name in ["FirmwareVersion", "InputVoltage", "Uptime"]:
        reading = pasd_bus_device.read_attribute(
            f"smartbox{isolated_sb_id}{attribute_name}"
        )
        assert reading.quality == tango.AttrQuality.ATTR_INVALID


def test_fndh_fault_recorded(
    pasd_bus_device: tango.DeviceProxy,
    fndh_simulator: FndhSimulator,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test that a simulated FNDH fault is recorded in the poll failure tracker.

    Simulating a fault on an FNDH results in a Modbus I/O Exception.
    MccsPasdBus responds by incrementing the failed poll counter.

    :param pasd_bus_device: Fixture that provides a pasdBus.
    :param fndh_simulator: The FNDH simulator under test.
    :param change_event_callbacks: A dictionary of mock change event callbacks
        with support for asynchrony.
    """
    pasd_bus_device.subscribe_event(
        "fndhFailedPollCount",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["fndhFailedPollCount"],
    )
    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)
    pasd_bus_device.adminMode = AdminMode.ONLINE  # type: ignore[assignment]

    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)
    change_event_callbacks["fndhFailedPollCount"].assert_change_event(0)

    fndh_simulator.simulate_fault(True)

    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)

    change_event_callbacks["fndhFailedPollCount"].assert_change_event(
        Anything, lookahead=15
    )
    failed_polls = pasd_bus_device.read_attribute("fndhFailedPollCount").value
    assert failed_polls > 0

    fndh_simulator.simulate_fault(False)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)


def test_smartbox_fault_recorded(
    pasd_bus_device: tango.DeviceProxy,
    smartbox_simulator: SmartboxSimulator,
    smartbox_id: int,
    change_event_callbacks: MockTangoEventCallbackGroup,
) -> None:
    """
    Test that a simulated smartbox fault is recorded in the poll failure tracker.

    Simulating a fault on an smartbox results in a GATEWAY_NO_RESPONSE.
    MccsPasdBus responds by incrementing the failed poll counter.

    :param pasd_bus_device: Fixture that provides a pasdBus.
    :param smartbox_simulator: The Smartbox simulator under test.
    :param smartbox_id: The id of the Smartbox under test.
    :param change_event_callbacks: A dictionary of mock change event callbacks
        with support for asynchrony.
    """
    pasd_bus_device.subscribe_event(
        "smartboxFailedPollCount",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["smartboxFailedPollCount"],
    )
    pasd_bus_device.subscribe_event(
        "state",
        tango.EventType.CHANGE_EVENT,
        change_event_callbacks["state"],
    )
    change_event_callbacks["state"].assert_change_event(tango.DevState.DISABLE)
    pasd_bus_device.adminMode = AdminMode.ONLINE  # type: ignore[assignment]

    change_event_callbacks["state"].assert_change_event(tango.DevState.UNKNOWN)
    change_event_callbacks["state"].assert_change_event(tango.DevState.ON)
    change_event_callbacks["smartboxFailedPollCount"].assert_change_event(
        [0] * PasdData.MAX_NUMBER_OF_SMARTBOXES_PER_STATION
    )

    smartbox_simulator.simulate_fault(True)

    # PasdBus state doesn't change for a GATEWAY_NO_RESPONSE as this
    # means that communications is established to the gateway
    change_event_callbacks["state"].assert_not_called()

    change_event_callbacks["smartboxFailedPollCount"].assert_change_event(
        Anything, lookahead=15
    )
    failed_polls = pasd_bus_device.read_attribute("smartboxFailedPollCount").value
    faulted_smartbox_index = smartbox_id - 1
    assert failed_polls[faulted_smartbox_index] > 0
    assert all(
        count == 0
        for i, count in enumerate(failed_polls)
        if i != faulted_smartbox_index
    )
