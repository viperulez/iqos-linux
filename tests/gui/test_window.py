"""Headless smoke tests: the window and views build and switch without a display."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from iqos.gui.controller import DeviceController  # noqa: E402
from iqos.gui.models import StateSnapshot  # noqa: E402
from iqos.gui.windows import MainWindow  # noqa: E402
from iqos.protocol import commands as cmds  # noqa: E402
from iqos.protocol.models import Family, Model, Role  # noqa: E402
from iqos.transport.mock import MockTransport  # noqa: E402

ILUMA = Model("P1V40M", "IQOS ILUMA", Family.ILUMA, Role.CHARGER)


@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication([])


def test_window_builds_and_starts_on_connect_view(qapp):
    w = MainWindow(DeviceController(transport_factory=lambda t: MockTransport()))
    assert w.count() == 2
    assert w.currentWidget() is w._connect_view


def test_panel_renders_snapshot_without_crash(qapp):
    ctrl = DeviceController(transport_factory=lambda t: MockTransport())
    w = MainWindow(ctrl)
    snap = StateSnapshot.from_results(
        ILUMA, None,
        {"holder.voltage": cmds.Voltage(3720), "brightness.charger.get": cmds.Brightness(0x3C),
         "lock.get": cmds.LockState(False, "00000000")},
        errors={"diagnosis.telemetry": "not supported"},
    )
    w._panel_view._on_state(snap)
    assert "3.7" in w._panel_view._state_labels["battery"].text()
    assert w._panel_view._bright_btns[0x3C].isChecked()


def test_connected_switches_to_panel(qapp):
    ctrl = DeviceController(transport_factory=lambda t: MockTransport())
    w = MainWindow(ctrl)
    ctrl.connected.emit(ILUMA)
    assert w.currentWidget() is w._panel_view
    w._panel_view.stop()
