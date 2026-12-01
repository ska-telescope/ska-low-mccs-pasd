# -*- coding: utf-8 -*-
#
# This file is part of the SKA Low MCCS project
#
#
# Distributed under the terms of the BSD 3-clause new license.
# See LICENSE for more info.
"""
This module contains pytest fixtures other test setups.

These are common to all ska-low-mccs tests: unit, integration and
functional (BDD).
"""
from __future__ import annotations

import logging
import os
from typing import Any, Final

import pytest
import tango

MAX_NUMBER_OF_SMARTBOXES_PER_STATION: Final = 24
NUMBER_OF_ANTENNAS: Final = 256
NUMBER_OF_SMARTBOX_PORTS: Final = 12
NUMBER_OF_FNDH_PORTS: Final = 28
FEM_CURRENT_TRIP_THRESHOLD: Final = 496
INPUT_VOLTAGE_THRESHOLDS: Final = [50.0, 49.0, 45.0, 40.0]


def pytest_sessionstart(session: pytest.Session) -> None:
    """
    Pytest hook; prints info about tango version.

    :param session: a pytest Session object
    """
    print(tango.utils.info())


@pytest.fixture(name="pasd_config_path", scope="session")
def pasd_config_path_fixture() -> str:
    """
    Return the path to the PaSD configuration file to be used in these tests.

    :return: path to the PaSD configuration file to be used in these tests.
    """
    return "tests/data/pasd_configuration.yaml"


@pytest.fixture(scope="session", name="logger")
def logger_fixture() -> logging.Logger:
    """
    Fixture that returns a default logger.

    The logger will be set to DEBUG level, as befits testing.

    :returns: a logger.
    """
    debug_logger = logging.getLogger()
    debug_logger.setLevel(logging.DEBUG)
    return debug_logger


@pytest.fixture(name="station_label")
def station_label_fixture() -> str | None:
    """
    Return the name of the station under test.

    :return: the name of the station under test.
    """
    return os.environ.get("STATION_LABEL") or "ci-1"


# The PaSD bus polls one device every 0.1 s, round-robin over the FNDH, the FNCC
# and up to 24 smartboxes, so one round takes about 2.6 s. A window longer than
# that lets every polled device be read at least once.
NO_EVENT_WINDOW: Final = 3.0


def assert_no_event_within(callback: Any, window: float = NO_EVENT_WINDOW) -> None:
    """
    Assert that a mock callback is not called within a short window.

    ``assert_not_called`` waits for the full timeout of the callback group,
    which is 26 to 45 seconds in these tests. This waits for ``window`` only.
    ska-tango-testing has no public per-call timeout, so this sets both
    timeouts it uses for the duration of the check. The callback's view sets
    the overall deadline, and the shared item group sets each blocking read
    from the event queue.

    :param callback: a callback from a ``MockCallableGroup`` or a
        ``MockTangoEventCallbackGroup``
    :param window: time in seconds to wait for a call
    """
    callable_ = getattr(callback, "_callable", callback)
    view = callable_._consumer_view._iterable
    item_group = view._item_group
    timeouts = (view._timeout, item_group._timeout)
    view._timeout = item_group._timeout = window  # pylint: disable=protected-access
    try:
        callback.assert_not_called()
    finally:
        view._timeout, item_group._timeout = timeouts
