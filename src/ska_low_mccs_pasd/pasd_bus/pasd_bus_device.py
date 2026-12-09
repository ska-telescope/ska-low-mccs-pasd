# -*- coding: utf-8 -*-
#
# This file is part of the SKA Low MCCS project
#
#
# Distributed under the terms of the BSD 3-clause new license.
# See LICENSE for more info.
"""This module implements the MCCS PaSD bus device."""

from __future__ import annotations

import importlib.resources
import json
import logging
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Final, Optional, cast

import ska_tango_base as stb
import tango.server
from ska_control_model import (
    AdminMode,
    CommunicationStatus,
    HealthState,
    LoggingLevel,
    PowerState,
    ResultCode,
    SimulationMode,
)
from ska_low_mccs_common import HealthRecorder, MccsBaseDevice
from ska_low_pasd_driver.pasd_bus_register_map import DesiredPowerEnum
from ska_tango_base.software_bus import AttrSignal, attribute_from_signal
from tango import AttrQuality
from tango.device_attribute import ExtractAs
from tango.server import command

from ska_low_mccs_pasd.pasd_data import PasdData

from ..pasd_controllers_configuration import ControllerDict
from .pasd_bus_component_manager import PasdBusComponentManager
from .poll_failure_tracker import PollFailureSnapshot

__all__ = ["MccsPasdBus"]


DevVarLongStringArrayType = tuple[list[ResultCode], list[Optional[str]]]


@dataclass
class PasdAttribute:
    """Class representing the internal state of a PaSD attribute."""

    tango_attribute_name: str
    value: Any
    quality: AttrQuality
    timestamp: float
    read_once: bool


# pylint: disable=too-many-lines, too-many-instance-attributes
class MccsPasdBus(MccsBaseDevice[PasdBusComponentManager]):
    """An implementation of a PaSD bus Tango device for MCCS."""

    # pylint: disable=attribute-defined-outside-init
    # Because Tango devices define attributes in init_device.

    InitCommand = None  # type: ignore[assignment]

    # ----------
    # Properties
    # ----------
    Host: Final = tango.server.device_property(dtype=str)
    Port: Final = tango.server.device_property(dtype=int)
    PollingRate: Final = tango.server.device_property(dtype=float, default_value=0.5)
    DevicePollingRate: Final = tango.server.device_property(
        dtype=float, default_value=15.0
    )
    PollDelayAfterFailure: Final = tango.server.device_property(
        dtype=float, default_value=5.0
    )
    Timeout: Final = tango.server.device_property(dtype=float)
    # Default low-pass filtering cut-off frequency for sensor readings.
    # It is automatically written to all sensor registers of the FNDH and smartboxes
    # after MccsPasdBus is initialised and set ONLINE, and after any of them are powered
    # on or reset later.
    LowPassFilterCutoff: int = tango.server.device_property(
        dtype=float, default_value=10.0, update_db=True
    )
    # Current trip threshold, used for all FEMs (optional).
    # If set, it is automatically written to all smartboxes on initialization.
    FEMCurrentTripThreshold: Final[int] = tango.server.device_property(dtype=int)

    # Smartbox input voltage thresholds
    # If set, they are automatically written to all smartboxes on initialization.
    SBInputVoltageThresholds: Final[list[float]] = tango.server.device_property(
        dtype="DevVarFloatArray"
    )

    SimulationConfig: Final = tango.server.device_property(
        dtype=int, default_value=SimulationMode.FALSE
    )

    # Smartbox IDs associated with each FNDH port (0 if no smartbox connected)
    SmartboxIDs: Final[list[int]] = tango.server.device_property(
        dtype="DevVarShortArray",
        default_value=list(range(1, PasdData.MAX_NUMBER_OF_SMARTBOXES_PER_STATION + 1)),
    )

    EnablePyModbusLogging: Final[bool] = tango.server.device_property(
        dtype=bool, default_value=False
    )

    PyModbusLogDir: Final[str] = tango.server.device_property(
        dtype=str, default_value=None
    )

    # Time in seconds to wait after writing to a register before reading it again
    AttributeReadDelay: Final[float] = tango.server.device_property(
        dtype=float, default_value=1.0
    )

    # Time in seconds to wait after setting port status before reading it again
    PortStatusReadDelay: Final[float] = tango.server.device_property(
        dtype=float, default_value=4
    )

    # Time in seconds to wait between setting each FNDH port power.
    PortPowerDelay: Final[float] = tango.server.device_property(
        dtype=float, default_value=5.0
    )

    # Time in seconds to wait after a smartbox is powered on before polling it.
    SmartboxStartupDelay: Final[float] = tango.server.device_property(
        dtype=float, default_value=5.0
    )
    VerifyEvents: Final = tango.server.device_property(
        dtype=bool,
        default_value=True,
    )

    # Sliding-window length (seconds) used to compute the per-device failed-poll
    # rates. Defaults to one hour.
    FailedPollWindow: Final[int] = tango.server.device_property(
        dtype=int, default_value=3600
    )

    # How often (seconds) to prune expired entries from the failed-poll window.
    FailedPollPruneInterval: Final[int] = tango.server.device_property(
        dtype=int, default_value=60
    )

    # ---------
    # Constants
    # ---------
    TYPES: Final[dict[str, type]] = {
        "int": int,
        "float": float,
        "str": str,
        "bool": bool,
        "DesiredPowerEnum": DesiredPowerEnum,
    }

    # ----------------------
    # Signals and attributes
    # ----------------------
    # Cumulative diagnostic counters - reset to zero on device restart.
    fndh_failed_poll_signal = AttrSignal[int](initial_value=0)
    fndhFailedPollCount = attribute_from_signal(  # noqa: N815
        fndh_failed_poll_signal,
        abs_change=1,
        doc="Cumulative number of failed polls of the FNDH since this device "
        "was last restarted.",
    )

    fncc_failed_poll_signal = AttrSignal[int](initial_value=0)
    fnccFailedPollCount = attribute_from_signal(  # noqa: N815
        fncc_failed_poll_signal,
        abs_change=1,
        doc="Cumulative number of failed polls of the FNCC since this device "
        "was last restarted.",
    )

    smartbox_failed_poll_signal = AttrSignal[list[int]](
        initial_value=[0] * PasdData.MAX_NUMBER_OF_SMARTBOXES_PER_STATION
    )
    smartboxFailedPollCount = attribute_from_signal(  # noqa: N815
        smartbox_failed_poll_signal,
        dtype=(int,),
        max_dim_x=PasdData.MAX_NUMBER_OF_SMARTBOXES_PER_STATION,
        abs_change=1,
        doc="Cumulative number of failed polls per smartbox since this device "
        "was last restarted. Indexed by smartbox id - 1.",
    )

    # Sliding-window rates.
    # Tango will push the device State to ALARM as soon as a count
    # exceeds `max_alarm` failures within `FailedPollWindow`.
    fndh_failed_polls_in_window_signal = AttrSignal[int](
        initial_value=None, stored=True
    )
    fndhFailedPollsInWindow = attribute_from_signal(  # noqa: N815
        fndh_failed_polls_in_window_signal,
        abs_change=1,
        max_warning=5,
        max_alarm=20,
        doc="Number of FNDH failed polls observed within the last "
        "`FailedPollWindow` seconds.",
    )

    fncc_failed_polls_in_window_signal = AttrSignal[int](
        initial_value=None, stored=True
    )
    fnccFailedPollsInWindow = attribute_from_signal(  # noqa: N815
        fncc_failed_polls_in_window_signal,
        abs_change=1,
        max_warning=5,
        max_alarm=20,
        doc="Number of FNCC failed polls observed within the last "
        "`FailedPollWindow` seconds.",
    )

    smartbox_failed_polls_in_window_signal = AttrSignal[list[int]](
        initial_value=None,
        stored=True,
    )
    smartboxFailedPollsInWindow = attribute_from_signal(  # noqa: N815
        smartbox_failed_polls_in_window_signal,
        dtype=(int,),
        max_dim_x=PasdData.MAX_NUMBER_OF_SMARTBOXES_PER_STATION,
        abs_change=1,
        max_warning=5,
        max_alarm=20,
        doc="Number of failed polls per smartbox observed within the last "
        "`FailedPollWindow` seconds. Indexed by smartbox id - 1.",
    )

    health_report_signal = AttrSignal[str]()
    healthReport = attribute_from_signal(  # noqa: N815
        health_report_signal,
        dtype=str,
        doc="Health report for the PaSD communications bus",
    )

    # ---------------
    # Initialisation
    # ---------------
    def init_device(self: MccsPasdBus) -> None:
        """
        Initialise the device.

        This is overridden here to change the Tango serialisation model.
        """
        self._stopping: bool = False
        self._health_recorder: Optional[HealthRecorder] = None

        super().init_device()
        self._init_pasd_devices = True

        self._simulation_mode = self.SimulationConfig

        self._build_state: str = sys.modules["ska_low_mccs_pasd"].__version_info__
        self._version_id: str = sys.modules["ska_low_mccs_pasd"].__version__

        self.connected_smartboxes: list[int] = []
        # Populated once FNDH port status has been polled:
        self._polled_smartbox_ids: set[int] = set()
        self._smartbox_register_names = list(
            PasdData.SMARTBOXES_CONFIG["registers"].keys()
        )
        for smartbox_id in self.SmartboxIDs:
            if smartbox_id != 0:
                self.connected_smartboxes.append(smartbox_id)

        self._pasd_state: dict[str, PasdAttribute] = {}
        self._pasd_signals: dict[str, AttrSignal] = {}
        for key, controller in PasdData.CONTROLLERS_CONFIG.items():
            if key == "FNSC":
                for smartbox_number in self.connected_smartboxes:
                    self._setup_controller_attributes(controller, str(smartbox_number))
            else:
                self._setup_controller_attributes(controller)

        # Not a register: derived from the FNDH's sensed and control port
        # powers, which are read together in one poll.
        self._setup_pasd_attribute(
            "fndhPortsStuckState",
            (str,),
            max_dim_x=PasdData.NUMBER_OF_FNDH_PORTS,
        )

        # Maintain a list of attributes which are normally only read once, on startup
        self._one_time_read_list = [
            attribute.tango_attribute_name
            for attribute in self._pasd_state.values()
            if attribute.read_once
        ]

        self._build_state = sys.modules["ska_low_mccs_pasd"].__version_info__
        self._version_id = sys.modules["ska_low_mccs_pasd"].__version__
        device_name = f'{str(self.__class__).rsplit(".", maxsplit=1)[-1][0:-2]}'
        version = f"{device_name} Software Version: {self._version_id}"
        properties = (
            f"Initialised {device_name} device with properties:\n"
            f"\tHost: {self.Host}\n"
            f"\tPort: {self.Port}\n"
            f"\tPollingRate: {self.PollingRate}\n"
            f"\tPollDelayAfterFailure: {self.PollDelayAfterFailure}\n"
            f"\tDevicePollingRate: {self.DevicePollingRate}\n"
            f"\tTimeout: {self.Timeout}\n"
            f"\tLowPassFilterCutoff: {self.LowPassFilterCutoff}\n"
            f"\tFEMCurrentTripThreshold: {self.FEMCurrentTripThreshold}\n"
            f"\tSBInputVoltageThresholds: {self.SBInputVoltageThresholds}\n"
            f"\tSimulationConfig: {self.SimulationConfig}\n"
            f"\tSmartboxIDs: {self.SmartboxIDs}\n"
            f"\tEnablePyModbusLogging: {self.EnablePyModbusLogging}\n"
            f"\tPyModbusLogDir: {self.PyModbusLogDir}\n"
            f"\tAttributeReadDelay: {self.AttributeReadDelay}\n"
            f"\tPortStatusReadDelay: {self.PortStatusReadDelay}\n"
            f"\tPortPowerDelay: {self.PortPowerDelay}\n"
            f"\tSmartboxStartupDelay: {self.SmartboxStartupDelay}\n"
            f"\tFailedPollWindow: {self.FailedPollWindow}\n"
            f"\tFailedPollPruneInterval: {self.FailedPollPruneInterval}\n"
        )
        self.logger.info(
            "\n%s\n%s\n%s", str(self.GetVersionInfo()), version, properties
        )
        self.init_completed()

    def _setup_controller_attributes(
        self: MccsPasdBus, controller_config: ControllerDict, id_no: str = ""
    ) -> None:
        for register in controller_config["registers"].values():
            data_type = self.TYPES[register["data_type"]]
            if register["tango_attr_name"] == "PasdStatus":
                register["tango_attr_name"] = "Status"
            self._setup_pasd_attribute(
                controller_config["prefix"] + id_no + register["tango_attr_name"],
                cast(
                    type | tuple[type],
                    (data_type if register["tango_dim_x"] == 1 else (data_type,)),
                ),
                max_dim_x=register["tango_dim_x"],
                access=(
                    tango.AttrWriteType.READ_WRITE
                    if register["writable"]
                    else tango.AttrWriteType.READ
                ),
                read_once=register["read_once"],
            )

    def _read_pasd_attribute(self, pasd_attribute: tango.Attribute) -> None:
        attr_name = pasd_attribute.get_name()
        attr_value = self._pasd_state[attr_name].value
        if attr_value is not None:
            pasd_attribute.set_value_date_quality(
                attr_value,
                self._pasd_state[attr_name].timestamp,
                self._pasd_state[attr_name].quality,
            )

    def _write_pasd_attribute(self, pasd_attribute: tango.Attribute) -> None:
        # Register the request with the component manager
        tango_attr_name: str = pasd_attribute.get_name()
        if tango_attr_name.startswith("fndh"):
            tango_attr_name = tango_attr_name.removeprefix("fndh")
            device_id = PasdData.FNDH_DEVICE_ID
            controller_config = PasdData.CONTROLLERS_CONFIG["FNPC"]
        elif tango_attr_name.startswith("fncc"):
            tango_attr_name = tango_attr_name.removeprefix("fncc")
            device_id = PasdData.FNCC_DEVICE_ID
            controller_config = PasdData.CONTROLLERS_CONFIG["FNCC"]
        else:
            # Obtain smartbox number after 'smartbox' prefix
            # This could be 1 or 2 digits
            tango_attr_name = tango_attr_name.removeprefix("smartbox")
            device_id = (
                int(tango_attr_name[0:2])
                if tango_attr_name[0:2].isdigit()
                else int(tango_attr_name[0])
            )
            tango_attr_name = tango_attr_name.lstrip("0123456789")
            controller_config = PasdData.CONTROLLERS_CONFIG["FNSC"]

        self.logger.debug(
            f"Requesting to write attribute: {pasd_attribute.get_name()} with value"
            f" {pasd_attribute.get_write_value()} for device {device_id}"
        )
        # Get the name of the attribute (dict key) as understood by the Modbus API
        for key, register in controller_config["registers"].items():
            if register["tango_attr_name"] == tango_attr_name:
                self.component_manager.write_attribute(
                    device_id,
                    key,
                    pasd_attribute.get_write_value(ExtractAs.List),
                )
                break

    def _setup_pasd_attribute(
        self: MccsPasdBus,
        attribute_name: str,
        data_type: type | tuple[type],
        max_dim_x: Optional[int] = None,
        access: tango.AttrWriteType = tango.AttrWriteType.READ,
        read_once: bool = False,
    ) -> None:
        # Initialize all attributes as INVALID until read from the h/w
        self._pasd_state[attribute_name] = PasdAttribute(
            value=None,
            timestamp=0,
            quality=AttrQuality.ATTR_INVALID,
            read_once=read_once,
            tango_attribute_name=attribute_name,
        )
        signal: AttrSignal = AttrSignal(name=attribute_name)
        self._pasd_signals[attribute_name] = signal
        # rel_change/archive_rel_change are only valid for numeric attributes
        base_type = data_type[0] if isinstance(data_type, tuple) else data_type
        change_event_kwargs: dict[str, Any] = (
            {"rel_change": 1, "archive_rel_change": 1}
            if base_type in (int, float)
            else {}
        )
        attr = attribute_from_signal(
            signal,
            name=attribute_name,
            dtype=data_type,
            access=access,
            label=attribute_name,
            max_dim_x=max_dim_x,
            fget=self._read_pasd_attribute,
            fset=self._write_pasd_attribute,
            **change_event_kwargs,
        )
        self.add_attribute(attr)
        self.set_change_event(attribute_name, True, False)
        self.set_archive_event(attribute_name, True, self.VerifyEvents)

    def _init_state_model(self: MccsPasdBus) -> None:
        super()._init_state_model()
        self._health_state = (HealthState.UNKNOWN, time.time(), AttrQuality.ATTR_VALID)
        self._healthful_attributes = [
            "fnccFailedPollsInWindow",
            "fndhFailedPollsInWindow",
            "smartboxFailedPollsInWindow",
        ]
        self._health_recorder = HealthRecorder(
            self.get_name(),
            self.logger,
            attributes=self._healthful_attributes,
            health_callback=self._health_changed,
            attr_conf_callback=self._attr_conf_changed,
        )

    def _attr_conf_changed(self: MccsPasdBus, attribute_name: str) -> None:
        """
        Handle change in configuration of an attribute.

        This is a workaround as if you configure an attribute
        which is not alarming to have alarm/warning thresholds
        such that it would be alarming, Tango does not push an event
        until the attribute value changes.

        :param attribute_name: the name of the attribute whose
            configuration has changed.
        """
        if self._stopping:
            return
        if attribute_name in self._healthful_attributes:
            # Signal-backed attributes store their last value in the SignalBusMixin
            # cache. Re-pushing without explicit quality lets Tango recompute it
            # against the newly configured thresholds.
            signal_cache = self._SignalBusMixin__attr_values.get(attribute_name)
            if signal_cache is not None:
                self.push_change_event(attribute_name, signal_cache.value)
                self.push_archive_event(attribute_name, signal_cache.value)

    def _set_all_low_pass_filters_of_device(
        self: MccsPasdBus, pasd_device_number: int
    ) -> None:
        """
        Set all the low-pass filter constants of a given PaSD device.

        :param pasd_device_number: the number of the PaSD device to set.
        """
        if pasd_device_number == PasdData.FNDH_DEVICE_ID:
            self.component_manager.set_fndh_low_pass_filters(self.LowPassFilterCutoff)
            self.component_manager.set_fndh_low_pass_filters(
                self.LowPassFilterCutoff, True
            )
        else:
            self.component_manager.set_smartbox_low_pass_filters(
                pasd_device_number, self.LowPassFilterCutoff
            )
            self.component_manager.set_smartbox_low_pass_filters(
                pasd_device_number, self.LowPassFilterCutoff, True
            )

    def create_component_manager(
        self: MccsPasdBus,
    ) -> PasdBusComponentManager:
        """
        Create and return a component manager for this device.

        :return: a component manager for this device.
        """
        return PasdBusComponentManager(
            self.Host,
            self.Port,
            self.PollingRate,
            self.DevicePollingRate,
            self.PollDelayAfterFailure,
            self.AttributeReadDelay,
            self.PortStatusReadDelay,
            self.PortPowerDelay,
            self.SmartboxStartupDelay,
            self.Timeout,
            self.FailedPollWindow,
            self.FailedPollPruneInterval,
            self.logger,
            self._communication_state_callback,
            self._component_state_callback,
            self._pasd_device_state_callback,
            self._on_poll_failure_changed,
            self.SmartboxIDs,
            self.EnablePyModbusLogging,
            self.PyModbusLogDir,
        )

    def delete_device(self) -> None:
        """
        Prepare to delete the device.

        Make sure the component manager doesn't have a socket open.
        (The socket should be closed when it is deleted,
        but it is good practice to close it explicitly anyhow.)
        """
        self.component_manager.cleanup()
        self._stopping = True
        if self._health_recorder is not None:
            self._health_recorder.cleanup()
            self._health_recorder = None
        super().delete_device()

    def _update_failed_poll_signals(self: MccsPasdBus, quality: AttrQuality) -> None:
        # Push the failed poll signals with the specified quality factor.
        # If moving to VALID, ensure a value of None is set to 0.
        is_reset = quality == AttrQuality.ATTR_VALID
        for signal_name, reset_value in (
            (
                "smartbox_failed_polls_in_window_signal",
                [0] * PasdData.MAX_NUMBER_OF_SMARTBOXES_PER_STATION,
            ),
            ("fncc_failed_polls_in_window_signal", 0),
            ("fndh_failed_polls_in_window_signal", 0),
        ):
            current_value = getattr(self, signal_name)
            value = reset_value if is_reset and current_value is None else current_value
            self.shared_bus.emit(signal_name, (value, None, quality))

    # ----------
    # Callbacks
    # ----------
    def _communication_state_callback(
        self: MccsPasdBus,
        communication_state: CommunicationStatus,
    ) -> None:
        """
        Handle change in communications status between component manager and component.

        This is a callback hook, called by the component manager when
        the communications status changes.

        :param communication_state: the status of communications
            between the component manager and its component.
        """
        super()._communication_state_changed(communication_state)
        if (
            self._admin_mode == AdminMode.ONLINE
            and communication_state == CommunicationStatus.ESTABLISHED
        ):
            self._update_failed_poll_signals(tango.AttrQuality.ATTR_VALID)
        else:
            self._update_failed_poll_signals(tango.AttrQuality.ATTR_INVALID)

        if (
            self._init_pasd_devices
            and self._simulation_mode == SimulationMode.FALSE
            and communication_state == CommunicationStatus.ESTABLISHED
        ):
            self._init_pasd_devices = False
            for device_number in self.connected_smartboxes + [PasdData.FNDH_DEVICE_ID]:
                self._set_all_low_pass_filters_of_device(device_number)
            if self.FEMCurrentTripThreshold is not None:
                for device_number in self.connected_smartboxes:
                    self.component_manager.initialize_fem_current_trip_thresholds(
                        device_number, self.FEMCurrentTripThreshold
                    )
            if self.SBInputVoltageThresholds is not None:
                for device_number in self.connected_smartboxes:
                    self.component_manager.initialize_sb_input_voltage_thresholds(
                        device_number, self.SBInputVoltageThresholds
                    )

    def _component_state_callback(
        self: MccsPasdBus,
        fault: Optional[bool] = None,
        power: Optional[PowerState] = None,
        **kwargs: Any,
    ) -> None:
        """
        Handle change in the state of the component.

        This is a callback hook, called by the component manager when
        the state of the component changes.

        Note that this "component" is the PaSD bus itself,
        and the PaSD bus has no monitoring points.
        All we can do is infer that it is powered on and not in fault,
        from the fact that we receive responses to our requests.

        The responses themselves deliver information about
        the state of the devices attached to the bus.
        This payload is handled by a different callback.

        :param fault: whether the component is in fault.
        :param power: the power state of the component
        :param kwargs: additional keyword arguments defining component
            state.
        """
        super()._component_state_changed(fault=fault, power=power)

    def _get_tango_attribute_name(
        self: MccsPasdBus, pasd_device_number: int, pasd_attribute_name: str
    ) -> str:
        for controller in PasdData.CONTROLLERS_CONFIG.values():
            if controller.get("modbus_address") == pasd_device_number:
                for key, register in controller["registers"].items():
                    if key == pasd_attribute_name:
                        return controller["prefix"] + register["tango_attr_name"]
        for key, register in PasdData.CONTROLLERS_CONFIG["FNSC"]["registers"].items():
            if key == pasd_attribute_name:
                return (
                    PasdData.CONTROLLERS_CONFIG["FNSC"]["prefix"]
                    + str(pasd_device_number)
                    + register["tango_attr_name"]
                )
        return ""

    def _mark_attributes_invalid(
        self: MccsPasdBus, device_id: int, attr_list: list[str], timestamp: float
    ) -> None:
        attributes_marked_invalid = []
        tango_attribute_names = [
            self._get_tango_attribute_name(device_id, pasd_attribute_name)
            for pasd_attribute_name in attr_list
        ]
        # Mark fndhPortsStuckState INVALID with the attrs used to derive it.
        if device_id == PasdData.FNDH_DEVICE_ID and any(
            name in tango_attribute_names
            for name in (
                f"{PasdData.FNDH_PREFIX}PortsPowerSensed",
                f"{PasdData.FNDH_PREFIX}PortsPowerControl",
            )
        ):
            tango_attribute_names.append("fndhPortsStuckState")
        for tango_attribute_name in tango_attribute_names:
            # Only push out a change event and log message
            # if the attribute was previously valid
            if (
                self._pasd_state[tango_attribute_name].quality
                != AttrQuality.ATTR_INVALID
            ):
                self._pasd_state[tango_attribute_name].timestamp = timestamp
                self._pasd_state[tango_attribute_name].quality = (
                    AttrQuality.ATTR_INVALID
                )
                attributes_marked_invalid.append(tango_attribute_name)
                self.shared_bus.emit(
                    tango_attribute_name,
                    (
                        self._pasd_state[tango_attribute_name].value,
                        timestamp,
                        AttrQuality.ATTR_INVALID,
                    ),
                )
                self._pasd_signals[tango_attribute_name] = self._pasd_state[
                    tango_attribute_name
                ].value
        if attributes_marked_invalid:
            self.logger.debug(
                f"Marking attributes invalid: {attributes_marked_invalid}"
            )

    def _update_fndh_ports_stuck_state(
        self: MccsPasdBus,
        ports_power_sensed: list[bool],
        ports_power_control: list[bool],
        timestamp: float,
    ) -> None:
        """
        Work out which FNDH ports are stuck, and publish the result.

        The sensed and control values come from the same poll of the
        FNDH, so they are consistent with one another. A port that is
        sensed on but not controlled on is stuck ON; a port that is
        controlled on but not sensed on is stuck OFF.

        :param ports_power_sensed: whether each port is sensed as on.
        :param ports_power_control: whether each port is controlled on.
        :param timestamp: the time of the poll.
        """
        stuck_state = []
        for sensed, controlled in zip(ports_power_sensed, ports_power_control):
            if sensed and not controlled:
                stuck_state.append("STUCK_ON")
            elif controlled and not sensed:
                stuck_state.append("STUCK_OFF")
            else:
                stuck_state.append("OK")

        self._pasd_state["fndhPortsStuckState"].timestamp = timestamp
        self._pasd_state["fndhPortsStuckState"].value = stuck_state
        self._pasd_state["fndhPortsStuckState"].quality = AttrQuality.ATTR_VALID
        self.shared_bus.emit(
            "fndhPortsStuckState",
            (stuck_state, timestamp, AttrQuality.ATTR_VALID),
        )

    # pylint: disable=too-many-branches
    def _pasd_device_state_callback(  # noqa: C901
        self: MccsPasdBus,
        device_id: int,
        **kwargs: Any,
    ) -> None:
        """
        Handle change in the state of a PaSD device.

        This is a callback hook, called by the component manager when
        the state of a PaSD device changes.

        :param device_id: id of the device to which this state update applies.
        :param kwargs: keyword arguments defining PaSD device state.
        """
        timestamp = datetime.now(timezone.utc).timestamp()

        if kwargs.get("stopped_polling"):
            # We have proactively stopped polling this smartbox in response to
            # a power-off request. Mark it invalid immediately.
            self._mark_attributes_invalid(
                device_id, self._smartbox_register_names, timestamp
            )
            return

        if (
            device_id
            not in [PasdData.FNCC_DEVICE_ID, PasdData.FNDH_DEVICE_ID]
            + self.connected_smartboxes
        ):
            self.logger.error(
                f"Received update for unknown PaSD device number {device_id}."
            )
            return

        if "error" in kwargs:
            self.component_manager.record_poll_failure(device_id)
            attr_list = kwargs.get("attributes")
            if not attr_list:
                # This was a write request, nothing further to do
                # (note error was already logged by the Modbus API)
                return

            # Mark the quality factor for the attribute(s) as INVALID
            self._mark_attributes_invalid(device_id, attr_list, timestamp)
            return

        updated_attributes = {}
        for pasd_attribute_name, pasd_attribute_value in kwargs.items():
            tango_attribute_name = self._get_tango_attribute_name(
                device_id, pasd_attribute_name
            )
            if tango_attribute_name == "":
                self.logger.error(
                    f"Received update for unknown PaSD attribute {pasd_attribute_name} "
                    f"(for PaSD device {device_id})."
                )
                # Continue on to allow other attributes to be updated
                continue
            if device_id == PasdData.FNDH_DEVICE_ID and tango_attribute_name.endswith(
                "PortsPowerSensed"
            ):
                # Inform the component manager of the new power states so that
                # we can update the smartbox polling list
                self.component_manager.update_port_power_states(pasd_attribute_value)
                # Mark attributes invalid for any smartbox which we have stopped polling
                new_polled_smartbox_ids = set(
                    self.component_manager.get_polled_smartbox_ids()
                )
                for sb_id in self._polled_smartbox_ids - new_polled_smartbox_ids:
                    self._mark_attributes_invalid(
                        sb_id, self._smartbox_register_names, timestamp
                    )
                self._polled_smartbox_ids = new_polled_smartbox_ids

            # Update the timestamp
            self._pasd_state[tango_attribute_name].timestamp = timestamp

            self._pasd_state[tango_attribute_name].value = pasd_attribute_value
            self._pasd_state[tango_attribute_name].quality = AttrQuality.ATTR_VALID
            updated_attributes[tango_attribute_name] = pasd_attribute_value
            self.shared_bus.emit(
                tango_attribute_name,
                (
                    pasd_attribute_value,
                    timestamp,
                    AttrQuality.ATTR_VALID,
                ),
            )
            self._pasd_signals[tango_attribute_name] = pasd_attribute_value
            if tango_attribute_name.endswith("AlarmFlags") or (
                device_id == PasdData.FNCC_DEVICE_ID
                and tango_attribute_name.endswith("FieldNodeNumber")
            ):
                # This is the last register in the poll cycle, so at this point
                # we check to see if any of the static 'read once' information has
                # not yet been read successfully
                match device_id:
                    case PasdData.FNCC_DEVICE_ID:
                        prefix = PasdData.FNCC_PREFIX
                    case PasdData.FNDH_DEVICE_ID:
                        prefix = PasdData.FNDH_PREFIX
                    case _:
                        prefix = PasdData.SMARTBOX_PREFIX + str(device_id)
                filtered_list = [
                    attr for attr in self._one_time_read_list if attr.startswith(prefix)
                ]
                if any(
                    self._pasd_state[attribute].quality is AttrQuality.ATTR_INVALID
                    for attribute in filtered_list
                ):
                    self.logger.debug(f"Re-requesting startup info for {prefix})")
                    self.component_manager.request_startup_info(device_id)
                    # Set the device's low-pass filter constants
                    if self._simulation_mode == SimulationMode.FALSE:
                        self._set_all_low_pass_filters_of_device(device_id)
                    # Set the threshold overrides
                    if device_id not in self.connected_smartboxes:
                        continue
                    if self.FEMCurrentTripThreshold is not None:
                        self.component_manager.initialize_fem_current_trip_thresholds(
                            device_id, self.FEMCurrentTripThreshold
                        )
                    if self.SBInputVoltageThresholds is not None:
                        self.component_manager.initialize_sb_input_voltage_thresholds(
                            device_id, self.SBInputVoltageThresholds
                        )

        # Requires both to arrive at once. Anything else reintroduces the flake.
        # Both are reported in a single poll anyway.
        if (
            device_id == PasdData.FNDH_DEVICE_ID
            and "ports_power_sensed" in kwargs
            and "ports_power_control" in kwargs
        ):
            self._update_fndh_ports_stuck_state(
                kwargs["ports_power_sensed"],
                kwargs["ports_power_control"],
                timestamp,
            )

        if updated_attributes:
            self.logger.debug(f"Updated PaSD state with values: {updated_attributes}")

    def _health_changed(
        self: MccsPasdBus, health: HealthState, health_report: str
    ) -> None:
        """
        Handle an evaluation of this device's health.

        The HealthRecorder calls this hook on every event from a monitored
        attribute. It writes the health report and the health state every
        time, and Tango change detection suppresses repeated values.

        :param health: the evaluated health value
        :param health_report: the health report
        """
        # healthState is defined as an attribute_from_signal in the base classes.
        # Setting this signal will push change and archive events automatically.
        if self._stopping:
            return

        if (
            self.component_manager.communication_state
            != CommunicationStatus.ESTABLISHED
            or self._admin_mode == AdminMode.OFFLINE
        ) and health not in (HealthState.UNKNOWN, HealthState.FAILED):
            return

        # Give both events one timestamp, so that a client can pair them.
        timestamp = time.time()
        self.health_report_signal = (health_report, timestamp, AttrQuality.ATTR_VALID)
        self._health_state = (health, timestamp, AttrQuality.ATTR_VALID)

    def _on_poll_failure_changed(
        self: MccsPasdBus,
        snapshot: PollFailureSnapshot,
    ) -> None:
        """
        Handle an update from the `PollFailureTracker`.

        Translates the snapshot into the corresponding signal
        assignments.

        :param snapshot: the new poll failure state.
        """
        self.fndh_failed_poll_signal = snapshot.fndh_total
        self.fncc_failed_poll_signal = snapshot.fncc_total
        self.smartbox_failed_poll_signal = list(snapshot.smartbox_totals)
        self.fndh_failed_polls_in_window_signal = snapshot.fndh_in_window
        self.fncc_failed_polls_in_window_signal = snapshot.fncc_in_window
        self.smartbox_failed_polls_in_window_signal = list(snapshot.smartbox_in_window)

    # ----------
    # Attributes
    # ----------

    # ----------
    # Commands
    # ----------

    @command(dtype_out="DevVarLongStringArray")
    def InitializeFndh(self: MccsPasdBus) -> DevVarLongStringArrayType:
        """
        Initialize an FNDH.

        :return: A tuple containing a result code and a human-readable status message.
        """
        self.component_manager.initialize_fndh()
        if self._simulation_mode == SimulationMode.FALSE:
            # Simulation does not support setting the filter constants
            # as there is no way to read them back
            if self.LowPassFilterCutoff is not None:
                self.component_manager.set_fndh_low_pass_filters(
                    self.LowPassFilterCutoff
                )
                self.component_manager.set_fndh_low_pass_filters(
                    self.LowPassFilterCutoff, True
                )
        return ([ResultCode.OK], ["InitializeFndh command requested."])

    SetFndhPortPowers_SCHEMA: Final = json.loads(
        importlib.resources.read_text(
            "ska_low_mccs_pasd.schemas.pasd_bus",
            "MccsPasdBus_SetFndhPortPowers.json",
        )
    )

    @stb.validators.validate_json_args
    @command(dtype_in=str, dtype_out="DevVarLongStringArray")
    def SetFndhPortPowers(
        self: MccsPasdBus, port_powers: list[bool], stay_on_when_offline: bool
    ) -> DevVarLongStringArrayType:
        # pylint: disable=line-too-long
        """
        Set FNDH port powers.

        This command takes as input a JSON string that conforms to the
        following schema:

        .. literalinclude:: /../../src/ska_low_mccs_pasd/schemas/pasd_bus/MccsPasdBus_SetFndhPortPowers.json
           :language: json

        :param port_powers: The desired power of each port.
            False means off, True means on, None means no desired change.
        :param stay_on_when_offline: whether any ports being turned on
            should remain on if communication with the MCCS is lost.
        :return: A tuple containing a result code and a human-readable status message.
        """  # noqa: E501
        self.component_manager.set_fndh_port_powers(port_powers, stay_on_when_offline)
        return ([ResultCode.OK], ["SetFndhPortPowers command requested."])

    SetFndhLedPattern_SCHEMA: Final = json.loads(
        importlib.resources.read_text(
            "ska_low_mccs_pasd.schemas.pasd_bus",
            "MccsPasdBus_SetFndhLedPattern.json",
        )
    )

    @stb.validators.validate_json_args
    @command(dtype_in=str, dtype_out="DevVarLongStringArray")
    def SetFndhLedPattern(self: MccsPasdBus, pattern: str) -> DevVarLongStringArrayType:
        # pylint: disable=line-too-long
        """
        Set the FNDH service LED pattern.

        .. literalinclude:: /../../src/ska_low_mccs_pasd/schemas/pasd_bus/MccsPasdBus_SetFndhLedPattern.json
           :language: json

        :param pattern: Name of the service LED pattern.

        :return: A tuple containing a result code and a human-readable status message.
        """  # noqa: E501
        self.component_manager.set_fndh_led_pattern(pattern)
        return ([ResultCode.OK], ["SetFndhLedPattern command requested."])

    SetFndhLowPassFilters_SCHEMA: Final = json.loads(
        importlib.resources.read_text(
            "ska_low_mccs_pasd.schemas.pasd_bus",
            "MccsPasdBus_SetFndhLowPassFilters.json",
        )
    )

    @stb.validators.validate_json_args
    @command(dtype_in=str, dtype_out="DevVarLongStringArray")
    def SetFndhLowPassFilters(
        self: MccsPasdBus,
        cutoff: int,
        extra_sensors: bool = False,
    ) -> DevVarLongStringArrayType:
        # pylint: disable=line-too-long
        """
        Set the FNDH's sensors' low pass filter constants.

        :param cutoff: frequency of LPF to set.
        :param extra_sensors: write the constant to the extra sensors' registers
            after the LED status register.

        The given cut-off frequency is stored as the LowPassFilterCutoff property in the
        tango database. It is automatically written to all sensor registers of the FNDH
        and smartboxes after MccsPasdBus is initialised and set ONLINE, and after any of
        them are powered on or reset later.

        .. literalinclude:: /../../src/ska_low_mccs_pasd/schemas/pasd_bus/MccsPasdBus_SetFndhLowPassFilters.json
           :language: json

        :return: A tuple containing a result code and a human-readable status message.
        """  # noqa: E501
        if self._simulation_mode == SimulationMode.TRUE:
            return (
                [ResultCode.NOT_ALLOWED],
                ["SetFndhLowPassFilters is not supported by the simulator"],
            )
        self.component_manager.set_fndh_low_pass_filters(cutoff, extra_sensors)
        return ([ResultCode.OK], ["SetFndhLowPassFilters command requested."])

    @command(dtype_out="DevVarLongStringArray")
    def ResetFndhAlarms(self: MccsPasdBus) -> DevVarLongStringArrayType:
        """
        Reset the FNDH alarms register.

        :return: A tuple containing a result code and a
            unique id to identify the command in the queue.
        """
        self.component_manager.reset_fndh_alarms()
        return ([ResultCode.OK], ["ResetFndhAlarms command requested."])

    @command(dtype_out="DevVarLongStringArray")
    def ResetFndhWarnings(self: MccsPasdBus) -> DevVarLongStringArrayType:
        """
        Reset the FNDH warnings register.

        :return: A tuple containing a result code and a
            unique id to identify the command in the queue.
        """
        self.component_manager.reset_fndh_warnings()
        return ([ResultCode.OK], ["ResetFndhwarnings command requested."])

    @command(dtype_in=int, dtype_out="DevVarLongStringArray")
    def InitializeSmartbox(
        self: MccsPasdBus, smartbox_id: int
    ) -> DevVarLongStringArrayType:
        """
        Initialize a smartbox.

        :param smartbox_id: id of the smartbox being addressed.

        :return: A tuple containing a result code and a human-readable status message.
        """
        # We set the threshold overrides here just in case
        # it hasn't been done yet
        if self.FEMCurrentTripThreshold is not None:
            self.component_manager.initialize_fem_current_trip_thresholds(
                smartbox_id, self.FEMCurrentTripThreshold
            )
        if self.SBInputVoltageThresholds is not None:
            self.component_manager.initialize_sb_input_voltage_thresholds(
                smartbox_id, self.SBInputVoltageThresholds
            )
        self.component_manager.initialize_smartbox(smartbox_id)
        if self._simulation_mode == SimulationMode.FALSE:
            # The simulation does not support setting the filter constants
            # as there is no way to read them back
            if self.LowPassFilterCutoff is not None:
                self.component_manager.set_smartbox_low_pass_filters(
                    smartbox_id, self.LowPassFilterCutoff
                )
                self.component_manager.set_smartbox_low_pass_filters(
                    smartbox_id, self.LowPassFilterCutoff, True
                )
        return ([ResultCode.OK], ["InitializeSmartbox command requested."])

    SetSmartboxPortPowers_SCHEMA: Final = json.loads(
        importlib.resources.read_text(
            "ska_low_mccs_pasd.schemas.pasd_bus",
            "MccsPasdBus_SetSmartboxPortPowers.json",
        )
    )

    @stb.validators.validate_json_args
    @command(dtype_in=str, dtype_out="DevVarLongStringArray")
    def SetSmartboxPortPowers(
        self: MccsPasdBus,
        smartbox_number: int,
        port_powers: list[bool | None],
        stay_on_when_offline: bool,
    ) -> DevVarLongStringArrayType:
        # pylint: disable=line-too-long
        """
        Set a Smartbox's port powers.

        :param smartbox_number: number of the smartbox to be addressed.
        :param port_powers: the desired power for each port.
            True means powered on, False means off,
            None means no desired change
        :param stay_on_when_offline: whether any ports being turned on
            should remain on if communication with the MCCS is lost.

        This command takes as input a JSON string that conforms to the
        following schema:

        .. literalinclude:: /../../src/ska_low_mccs_pasd/schemas/pasd_bus/MccsPasdBus_SetSmartboxPortPowers.json
           :language: json

        :return: A tuple containing a result code and a human-readable status message.
        """  # noqa: E501
        self.component_manager.set_smartbox_port_powers(
            smartbox_number, port_powers, stay_on_when_offline
        )
        return ([ResultCode.OK], ["SetSmartboxPortPowers command requested."])

    SetSmartboxLowPassFilters_SCHEMA: Final = json.loads(
        importlib.resources.read_text(
            "ska_low_mccs_pasd.schemas.pasd_bus",
            "MccsPasdBus_SetSmartboxLowPassFilters.json",
        )
    )

    @stb.validators.validate_json_args
    @command(dtype_in=str, dtype_out="DevVarLongStringArray")
    def SetSmartboxLowPassFilters(
        self: MccsPasdBus,
        smartbox_number: int,
        cutoff: int,
        extra_sensors: bool = False,
    ) -> DevVarLongStringArrayType:
        # pylint: disable=line-too-long
        """
        Set a Smartbox's sensors' low pass filter constants.

        The given cut-off frequency is stored as the LowPassFilterCutoff property in the
        tango database. It is automatically written to all sensor registers of the FNDH
        and smartboxes after MccsPasdBus is initialised and set ONLINE, and after any of
        them are powered on or reset later.

        .. literalinclude:: /../../src/ska_low_mccs_pasd/schemas/pasd_bus/MccsPasdBus_SetSmartboxLowPassFilters.json
           :language: json

        :param smartbox_number: number of the smartbox to be addressed.
        :param cutoff: frequency of LPF to set.
        :param extra_sensors: write the constant to the extra sensors' registers
            after the LED status register.

        :return: A tuple containing a result code and a human-readable status message.
        """  # noqa: E501
        if self._simulation_mode == SimulationMode.TRUE:
            return (
                [ResultCode.NOT_ALLOWED],
                ["SetSmartboxLowPassFilters is not supported by the simulator"],
            )
        self.component_manager.set_smartbox_low_pass_filters(
            smartbox_number, cutoff, extra_sensors
        )
        self.LowPassFilterCutoff = cutoff
        return ([ResultCode.OK], ["SetSmartboxLowPassFilters command requested."])

    SetSmartboxLedPattern_SCHEMA: Final = json.loads(
        importlib.resources.read_text(
            "ska_low_mccs_pasd.schemas.pasd_bus",
            "MccsPasdBus_SetSmartboxLedPattern.json",
        )
    )

    @stb.validators.validate_json_args
    @command(dtype_in="str", dtype_out="DevVarLongStringArray")
    def SetSmartboxLedPattern(
        self: MccsPasdBus,
        smartbox_number: int,
        pattern: str,
    ) -> DevVarLongStringArrayType:
        # pylint: disable=line-too-long
        """
        Set a Smartbox's service LED pattern.

        .. literalinclude:: /../../src/ska_low_mccs_pasd/schemas/pasd_bus/MccsPasdBus_SetSmartboxLedPattern.json
           :language: json

        :param smartbox_number: id of the smartbox being addressed
        :param pattern: name of the pattern for the service LED

        :return: A tuple containing a result code and a human-readable status message.
        """  # noqa: E501
        self.component_manager.set_smartbox_led_pattern(smartbox_number, pattern)
        return ([ResultCode.OK], ["SetSmartboxLedPattern command requested."])

    ResetSmartboxPortBreaker_SCHEMA: Final = json.loads(
        importlib.resources.read_text(
            "ska_low_mccs_pasd.schemas.pasd_bus",
            "MccsPasdBus_ResetSmartboxPortBreaker.json",
        )
    )

    @stb.validators.validate_json_args
    @command(dtype_in=str, dtype_out="DevVarLongStringArray")
    def ResetSmartboxPortBreaker(
        self: MccsPasdBus,
        smartbox_number: int,
        port_number: int,
    ) -> DevVarLongStringArrayType:
        # pylint: disable=line-too-long
        """
        Reset a Smartbox's port's breaker.

        :param smartbox_number: number of the smartbox to be addressed.
        :param port_number: the number of the port whose breaker is

        .. literalinclude:: /../../src/ska_low_mccs_pasd/schemas/pasd_bus/MccsPasdBus_ResetSmartboxPortBreaker.json
           :language: json

        :return: A tuple containing a result code and a human-readable status message.
        """  # noqa: E501
        self.component_manager.reset_smartbox_port_breaker(smartbox_number, port_number)
        return ([ResultCode.OK], ["ResetSmartboxPortBreaker command requested."])

    @command(dtype_in="DevULong", dtype_out="DevVarLongStringArray")
    def ResetSmartboxAlarms(
        self: MccsPasdBus,
        smartbox_number: int,
    ) -> DevVarLongStringArrayType:
        """
        Reset a Smartbox alarms register.

        :param smartbox_number: number of the smartbox to be addressed.

        :return: A tuple containing a result code and a
            unique id to identify the command in the queue.
        """
        self.component_manager.reset_smartbox_alarms(smartbox_number)
        return ([ResultCode.OK], ["ResetSmartboxAlarms command requested."])

    @command(dtype_in="DevULong", dtype_out="DevVarLongStringArray")
    def ResetSmartboxWarnings(
        self: MccsPasdBus,
        smartbox_number: int,
    ) -> DevVarLongStringArrayType:
        """
        Reset a Smartbox warnings register.

        :param smartbox_number: number of the smartbox to be addressed

        :return: A tuple containing a result code and a
            unique id to identify the command in the queue.
        """
        self.component_manager.reset_smartbox_warnings(smartbox_number)
        return ([ResultCode.OK], ["ResetSmartboxWarnings command requested."])

    @command(dtype_out="DevVarLongStringArray")
    def ResetFnccStatus(self: MccsPasdBus) -> DevVarLongStringArrayType:
        """
        Reset the FNCC status register.

        :return: A tuple containing a result code and a
            unique id to identify the command in the queue.
        """
        self.component_manager.reset_fncc_status()
        return ([ResultCode.OK], ["ResetFnccStatus command requested."])

    @command(dtype_in="DevShort", dtype_out="DevVarStringArray")
    def GetPasdDeviceSubscriptions(
        self: MccsPasdBus,
        device_id: int,
    ) -> list[str]:
        """
        Get subscriptions for a particular pasd device.

        :param device_id: the id of the device
            we want to get subscriptions for.

        :return: The subscriptions for this device.
        """
        for controller in PasdData.CONTROLLERS_CONFIG.values():
            if controller.get("modbus_address") == device_id:
                subscriptions = [
                    controller["prefix"] + register["tango_attr_name"]
                    for register in controller["registers"].values()
                ]
                if device_id == PasdData.FNDH_DEVICE_ID:
                    subscriptions.append("fndhPortsStuckState")
                return subscriptions
        if device_id in self.connected_smartboxes:
            return [
                PasdData.CONTROLLERS_CONFIG["FNSC"]["prefix"]
                + str(device_id)
                + register["tango_attr_name"]
                for register in PasdData.CONTROLLERS_CONFIG["FNSC"][
                    "registers"
                ].values()
            ]
        return []

    def set_logging_level(self: MccsPasdBus, value: LoggingLevel) -> None:
        """
        Update logging level and explicitly set pymodbus logging level.

        :param value: Logging level for logger
        """
        super().set_logging_level(value)

        level_map = {
            LoggingLevel.OFF: logging.CRITICAL + 1,
            LoggingLevel.FATAL: logging.FATAL,
            LoggingLevel.ERROR: logging.ERROR,
            LoggingLevel.WARNING: logging.WARNING,
            LoggingLevel.INFO: logging.INFO,
            LoggingLevel.DEBUG: logging.DEBUG,
        }

        # Apply setting to pymodbus logging as well
        logging.getLogger("pymodbus.logging").setLevel(
            level_map[value]
            if self.EnablePyModbusLogging
            else level_map[LoggingLevel.OFF]
        )


def main(*args: str, **kwargs: str) -> int:  # pragma: no cover
    """
    Entry point for module.

    :param args: positional arguments
    :param kwargs: named arguments

    :return: exit code
    """
    return MccsPasdBus.run_server(args=args or None, **kwargs)


if __name__ == "__main__":
    main()
