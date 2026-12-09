#  -*- coding: utf-8 -*
#
# This file is part of the SKA Low MCCS project
#
#
# Distributed under the terms of the BSD 3-clause new license.
# See LICENSE for more info.
"""This module implements the component management for fndh."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import tango
from ska_control_model import CommunicationStatus, PowerState, TaskStatus
from ska_low_mccs_common import EventSerialiser, MccsDeviceProxy
from ska_low_mccs_common.component import DeviceComponentManager
from ska_tango_base.base import check_communicating
from ska_tango_base.commands import ResultCode
from ska_tango_base.executor import TaskExecutorComponentManager

from ska_low_mccs_pasd.pasd_data import PasdData

__all__ = ["FndhComponentManager", "_PasdBusProxy"]

RESULT_TO_TASK = {
    ResultCode.OK: TaskStatus.COMPLETED,
    ResultCode.FAILED: TaskStatus.FAILED,
    ResultCode.ABORTED: TaskStatus.ABORTED,
}


class _PasdBusProxy(DeviceComponentManager):
    """This is a proxy to the pasdbus bus."""

    # pylint: disable=too-many-arguments, too-many-positional-arguments
    def __init__(
        self: _PasdBusProxy,
        fqdn: str,
        logger: logging.Logger,
        communication_state_callback: Callable[[CommunicationStatus], None],
        state_change_callback: Callable[..., None],
        attribute_change_callback: Callable[..., None],
        update_port_power_states: Callable[..., None],
        event_serialiser: Optional[EventSerialiser] = None,
    ) -> None:
        """
        Initialise a new instance.

        :param fqdn: the FQDN of the MccsPaSDBus device
        :param logger: the logger to be used by this object.
        :param communication_state_callback: callback to be
            called when communication state changes.
        :param state_change_callback: callback to be called when the
            component state changes
        :param attribute_change_callback: callback for when a subscribed attribute
            on the pasdbus changes.
        :param update_port_power_states: callback to be called when the port
            power states changes.
        :param event_serialiser: the event serialiser to be used by this object.
        """
        self._update_port_power_states = update_port_power_states
        self._attribute_change_callback = attribute_change_callback
        self._pasd_device = PasdData.FNDH_DEVICE_ID

        super().__init__(
            fqdn,
            logger,
            communication_state_callback,
            state_change_callback,
            event_serialiser=event_serialiser,
        )

    def subscribe_to_attributes(self: _PasdBusProxy) -> None:
        """Subscribe to attributes relating to this FNDH."""
        assert self._proxy is not None
        subscriptions = self._proxy.GetPasdDeviceSubscriptions(self._pasd_device)
        for attribute in subscriptions:
            if (
                attribute
                not in self._proxy._change_event_subscription_ids[
                    tango.EventType.CHANGE_EVENT
                ]
            ):
                # type: ignore[attr-defined]
                self.logger.debug(f"Subscribing to attribute {attribute}.....")
                self._proxy.add_change_event_callback(
                    attribute, self._on_attribute_change
                )

    def _on_attribute_change(
        self: _PasdBusProxy,
        attr_name: str,
        attr_value: Any,
        attr_quality: tango.AttrQuality,
    ) -> None:
        """
        Handle attribute change event.

        :param attr_name: The name of the attribute that is firing a change event.
        :param attr_value: The value of the attribute that is changing.
        :param attr_quality: The quality of the attribute.
        """
        is_a_fndh = re.search("^fndh", attr_name)

        if is_a_fndh:
            tango_attribute_name = attr_name[is_a_fndh.end() :].lower()
            if tango_attribute_name.lower() == "portspowersensed":

                def get_power_state(powerstate: bool) -> PowerState:
                    if powerstate:
                        return PowerState.ON
                    return PowerState.OFF

                port_power_states = map(get_power_state, attr_value)

                self._update_port_power_states(list(port_power_states))

            # Status is a bad name since it conflicts with TANGO status.
            if tango_attribute_name.lower() == "status":
                tango_attribute_name = "pasdstatus"

            timestamp = datetime.now(timezone.utc).timestamp()
            self._attribute_change_callback(
                tango_attribute_name, attr_value, timestamp, attr_quality
            )
            return

        self.logger.info(
            f"Attribute subscription {attr_name} does not seem to begin"
            "with 'fndh' string so it is assumed it is a incorrect subscription"
        )

    def set_fndh_port_powers(
        self: _PasdBusProxy, json_argument: str
    ) -> tuple[ResultCode, str]:
        """
        Proxy for the SetFndhPortPowers command.

        :param json_argument: the json formatted string.

        :return: A tuple containing a result code and a
            unique id to identify the command in the queue.
        """
        assert self._proxy
        self._proxy.InitializeFndh()
        return self._proxy.SetFndhPortPowers(json_argument)

    def write_attribute(
        self: _PasdBusProxy, tango_attribute_name: str, value: Any
    ) -> None:
        """
        Proxy for the generic write attribute function.

        :param tango_attribute_name: the name of the Tango attribute.
        :param value: the value to write.
        """
        assert self._proxy
        setattr(self._proxy, "fndh" + tango_attribute_name, value)


# pylint: disable-next=abstract-method, too-many-instance-attributes
class FndhComponentManager(TaskExecutorComponentManager):
    """
    A component manager for an fndh.

    This communicates via a proxy to a MccsPasdBus that talks to a simulator
    or the real hardware.
    """

    def __init__(  # pylint: disable=too-many-arguments, too-many-positional-arguments
        self: FndhComponentManager,
        logger: logging.Logger,
        communication_state_callback: Callable[[CommunicationStatus], None],
        component_state_callback: Callable[..., None],
        attribute_change_callback: Callable[..., None],
        update_port_power_states: Callable[..., None],
        pasd_fqdn: str,
        ports_with_smartbox: list[int],
        event_serialiser: Optional[EventSerialiser] = None,
        _pasd_bus_proxy: Optional[MccsDeviceProxy] = None,
    ) -> None:
        """
        Initialise a new instance.

        :param logger: a logger for this object to use
        :param communication_state_callback: callback to be
            called when the status of the communications channel between
            the component manager and its component changes
        :param component_state_callback: callback to be
            called when the component state changes
        :param attribute_change_callback: callback to be
            called when a attribute changes
        :param update_port_power_states: callback to be
            called when the power state changes.
        :param pasd_fqdn: the fqdn of the pasdbus to connect to.
        :param ports_with_smartbox: the list of ports with smartboxes.
        :param event_serialiser: the event serialiser to be used by this object.
        :param _pasd_bus_proxy: a optional injected device proxy for testing
            purposes only. defaults to None
        """
        self._event_serialiser = event_serialiser
        self._component_state_callback = component_state_callback
        self._attribute_change_callback = attribute_change_callback
        self._update_port_power_states = update_port_power_states
        self._pasd_fqdn = pasd_fqdn
        self._ports_with_smartbox = ports_with_smartbox
        self._fndh_port_powers = [PowerState.UNKNOWN] * PasdData.NUMBER_OF_FNDH_PORTS
        self.fndh_ports_change = threading.Event()
        self._power_state = PowerState.UNKNOWN

        self._pasd_bus_proxy = _pasd_bus_proxy or _PasdBusProxy(
            pasd_fqdn,
            logger,
            self._pasdbus_communication_state_changed,
            self._pasd_bus_component_state_changed,
            attribute_change_callback,
            update_port_power_states,
            event_serialiser=self._event_serialiser,
        )
        self.logger = logger
        super().__init__(
            logger,
            communication_state_callback,
            component_state_callback,
            power=None,
            fault=None,
            pasdbus_status=None,
        )

    def _pasd_bus_component_state_changed(
        self: FndhComponentManager,
        power: PowerState | None = None,
        **kwargs: Any,
    ) -> None:
        if self.communication_state == CommunicationStatus.DISABLED:
            return
        if power == PowerState.UNKNOWN:
            self.logger.warning(
                "PasdBus power state has become UNKNOWN."
                "This is treated as communication `NOT_ESTABLISHED`"
            )
            self._update_communication_state(CommunicationStatus.NOT_ESTABLISHED)
        elif power == PowerState.ON:
            self._update_communication_state(CommunicationStatus.ESTABLISHED)

    def _pasdbus_communication_state_changed(
        self: FndhComponentManager,
        communication_state: CommunicationStatus,
    ) -> None:
        if communication_state == CommunicationStatus.ESTABLISHED:
            self._pasd_bus_proxy.subscribe_to_attributes()

        self._update_communication_state(communication_state)

    def abort(
        self: FndhComponentManager,
        task_callback: Optional[Callable] = None,
    ) -> tuple[TaskStatus, str]:
        """
        Abort in-flight tasks and propagate to the PaSD bus.

        Calls the base class abort to signal the task abort event, then
        calls Abort on the PaSD bus device to clear any pending port power changes.

        :param task_callback: notified of task progress.
        :return: tuple of TaskStatus and message.
        """
        self.logger.info("Aborting PasdBus.")
        result = super().abort(task_callback)
        if self._pasd_bus_proxy._proxy is not None:
            self._pasd_bus_proxy._proxy.Abort()
        return result

    def start_communicating(self: FndhComponentManager) -> None:
        """Establish communication with the pasdBus via a proxy."""
        self._pasd_bus_proxy.start_communicating()

    def stop_communicating(self: FndhComponentManager) -> None:
        """Break off communication with the pasdBus."""
        self._pasd_bus_proxy.stop_communicating()
        self._update_component_state(power=None, fault=None)

    @check_communicating
    def power_off_port(
        self: FndhComponentManager,
        port_number: int,
        task_callback: Optional[Callable] = None,
        task_abort_event: Optional[threading.Event] = None,
    ) -> tuple[ResultCode, str]:
        """
        Turn a port off.

        This port may or may not have a smartbox attached.

        :param port_number: port we want to power off.
        :param task_callback: callback to be called when the status of
            the command changes
        :param task_abort_event: event indicating an abort

        :return: the task status and a human-readable status message
        """
        if task_callback:
            task_callback(status=TaskStatus.IN_PROGRESS)

        desired_port_powers: list[bool | None] = [None] * PasdData.NUMBER_OF_FNDH_PORTS
        desired_port_powers[port_number - 1] = False
        json_args = json.dumps(
            {
                "port_powers": desired_port_powers,
                "stay_on_when_offline": True,
            }
        )
        try:
            assert self._pasd_bus_proxy._proxy
            (
                [result_code],
                [return_message],
            ) = self._pasd_bus_proxy._proxy.SetFndhPortPowers(json_args)

        except Exception as ex:  # pylint: disable=broad-except
            self.logger.error(f"error {repr(ex)}")
            if task_callback:
                task_callback(
                    status=TaskStatus.FAILED,
                    result=(
                        ResultCode.FAILED,
                        f"Power off port '{port_number} failed'",
                    ),
                )

            return ResultCode.FAILED, "0"

        if task_callback:
            task_callback(
                status=TaskStatus.COMPLETED,
                result=(ResultCode.OK, f"Power off port '{port_number} success'"),
            )
        return result_code, return_message

    @check_communicating
    def power_on_port(
        self: FndhComponentManager,
        port_number: int,
        task_callback: Optional[Callable] = None,
        task_abort_event: Optional[threading.Event] = None,
    ) -> tuple[ResultCode, str]:
        """
        Turn a port on.

        This port may or may not have a smartbox attached.

        :param port_number: port we want to power on.
        :param task_callback: callback to be called when the status of
            the command changes
        :param task_abort_event: event indicating an abort

        :return: the task status and a human-readable status message
        """
        if task_callback:
            task_callback(status=TaskStatus.IN_PROGRESS)

        desired_port_powers: list[bool | None] = [None] * PasdData.NUMBER_OF_FNDH_PORTS
        desired_port_powers[port_number - 1] = True
        json_argument = json.dumps(
            {
                "port_powers": desired_port_powers,
                "stay_on_when_offline": True,
            }
        )

        try:
            assert self._pasd_bus_proxy._proxy
            (
                [result_code],
                [return_message],
            ) = self._pasd_bus_proxy._proxy.SetFndhPortPowers(json_argument)

        except Exception as ex:  # pylint: disable=broad-except
            self.logger.error(f"error {repr(ex)}")
            if task_callback:
                task_callback(
                    status=TaskStatus.FAILED,
                    result=(ResultCode.FAILED, f"Power on port '{port_number} failed'"),
                )

            return ResultCode.FAILED, "0"

        if task_callback:
            task_callback(
                status=TaskStatus.COMPLETED,
                result=(ResultCode.OK, f"Power on port '{port_number} success'"),
            )
        return result_code, return_message

    @check_communicating
    def set_port_powers(
        self: FndhComponentManager,
        json_argument: str,
        task_callback: Optional[Callable] = None,
        task_abort_event: Optional[threading.Event] = None,
    ) -> tuple[ResultCode, str]:
        """
        Set port powers.

        :param json_argument: desired port powers of unmasked ports with
            smartboxes attached in json form.
        :param task_callback: callback to be called when the status of
            the command changes
        :param task_abort_event: event indicating an abort

        :return: the task status and a human-readable status message
        """
        if task_callback:
            task_callback(status=TaskStatus.IN_PROGRESS)

        try:
            assert self._pasd_bus_proxy._proxy
            (
                result_code,
                return_message,
            ) = self._pasd_bus_proxy.set_fndh_port_powers(json_argument)

        except Exception as ex:  # pylint: disable=broad-except
            self.logger.error(f"error {repr(ex)}")
            if task_callback:
                task_callback(
                    status=TaskStatus.FAILED,
                    result=(ResultCode.FAILED, "Set port powers failed"),
                )

            return ResultCode.FAILED, "0"

        if task_callback:
            task_callback(
                status=TaskStatus.COMPLETED,
                result=(ResultCode.OK, "Set port powers success"),
            )
        return result_code, return_message

    def _power_fndh_ports(
        self: FndhComponentManager,
        power_state: PowerState,
        timeout: int,
        task_abort_event: Optional[threading.Event] = None,
    ) -> tuple[ResultCode, int, str]:
        desired_port_powers: list[bool | None] = [None] * PasdData.NUMBER_OF_FNDH_PORTS
        for port in self._ports_with_smartbox:
            desired_port_powers[port - 1] = power_state == PowerState.ON
        json_argument = json.dumps(
            {
                "port_powers": desired_port_powers,
                "stay_on_when_offline": True,
            }
        )
        self._pasd_bus_proxy.set_fndh_port_powers(json_argument)
        return self._wait_for_fndh_ports_state(
            desired_port_powers, timeout, task_abort_event
        )

    def _wait_for_fndh_ports_state(
        self: FndhComponentManager,
        desired_port_powers: list[bool | None],
        timeout: int,
        task_abort_event: Optional[threading.Event] = None,
    ) -> tuple[ResultCode, int, str]:
        desired_port_power_states = [
            Any if power is None else PowerState.ON if power else PowerState.OFF
            for power in desired_port_powers
        ]
        deadline = time.monotonic() + timeout
        poll = 0.1 if task_abort_event else timeout
        while not all(
            demanded_state in (Any, port_state)
            for port_state, demanded_state in zip(
                self._fndh_port_powers, desired_port_power_states
            )
        ):
            if task_abort_event and task_abort_event.is_set():
                msg = "Aborted waiting for FNDH port powers to change state"
                self.logger.info(msg)
                return (ResultCode.ABORTED, int(deadline - time.monotonic()), msg)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                msg = "Timeout reached waiting for FNDH port powers to change state"
                self.logger.error(msg)
                return ResultCode.FAILED, 0, msg
            self.logger.debug("Waiting for unmasked smartbox ports to change state")
            self.fndh_ports_change.wait(min(remaining, poll))
            self.fndh_ports_change.clear()
        return (
            ResultCode.OK,
            int(deadline - time.monotonic()),
            "FNDH port powers successfully changed",
        )

    @check_communicating
    def do_on(
        self: FndhComponentManager,
        task_callback: Optional[Callable] = None,
        task_abort_event: Optional[threading.Event] = None,
    ) -> None:
        """
        Turn the Fndh on.

        :param task_callback: Update task state, defaults to None
        :param task_abort_event: Event signalling an abort
        """
        self._power_ports(
            power_state=PowerState.ON,
            task_callback=task_callback,
            task_abort_event=task_abort_event,
        )

    @check_communicating
    def do_standby(
        self: FndhComponentManager,
        task_callback: Optional[Callable] = None,
        task_abort_event: Optional[threading.Event] = None,
    ) -> None:
        """
        Turn the Fndh to standby.

        :param task_callback: Update task state, defaults to None
        :param task_abort_event: Event signalling an abort
        """
        self._power_ports(
            power_state=PowerState.OFF,
            task_callback=task_callback,
            task_abort_event=task_abort_event,
        )

    def _power_ports(
        self: FndhComponentManager,
        power_state: PowerState,
        task_callback: Optional[Callable] = None,
        task_abort_event: Optional[threading.Event] = None,
    ) -> None:
        if task_callback:
            task_callback(status=TaskStatus.IN_PROGRESS)

        result = ResultCode.OK

        try:
            timeout = 28 * 10  # seconds
            result, time_left, msg = self._power_fndh_ports(
                power_state, timeout, task_abort_event
            )

        except Exception as ex:  # pylint: disable=broad-except
            self.logger.error(f"error {ex}")
            if task_callback:
                task_callback(
                    status=TaskStatus.FAILED,
                    result=(ResultCode.FAILED, f"{ex}"),
                )
                return

        if task_callback:
            time_taken = timeout - time_left
            task_callback(
                status=RESULT_TO_TASK[result],
                result=(
                    result,
                    (
                        f"{power_state.name} command {result.name}: "
                        f"{msg} after {time_taken} seconds"
                    ),
                ),
            )

    def _evaluate_power(self: FndhComponentManager) -> None:
        """
        Evaluate the power state of the fndh device.

        * If the FNDH's ports are all OFF, the FNDH is STANDBY.
        * If at least one of the FNDH's ports are ON, the FNDH is ON.
        * If the FNDH is not in any of the states above, it is UNKNOWN.
        """
        if all(power == PowerState.OFF for power in self._fndh_port_powers):
            msg = "All ports are OFF, the FNDH is STANDBY"
            power_state = PowerState.STANDBY
        elif any(power == PowerState.ON for power in self._fndh_port_powers):
            msg = "At least one port is ON, FNDH is ON."
            power_state = PowerState.ON
        else:
            msg = (
                f"FNDH reported port power states are {self._fndh_port_powers}."
                "This is an unexpected state, moving to UNKNOWN."
            )
            power_state = PowerState.UNKNOWN

        if self._power_state != power_state:
            if power_state == PowerState.UNKNOWN:
                self.logger.warning(msg)
            else:
                self.logger.debug(msg)
            self._power_state = power_state
            # Port events can arrive before communication is reported as
            # ESTABLISHED. Remember the power state, but only push it once
            # we are communicating; the device applies the remembered state
            # when communication becomes established.
            if self.communication_state == CommunicationStatus.ESTABLISHED:
                self._update_component_state(power=power_state)

    @check_communicating
    def write_attribute(
        self: FndhComponentManager,
        attribute_name: str,
        value: Any,
    ) -> None:
        """
        Request to write an attribute via the proxy.

        :param attribute_name: the name of the Tango attribute.
        :param value: the value to write.
        """
        self._pasd_bus_proxy.write_attribute(attribute_name, value)

    def cleanup(self: FndhComponentManager) -> None:
        """Delete and clean up any remaining processes."""
        if self._pasd_bus_proxy:
            self._pasd_bus_proxy.cleanup()
        self._task_executor._executor.shutdown()
