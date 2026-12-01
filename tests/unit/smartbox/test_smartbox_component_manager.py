# -*- coding: utf-8 -*-
#
# This file is part of the SKA Low MCCS project
#
#
# Distributed under the terms of the BSD 3-clause new license.
# See LICENSE for more info.
"""This module contains the tests of the SmartBox component manager."""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import unittest.mock
from datetime import datetime, timezone
from typing import Any, Iterator

import pytest
import tango
from ska_control_model import CommunicationStatus, PowerState, ResultCode, TaskStatus
from ska_tango_testing.mock import MockCallableGroup
from ska_tango_testing.mock.placeholders import Anything

from ska_low_mccs_pasd import PasdData
from ska_low_mccs_pasd.smart_box import SmartBoxComponentManager, _PasdBusProxy
from tests.conftest import assert_no_event_within
from tests.harness import (
    PasdTangoTestHarness,
    PasdTangoTestHarnessContext,
    get_pasd_bus_name,
)

# pylint: disable=too-many-lines

SMARTBOX_PORTS = 12


@pytest.fixture(name="test_context")
def test_context_fixture(
    mock_pasdbus: unittest.mock.Mock, station_label: str
) -> Iterator[PasdTangoTestHarnessContext]:
    """
    Create a test context containing mock PaSD bus and FNDH devices.

    :param mock_pasdbus: A mock PaSD bus device.
    :param station_label: The label of the station under test.

    :yield: the test context
    """
    harness = PasdTangoTestHarness(station_label=station_label)
    harness.set_mock_pasd_bus_device(mock_pasdbus)
    with harness as context:
        yield context


class TestPasdBusProxy:
    """Tests of the PaSD bus proxy used by the smartbox component manager."""

    # pylint: disable=too-many-arguments, too-many-positional-arguments
    @pytest.fixture(name="pasd_bus_proxy")
    def pasd_bus_proxy_fixture(
        self: TestPasdBusProxy,
        test_context: str,
        smartbox_number: int,
        fndh_port: int,
        logger: logging.Logger,
        mock_callbacks: MockCallableGroup,
        station_label: str,
    ) -> _PasdBusProxy:
        """
        Return the PaSD bus proxy used by the smartbox component manager.

        :param test_context: a test context containing the Tango devices.
        :param smartbox_number: number of the smartbox under test.
        :param fndh_port: the fndh port this smartbox is attached to.
        :param logger: a logger for the PaSD bus proxy to use
        :param mock_callbacks: A group of callables.
        :param station_label: The label of the station under test.

        :return: a proxy to the PaSD bus device.
        """
        return _PasdBusProxy(
            get_pasd_bus_name(station_label=station_label),
            smartbox_number,
            logger,
            mock_callbacks["communication_state"],
            mock_callbacks["component_state"],
            mock_callbacks["smartbox_power_state"],
            mock_callbacks["attribute_update"],
        )

    def test_pasd_proxy_communication(
        self: TestPasdBusProxy,
        pasd_bus_proxy: _PasdBusProxy,
        mock_callbacks: MockCallableGroup,
    ) -> None:
        """
        Test the PaSD bus proxy used by the smartbox component manager.

        :param pasd_bus_proxy: A proxy to the pasd_bus device.
        :param mock_callbacks: A group of callables.
        """
        assert pasd_bus_proxy.communication_state == CommunicationStatus.DISABLED
        pasd_bus_proxy.start_communicating()
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.NOT_ESTABLISHED
        )
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.ESTABLISHED
        )

        pasd_bus_proxy.stop_communicating()
        mock_callbacks["communication_state"].assert_call(CommunicationStatus.DISABLED)

    def test_attribute_change_events(
        self: TestPasdBusProxy,
        pasd_bus_proxy: _PasdBusProxy,
        smartbox_number: int,
        mock_callbacks: MockCallableGroup,
    ) -> None:
        """
        Test the attribute change event callback produces correct attribute names.

        :param pasd_bus_proxy: A proxy to the pasd_bus device.
        :param smartbox_number: number of the smartbox under test.
        :param mock_callbacks: A group of callables.
        """
        assert pasd_bus_proxy.communication_state == CommunicationStatus.DISABLED
        pasd_bus_proxy.start_communicating()
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.NOT_ESTABLISHED
        )
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.ESTABLISHED
        )

        # Choose an example attribute to send event for
        attribute = f"smartbox{smartbox_number}PcbTemperature"
        smartbox_attribute = "PcbTemperature".lower()

        # Pretend to receive a change event
        pasd_bus_proxy._on_attribute_change(
            attr_name=attribute,
            attr_value=50,
            attr_quality=tango.AttrQuality.ATTR_VALID,
        )
        mock_callbacks["attribute_update"].assert_call(
            smartbox_attribute,
            50,
            pytest.approx(datetime.now(timezone.utc).timestamp()),
            tango.AttrQuality.ATTR_VALID,
        )

    def test_invalid_attribute_change_events(
        self: TestPasdBusProxy,
        pasd_bus_proxy: _PasdBusProxy,
        smartbox_number: int,
        mock_callbacks: MockCallableGroup,
    ) -> None:
        """
        Test the callback produces INVALID attributes when device is unavailable.

        :param pasd_bus_proxy: A proxy to the pasd_bus device.
        :param smartbox_number: number of the smartbox under test.
        :param mock_callbacks: A group of callables.
        """
        assert pasd_bus_proxy.communication_state == CommunicationStatus.DISABLED
        pasd_bus_proxy.start_communicating()
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.NOT_ESTABLISHED
        )
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.ESTABLISHED
        )

        # Choose an example attribute to send event for
        attribute = f"smartbox{smartbox_number}PcbTemperature"
        smartbox_attribute = "PcbTemperature".lower()

        # Pretend to receive a change event
        pasd_bus_proxy._on_attribute_change(
            attr_name=attribute,
            attr_value=50,
            attr_quality=tango.AttrQuality.ATTR_INVALID,
        )
        mock_callbacks["attribute_update"].assert_call(
            smartbox_attribute,
            50,
            pytest.approx(datetime.now(timezone.utc).timestamp()),
            tango.AttrQuality.ATTR_INVALID,
        )


class TestSmartBoxComponentManager:
    """Tests for the SmartBox component manager."""

    # pylint: disable=too-many-arguments, too-many-positional-arguments
    @pytest.fixture(name="smartbox_component_manager")
    def smartbox_component_manager_fixture(
        self: TestSmartBoxComponentManager,
        test_context: str,
        logger: logging.Logger,
        smartbox_number: int,
        fndh_port: int,
        mock_callbacks: MockCallableGroup,
        station_label: str,
    ) -> SmartBoxComponentManager:
        """
        Return an SmartBox component manager.

        :param test_context: a test context containing the Tango devices.
        :param logger: a logger for this command to use.
        :param smartbox_number: number of the smartbox under test.
        :param fndh_port: the fndh port this smartbox is attached to.
        :param mock_callbacks: mock callables.
        :param station_label: The label of the station under test.

        :return: an SmartBox component manager.
        """
        component_manager = SmartBoxComponentManager(
            logger,
            mock_callbacks["communication_state"],
            mock_callbacks["component_state"],
            mock_callbacks["attribute_update"],
            smartbox_number,
            f"sb{smartbox_number:02d}",
            SMARTBOX_PORTS,
            get_pasd_bus_name(station_label=station_label),
            [1, 2, 3],
            [
                f"sb{smartbox_number:02d}-01",
                f"sb{smartbox_number:02d}-02",
                f"sb{smartbox_number:02d}-03",
            ],
            fndh_port,
        )
        return component_manager

    def test_communication(
        self: TestSmartBoxComponentManager,
        smartbox_component_manager: SmartBoxComponentManager,
        mock_callbacks: MockCallableGroup,
    ) -> None:
        """
        Test start_communicating and stop_communicating functions.

        Check that the smartbox component manager calls the callbacks
        with the correct values.

        :param smartbox_component_manager: A SmartBox component manager
            with communication established.
        :param mock_callbacks: A group of callables.
        """
        smartbox_component_manager.start_communicating()
        # This will call start_communicating on the proxies.
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.NOT_ESTABLISHED
        )
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.ESTABLISHED
        )
        # check that the communication state goes to DISABLED after stop communication.
        smartbox_component_manager.stop_communicating()
        mock_callbacks["communication_state"].assert_call(CommunicationStatus.DISABLED)
        assert_no_event_within(mock_callbacks["communication_state"])

    def test_wait_for_fndh_port_state_times_out(
        self: TestSmartBoxComponentManager,
        smartbox_component_manager: SmartBoxComponentManager,
        fndh_port: int,
    ) -> None:
        """
        Test that the FNDH port wait loop fails when the timeout is reached.

        :param smartbox_component_manager: A SmartBox component manager.
        :param fndh_port: the fndh port this smartbox is attached to.
        """
        results: list[tuple[ResultCode, float, str]] = []

        def _wait() -> None:
            results.append(
                smartbox_component_manager._wait_for_fndh_port_state(
                    PowerState.ON,
                    fndh_port,
                    timeout=1.0,
                    task_abort_event=threading.Event(),
                )
            )

        wait_thread = threading.Thread(target=_wait, daemon=True)
        wait_thread.start()
        wait_thread.join(timeout=5)

        assert not wait_thread.is_alive()
        result, time_left, msg = results[0]
        assert result == ResultCode.FAILED
        assert time_left == 0
        assert "Timeout reached" in msg

    def test_wait_for_smartbox_ports_state_times_out(
        self: TestSmartBoxComponentManager,
        smartbox_component_manager: SmartBoxComponentManager,
    ) -> None:
        """
        Test that the smartbox ports wait loop fails when the timeout is reached.

        :param smartbox_component_manager: A SmartBox component manager.
        """
        desired_port_powers = [True] * SMARTBOX_PORTS

        results: list[tuple[ResultCode, float, str]] = []

        def _wait() -> None:
            results.append(
                smartbox_component_manager._wait_for_smartbox_ports_state(
                    desired_port_powers,
                    timeout=1.0,
                    task_abort_event=threading.Event(),
                )
            )

        wait_thread = threading.Thread(target=_wait, daemon=True)
        wait_thread.start()
        wait_thread.join(timeout=5)

        assert not wait_thread.is_alive()
        result, time_left, msg = results[0]
        assert result == ResultCode.FAILED
        assert time_left == 0
        assert "Timeout reached" in msg

    def test_component_state(
        self: TestSmartBoxComponentManager,
        smartbox_component_manager: SmartBoxComponentManager,
        mock_callbacks: MockCallableGroup,
        mock_pasdbus: unittest.mock.Mock,
    ) -> None:
        """
        Test the state change callbacks upon start_communicating.

        :param smartbox_component_manager: A SmartBox component manager
            with communication established.
        :param mock_callbacks: A group of callables.
        :param mock_pasdbus: the mock PaSD bus that is set in the test harness
        """
        mock_setup = [False] * 28
        mock_pasdbus.configure_mock(fndhPortsPowerSensed=mock_setup)
        smartbox_component_manager.start_communicating()
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.NOT_ESTABLISHED
        )
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.ESTABLISHED
        )

        mock_callbacks["component_state"].assert_call(power=PowerState.UNKNOWN)
        mock_callbacks["component_state"].assert_call(power=PowerState.OFF)

        smartbox_component_manager._on_smartbox_ports_power_changed(
            "portspowersensed",
            [False] * PasdData.NUMBER_OF_SMARTBOX_PORTS,
            tango.AttrQuality.ATTR_VALID,
        )

        smartbox_component_manager._on_fndh_ports_power_changed(
            "fndhportspowersensed",
            [True] * PasdData.NUMBER_OF_FNDH_PORTS,
            tango.AttrQuality.ATTR_VALID,
        )
        mock_callbacks["component_state"].assert_call(
            power=PowerState.STANDBY,
            lookahead=2,
            consume_nonmatches=True,
        )
        smartbox_component_manager._on_smartbox_ports_power_changed(
            "portspowersensed",
            [True] * PasdData.NUMBER_OF_SMARTBOX_PORTS,
            tango.AttrQuality.ATTR_VALID,
        )
        mock_callbacks["component_state"].assert_call(
            power=PowerState.ON,
            lookahead=2,
            consume_nonmatches=True,
        )

    @pytest.mark.parametrize(
        (
            "component_manager_command",
            "expected_manager_result",
            "command_tracked_response",
        ),
        [
            (
                "do_on",
                None,
                (
                    TaskStatus.COMPLETED,
                    (
                        ResultCode.OK,
                        r"Power on smartbox {fndh_port} command OK: "
                        r"Smartbox ports successfully changed state "
                        r"after \d+ seconds",
                    ),
                ),
            ),
            (
                "do_off",
                None,
                (
                    TaskStatus.COMPLETED,
                    (
                        ResultCode.OK,
                        r"Power off smartbox {fndh_port} OK: "
                        r"FNDH port power successfully changed"
                        r"( in \d+ seconds)?",
                    ),
                ),
            ),
        ],
    )
    # pylint: disable=too-many-arguments, too-many-positional-arguments
    def test_on_off(
        self: TestSmartBoxComponentManager,
        smartbox_component_manager: SmartBoxComponentManager,
        component_manager_command: Any,
        expected_manager_result: Any,
        command_tracked_response: Any,
        fndh_port: int,
        mock_callbacks: MockCallableGroup,
        mock_pasdbus: unittest.mock.Mock,
    ) -> None:
        """
        Test the SmartBox On/Off Commands.

        :param smartbox_component_manager: A SmartBox component manager
            with communication established.
        :param component_manager_command: command to issue to the component manager
        :param expected_manager_result: expected response from the call
        :param command_tracked_response: The result of the command.
        :param fndh_port: the fndh port the smartbox is attached to.
        :param mock_callbacks: the mock_callbacks.
        :param mock_pasdbus: the mock PaSD bus that is set in the test harness
        """
        # make all other ports the opposite.
        mock_setup = [component_manager_command == "do_on"] * 28
        mock_setup[fndh_port - 1] = not mock_setup[fndh_port - 1]
        mock_pasdbus.configure_mock(fndhPortsPowerSensed=mock_setup)
        smartbox_component_manager.start_communicating()
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.NOT_ESTABLISHED
        )
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.ESTABLISHED
        )
        smartbox_component_manager._on_smartbox_ports_power_changed(
            "portspowersensed",
            [component_manager_command != "do_on"] * PasdData.NUMBER_OF_SMARTBOX_PORTS,
            tango.AttrQuality.ATTR_VALID,
        )
        mock_callbacks["component_state"].assert_call(
            power=(
                PowerState.OFF
                if component_manager_command == "do_on"
                else PowerState.ON
            ),
            lookahead=3,
            consume_nonmatches=True,
        )

        # do_on/do_off block waiting for hardware events, so run in a background
        # thread and drive the event simulation from the main thread.
        cmd_thread = threading.Thread(
            target=getattr(smartbox_component_manager, component_manager_command),
            kwargs={"task_callback": mock_callbacks["task"]},
            daemon=True,
        )
        cmd_thread.start()

        mock_callbacks["task"].assert_call(status=TaskStatus.IN_PROGRESS)

        # Once the command has started, smartbox waits for fndh ports to change state.
        # Let's pretend that happened.
        smartbox_component_manager._on_fndh_ports_power_changed(
            "fndhportspowersensed",
            [component_manager_command == "do_on"] * PasdData.NUMBER_OF_FNDH_PORTS,
            tango.AttrQuality.ATTR_VALID,
        )

        if component_manager_command == "do_on":
            # do_on also waits for smartbox ports to reach the desired state.
            time.sleep(0.1)  # let the thread advance to the smartbox ports wait
            desired_smartbox_powers = [False] * PasdData.NUMBER_OF_SMARTBOX_PORTS
            for port in smartbox_component_manager._ports_with_antennas:
                desired_smartbox_powers[port - 1] = True
            smartbox_component_manager._on_smartbox_ports_power_changed(
                "portspowersensed",
                desired_smartbox_powers,
                tango.AttrQuality.ATTR_VALID,
            )
        call = mock_callbacks["task"].assert_call(
            status=command_tracked_response[0],
            result=(command_tracked_response[1][0], Anything),
        )
        assert re.fullmatch(
            command_tracked_response[1][1].format(fndh_port=fndh_port),
            call["result"][1],
        )
        cmd_thread.join(timeout=10)
        assert not cmd_thread.is_alive()

    @pytest.mark.parametrize(
        ("initial_state"),
        ["on", "off"],
    )
    # pylint: disable=too-many-arguments, too-many-positional-arguments
    def test_standby(
        self: TestSmartBoxComponentManager,
        smartbox_component_manager: SmartBoxComponentManager,
        mock_pasdbus: unittest.mock.Mock,
        fndh_port: int,
        smartbox_number: int,
        mock_callbacks: MockCallableGroup,
        initial_state: str,
    ) -> None:
        """
        Test the SmartBox Standby Command.

        :param smartbox_component_manager: A SmartBox component manager
            with communication established.
        :param mock_pasdbus: the mock PaSD bus that is set in the test harness
        :param fndh_port: the fndh port the smartbox is attached to.
        :param smartbox_number: the number of the smartbox under test.
        :param mock_callbacks: the mock_callbacks.
        :param initial_state: the state before we call Standby().
        """
        # make all other ports the opposite.
        mock_setup = [initial_state == "off"] * 28
        mock_setup[fndh_port - 1] = not mock_setup[fndh_port - 1]
        mock_pasdbus.configure_mock(fndhPortsPowerSensed=mock_setup)
        smartbox_component_manager.start_communicating()
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.NOT_ESTABLISHED
        )
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.ESTABLISHED
        )
        smartbox_component_manager._on_smartbox_ports_power_changed(
            "portspowersensed",
            [initial_state == "on"] * PasdData.NUMBER_OF_SMARTBOX_PORTS,
            tango.AttrQuality.ATTR_VALID,
        )

        mock_callbacks["component_state"].assert_call(
            power=PowerState.ON if initial_state == "on" else PowerState.OFF,
            lookahead=3,
            consume_nonmatches=True,
        )

        # do_standby blocks waiting for hardware events, so run in a background
        # thread and drive the event simulation from the main thread.
        cmd_thread = threading.Thread(
            target=smartbox_component_manager.do_standby,
            kwargs={"task_callback": mock_callbacks["task"]},
            daemon=True,
        )
        cmd_thread.start()

        mock_callbacks["task"].assert_call(status=TaskStatus.IN_PROGRESS)

        # Once the task has started, the smartbox will expect to receive change events
        # on FNDH port powers and its own Smartbox port powers, so we will pretend to
        # receive them.

        # If we start in the OFF state, we expect that the FNDH port will be powered on
        if initial_state == "off":
            fndh_port_powers: list[bool | None] = [None] * PasdData.NUMBER_OF_FNDH_PORTS
            fndh_port_powers[fndh_port - 1] = True
            expected_fndh_powers = json.dumps(
                {
                    "port_powers": fndh_port_powers,
                    "stay_on_when_offline": True,
                }
            )
            mock_pasdbus.SetFndhPortPowers.assert_next_call(expected_fndh_powers)

            # We have checked the PasdBus is sent the correct command, lets now assume
            # it did the correct thing and we get the correct change event.
            smartbox_component_manager._on_fndh_ports_power_changed(
                "fndhportspowersensed",
                [fndh_port_power is not None for fndh_port_power in fndh_port_powers],
                tango.AttrQuality.ATTR_VALID,
            )

        # We expect all smartbox ports to be turned OFF.
        expected_smartbox_powers = json.dumps(
            {
                "port_powers": [False] * PasdData.NUMBER_OF_SMARTBOX_PORTS,
                "stay_on_when_offline": True,
                "smartbox_number": smartbox_number,
            }
        )

        # Let the thread advance to the smartbox ports wait before checking and firing.
        time.sleep(0.1)
        # We have checked the PasdBus is sent the correct command, lets now assume
        # it did the correct thing and we get the correct change event.
        mock_pasdbus.SetSmartboxPortPowers.assert_next_call(expected_smartbox_powers)

        # We've sent the command, lets now pretend it worked and we got a
        # change event from PasdBus.
        smartbox_component_manager._on_smartbox_ports_power_changed(
            "portspowersensed",
            [False] * PasdData.NUMBER_OF_SMARTBOX_PORTS,
            tango.AttrQuality.ATTR_VALID,
        )

        # Now that our ports have all changed to the correct state, the command should
        # now finish.
        call = mock_callbacks["task"].assert_call(
            status=TaskStatus.COMPLETED,
            result=(ResultCode.OK, Anything),
        )
        assert re.fullmatch(
            rf"Power smartbox {fndh_port} to standby OK: "
            r"Smartbox ports successfully changed state after \d+ seconds",
            call["result"][1],
        )
        cmd_thread.join(timeout=10)
        assert not cmd_thread.is_alive()

        # And after all is said and done, the component manager should be in STANDBY.
        assert smartbox_component_manager._power_state == PowerState.STANDBY

    @pytest.mark.parametrize(
        ("masked_antennas", "expected_masked_port_indices"),
        [
            ([], []),
            (["sb01-02"], [1]),
            (["sb01-01", "sb01-03"], [0, 2]),
            (["sb01-01", "sb01-02", "sb01-03"], [0, 1, 2]),
        ],
    )
    def test_masked_antennas_sets_port_mask(
        self: TestSmartBoxComponentManager,
        logger: logging.Logger,
        mock_callbacks: MockCallableGroup,
        masked_antennas: list[str],
        expected_masked_port_indices: list[int],
    ) -> None:
        """
        Test that masked_antennas marks the correct ports as masked.

        Ports with antennas start unmasked; providing a name in masked_antennas
        should flip that port back to masked (True) in _port_mask.

        :param logger: a logger for this command to use.
        :param mock_callbacks: mock callables.
        :param masked_antennas: antenna names to mask.
        :param expected_masked_port_indices: zero-based port indices expected to be
            True.
        """
        ports_with_antennas = [1, 2, 3]
        antenna_names = ["sb01-01", "sb01-02", "sb01-03"]

        cm = SmartBoxComponentManager(
            logger,
            mock_callbacks["communication_state"],
            mock_callbacks["component_state"],
            mock_callbacks["attribute_update"],
            1,
            "sb01",
            SMARTBOX_PORTS,
            "low-mccs/pasdbus/001",
            ports_with_antennas,
            antenna_names,
            1,
            masked_antennas=masked_antennas,
            _pasd_bus_proxy=unittest.mock.Mock(),
        )

        # Ports with antennas that are not masked should be False (unmasked).
        for port_idx in [p - 1 for p in ports_with_antennas]:
            if port_idx in expected_masked_port_indices:
                assert cm._port_mask[port_idx], f"Port {port_idx + 1} should be masked"
            else:
                assert not cm._port_mask[
                    port_idx
                ], f"Port {port_idx + 1} should not be masked"

        # Ports without antennas should always be masked.
        for port_idx in range(SMARTBOX_PORTS):
            if port_idx not in [p - 1 for p in ports_with_antennas]:
                assert cm._port_mask[
                    port_idx
                ], f"Port {port_idx + 1} (no antenna) should always be masked"

    @pytest.mark.parametrize(
        ("initial_masked", "update", "expected_mask_for_ports_1_to_3"),
        [
            pytest.param(
                [],
                {"sb01-01": True},
                [True, False, False],
                id="mask-unmasked-antenna",
            ),
            pytest.param(
                ["sb01-02"],
                {"sb01-02": False},
                [False, False, False],
                id="unmask-masked-antenna",
            ),
            pytest.param(
                ["sb01-03"],
                {"sb01-01": True, "sb01-03": False},
                [True, False, False],
                id="mixed-mask-and-unmask",
            ),
            pytest.param(
                ["sb01-02"],
                {"sb01-01": True},
                [True, True, False],
                id="unspecified-antenna-unchanged",
            ),
        ],
    )
    def test_set_antenna_masking_updates_port_mask(
        self: TestSmartBoxComponentManager,
        logger: logging.Logger,
        mock_callbacks: MockCallableGroup,
        initial_masked: list[str],
        update: dict[str, bool],
        expected_mask_for_ports_1_to_3: list[bool],
    ) -> None:
        """
        Test that set_antenna_masking correctly updates _port_mask.

        :param logger: a logger for this command to use.
        :param mock_callbacks: mock callables.
        :param initial_masked: antenna names initially masked.
        :param update: the masking update to apply.
        :param expected_mask_for_ports_1_to_3: expected mask values for ports 1-3.
        """
        cm = SmartBoxComponentManager(
            logger,
            mock_callbacks["communication_state"],
            mock_callbacks["component_state"],
            mock_callbacks["attribute_update"],
            1,
            "sb01",
            SMARTBOX_PORTS,
            "low-mccs/pasdbus/001",
            [1, 2, 3],
            ["sb01-01", "sb01-02", "sb01-03"],
            1,
            masked_antennas=initial_masked,
            _pasd_bus_proxy=unittest.mock.Mock(),
        )

        cm.set_antenna_masking(update)

        for port_idx, expected in enumerate(expected_mask_for_ports_1_to_3):
            assert cm._port_mask[port_idx] == expected, (
                f"Port {port_idx + 1}: expected masked={expected}, "
                f"got {cm._port_mask[port_idx]}"
            )
        for port_idx in range(3, SMARTBOX_PORTS):
            assert cm._port_mask[
                port_idx
            ], f"Port {port_idx + 1} (no antenna) should remain masked"

    def test_set_antenna_masking_ignores_unknown_antennas(
        self: TestSmartBoxComponentManager,
        logger: logging.Logger,
        mock_callbacks: MockCallableGroup,
    ) -> None:
        """
        Test that set_antenna_masking silently ignores antennas not on this smartbox.

        :param logger: a logger for this command to use.
        :param mock_callbacks: mock callables.
        """
        cm = SmartBoxComponentManager(
            logger,
            mock_callbacks["communication_state"],
            mock_callbacks["component_state"],
            mock_callbacks["attribute_update"],
            1,
            "sb01",
            SMARTBOX_PORTS,
            "low-mccs/pasdbus/001",
            [1, 2, 3],
            ["sb01-01", "sb01-02", "sb01-03"],
            1,
            _pasd_bus_proxy=unittest.mock.Mock(),
        )
        original_mask = list(cm._port_mask)

        cm.set_antenna_masking({"sb99-01": True, "sb99-02": False})

        assert cm._port_mask == original_mask

    @pytest.mark.parametrize(
        (
            "component_manager_command",
            "masked_ports",
            "expected_manager_result",
            "command_tracked_response",
        ),
        [
            (
                "set_port_powers",
                [1, 4, 5],
                ([ResultCode.OK], ["Mock information-only message"]),
                (
                    TaskStatus.COMPLETED,
                    (ResultCode.OK, "Set port powers success"),
                ),
            ),
        ],
    )
    # pylint: disable=too-many-arguments, too-many-positional-arguments
    def test_all_port_commands(
        self: TestSmartBoxComponentManager,
        smartbox_component_manager: SmartBoxComponentManager,
        component_manager_command: Any,
        masked_ports: list,
        expected_manager_result: Any,
        command_tracked_response: Any,
        fndh_port: int,
        mock_callbacks: MockCallableGroup,
    ) -> None:
        """
        Test the SmartBox On/Off Commands.

        :param smartbox_component_manager: A SmartBox component manager
            with communication established.
        :param component_manager_command: command to issue to the component manager
        :param masked_ports: the ports to mask in this test.
        :param expected_manager_result: expected response from the call
        :param command_tracked_response: The result of the command.
        :param fndh_port: the fndh port the smartbox is attached to.
        :param mock_callbacks: the mock_callbacks.
        """
        smartbox_component_manager.start_communicating()
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.NOT_ESTABLISHED
        )
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.ESTABLISHED
        )

        desired_port_powers: list[bool | None]

        desired_port_powers = [True] * SMARTBOX_PORTS
        for masked_port in masked_ports:
            desired_port_powers[masked_port - 1] = None

        json_argument = json.dumps(
            {
                "smartbox_number": smartbox_component_manager._smartbox_nr,
                "port_powers": desired_port_powers,
                "stay_on_when_offline": True,
            }
        )

        assert (
            getattr(smartbox_component_manager, component_manager_command)(
                json_argument,
                task_callback=mock_callbacks["task"],
            )
            == expected_manager_result
        )

        pasd_bus_proxy = smartbox_component_manager._pasd_bus_proxy._proxy
        assert pasd_bus_proxy
        pasd_bus_proxy.SetSmartboxPortPowers.assert_next_call(json_argument)

        mock_callbacks["task"].assert_call(status=TaskStatus.IN_PROGRESS)
        mock_callbacks["task"].assert_call(
            status=command_tracked_response[0],
            result=command_tracked_response[1],
        )

    @pytest.mark.parametrize(
        (
            "component_manager_command",
            "component_manager_command_argument",
            "expected_manager_result",
            "command_tracked_response",
        ),
        [
            (
                "turn_on_port",
                3,
                ([ResultCode.OK], ["Mock information-only message"]),
                (ResultCode.OK, f"Power on port '{3} success'"),
            ),
            (
                "turn_off_port",
                3,
                ([ResultCode.OK], ["Mock information-only message"]),
                (ResultCode.OK, f"Power off port '{3} success'"),
            ),
        ],
    )
    # pylint: disable=too-many-arguments, too-many-positional-arguments
    def test_command(
        self: TestSmartBoxComponentManager,
        smartbox_component_manager: SmartBoxComponentManager,
        component_manager_command: Any,
        component_manager_command_argument: Any,
        expected_manager_result: Any,
        command_tracked_response: Any,
        mock_callbacks: MockCallableGroup,
    ) -> None:
        """
        Test the SmartBox commands.

        :param smartbox_component_manager: A SmartBox component manager
            with communication established.
        :param component_manager_command: command to issue to the component manager
        :param component_manager_command_argument: argument to call on component manager
        :param expected_manager_result: expected response from the call
        :param command_tracked_response: The result of the command.
        :param mock_callbacks: A group of callables.
        """
        smartbox_component_manager.start_communicating()
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.NOT_ESTABLISHED
        )
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.ESTABLISHED
        )

        mock_callbacks["attribute_update"].assert_call(
            "portspowersensed",
            [True] * PasdData.NUMBER_OF_SMARTBOX_PORTS,
            pytest.approx(datetime.now(timezone.utc).timestamp()),
            tango.AttrQuality.ATTR_VALID,
        )

        smartbox_component_manager._on_smartbox_ports_power_changed(
            "portspowersensed",
            [True] * PasdData.NUMBER_OF_SMARTBOX_PORTS,
            tango.AttrQuality.ATTR_VALID,
        )

        # To turn off on a smartbox the smartbox itself must be on and communicating.
        timeout = 10
        start_time = time.time()
        while time.time() < start_time + timeout:
            if smartbox_component_manager._power_state == PowerState.ON:
                break
            time.sleep(0.1)

        assert smartbox_component_manager._power_state == PowerState.ON

        assert (
            getattr(smartbox_component_manager, component_manager_command)(
                component_manager_command_argument,
                mock_callbacks["task"],
            )
            == expected_manager_result
        )
        mock_callbacks["task"].assert_call(status=TaskStatus.IN_PROGRESS)
        mock_callbacks["task"].assert_call(
            status=TaskStatus.COMPLETED, result=command_tracked_response
        )

    @pytest.mark.parametrize(
        (
            "component_manager_command",
            "component_manager_command_argument",
            "pasd_proxy_command",
            "expected_manager_result",
            "command_tracked_response",
        ),
        [
            (
                "turn_on_port",
                3,
                "SetSmartboxPortPowers",
                (ResultCode.FAILED, "0"),
                (ResultCode.FAILED, f"Power on port '{3} failed'"),
            ),
            (
                "turn_off_port",
                3,
                "SetSmartboxPortPowers",
                (ResultCode.FAILED, "0"),
                (ResultCode.FAILED, f"Power off port '{3} failed'"),
            ),
        ],
    )
    # pylint: disable=too-many-arguments, too-many-positional-arguments
    def test_command_fail(
        self: TestSmartBoxComponentManager,
        smartbox_component_manager: SmartBoxComponentManager,
        mock_pasdbus: unittest.mock.Mock,
        component_manager_command: Any,
        component_manager_command_argument: Any,
        pasd_proxy_command: Any,
        expected_manager_result: Any,
        command_tracked_response: Any,
        mock_callbacks: MockCallableGroup,
    ) -> None:
        """
        Test how the SmartBoxComponentManager object handles a failed command.

        :param smartbox_component_manager: A SmartBox component manager with
            communication established.
        :param mock_pasdbus: the mock PaSD bus that is set in the test harness
        :param component_manager_command: command to issue to the component manager
        :param pasd_proxy_command: component to mock on proxy
        :param component_manager_command_argument: argument to call on component manager
        :param expected_manager_result: expected response from the call
        :param command_tracked_response: The result of the command.
        :param mock_callbacks: the mock_callbacks.
        """
        smartbox_component_manager.start_communicating()
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.NOT_ESTABLISHED
        )
        mock_callbacks["communication_state"].assert_call(
            CommunicationStatus.ESTABLISHED
        )

        mock_callbacks["attribute_update"].assert_call(
            "portspowersensed",
            [True] * PasdData.NUMBER_OF_SMARTBOX_PORTS,
            pytest.approx(datetime.now(timezone.utc).timestamp()),
            tango.AttrQuality.ATTR_VALID,
        )

        smartbox_component_manager._on_smartbox_ports_power_changed(
            "portspowersensed",
            [True] * PasdData.NUMBER_OF_SMARTBOX_PORTS,
            tango.AttrQuality.ATTR_VALID,
        )

        # To turn off on a smartbox the smartbox itself must be on and communicating.
        timeout = 10
        start_time = time.time()
        while time.time() < start_time + timeout:
            if smartbox_component_manager._power_state == PowerState.ON:
                break
            time.sleep(0.1)

        assert smartbox_component_manager._power_state == PowerState.ON

        # setup to raise exception.
        mock_response = unittest.mock.MagicMock(
            side_effect=Exception("Mocked exception")
        )
        setattr(mock_pasdbus, pasd_proxy_command, mock_response)

        # check component manager can issue a command and it returns failed command.
        assert (
            getattr(smartbox_component_manager, component_manager_command)(
                component_manager_command_argument, mock_callbacks["task"]
            )
            == expected_manager_result
        )

        mock_callbacks["task"].assert_call(status=TaskStatus.IN_PROGRESS)
        mock_callbacks["task"].assert_call(
            status=TaskStatus.FAILED, result=command_tracked_response
        )
