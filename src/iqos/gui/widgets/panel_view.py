"""Control panel: read-only state plus safe settings."""

import asyncio

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...protocol import commands as cmds
from ..controller import DeviceController
from ..models import StateSnapshot

VIB_FLAGS = [("heating_start", "Heating"), ("starting_to_use", "Starting"),
             ("puff_end", "Puff end"), ("manually_terminated", "Terminated")]


def _spawn(coro):
    """Schedule a coroutine only when an event loop is running (no-op in tests)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        coro.close()
        return
    asyncio.ensure_future(coro)


class PanelView(QWidget):
    disconnectRequested = Signal()

    def __init__(self, controller: DeviceController, parent=None):
        super().__init__(parent)
        self._ctrl = controller
        root = QVBoxLayout(self)

        header = QHBoxLayout()
        self._title = QLabel("<h2>—</h2>")
        header.addWidget(self._title)
        header.addStretch()
        self._experimental = QCheckBox("Mostra funzioni sperimentali")
        self._disconnect = QPushButton("Disconnetti")
        header.addWidget(self._experimental)
        header.addWidget(self._disconnect)
        root.addLayout(header)

        # state group
        state_box = QGroupBox("Stato")
        self._state_form = QFormLayout(state_box)
        self._state_labels: dict[str, QLabel] = {}
        for key, caption in [("battery", "Batteria"), ("diagnosis", "Diagnostica"),
                             ("firmware", "Firmware"), ("time", "Orario device"),
                             ("status", "Stato holder")]:
            lab = QLabel("—")
            lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self._state_labels[key] = lab
            self._state_form.addRow(caption + ":", lab)
        refresh = QPushButton("Aggiorna")
        self._state_form.addRow(refresh)
        root.addWidget(state_box)

        # settings group
        set_box = QGroupBox("Impostazioni")
        set_layout = QVBoxLayout(set_box)
        bright_row = QHBoxLayout()
        bright_row.addWidget(QLabel("Luminosità:"))
        self._bright_btns = {}
        for name, level in [("Low", 0x1E), ("Medium", 0x3C), ("High", 0x64)]:
            b = QPushButton(name)
            b.setCheckable(True)
            b.clicked.connect(lambda _c, lv=level: asyncio.ensure_future(self._ctrl.apply_brightness(lv)))
            self._bright_btns[level] = b
            bright_row.addWidget(b)
        bright_row.addStretch()
        set_layout.addLayout(bright_row)

        vib_row = QHBoxLayout()
        vib_row.addWidget(QLabel("Vibrazione:"))
        self._vib_checks = {}
        for attr, caption in VIB_FLAGS:
            c = QCheckBox(caption)
            c.clicked.connect(lambda _c: asyncio.ensure_future(self._apply_vibration()))
            self._vib_checks[attr] = c
            vib_row.addWidget(c)
        set_layout.addLayout(vib_row)

        lock_row = QHBoxLayout()
        self._lock_btn = QPushButton("Lock")
        self._unlock_btn = QPushButton("Unlock")
        self._lock_btn.clicked.connect(lambda: asyncio.ensure_future(self._ctrl.apply_lock(True)))
        self._unlock_btn.clicked.connect(lambda: asyncio.ensure_future(self._ctrl.apply_lock(False)))
        self._find_btn = QPushButton("Find My (10s)")
        self._find_btn.clicked.connect(lambda: asyncio.ensure_future(self._ctrl.find(10)))
        lock_row.addWidget(self._lock_btn)
        lock_row.addWidget(self._unlock_btn)
        lock_row.addWidget(self._find_btn)
        lock_row.addStretch()
        set_layout.addLayout(lock_row)
        root.addWidget(set_box)

        # experimental section (hidden until the toggle is on)
        self._exp_box = QGroupBox("Funzioni sperimentali (ILUMA i)")
        exp_layout = QVBoxLayout(self._exp_box)
        for label, kind, options in [
            ("FlexBattery:", "flexbattery", [("Performance", "performance"), ("Eco", "eco")]),
            ("AutoStart:", "autostart", [("On", "on"), ("Off", "off")]),
            ("Pause:", "pause", [("On", "on"), ("Off", "off")]),
            ("Smart Gesture (solo scrittura):", "gesture", [("On", "on"), ("Off", "off")]),
        ]:
            row = QHBoxLayout()
            row.addWidget(QLabel(label))
            for caption, value in options:
                b = QPushButton(caption)
                b.clicked.connect(
                    lambda _c, k=kind, v=value: _spawn(self._ctrl.apply_feature_like(k, v))
                )
                row.addWidget(b)
            row.addStretch()
            exp_layout.addLayout(row)
        self._exp_box.setVisible(False)
        root.addWidget(self._exp_box)

        self._status_bar = QLabel("")
        root.addWidget(self._status_bar)

        # wiring
        refresh.clicked.connect(lambda: asyncio.ensure_future(self._ctrl.refresh_state()))
        self._disconnect.clicked.connect(self.disconnectRequested.emit)
        self._experimental.toggled.connect(self._ctrl.set_experimental)
        self._experimental.toggled.connect(self._exp_box.setVisible)
        controller.connected.connect(self._on_connected)
        controller.stateUpdated.connect(self._on_state)
        controller.batteryUpdated.connect(self._on_battery)
        controller.settingApplied.connect(self._on_applied)
        controller.error.connect(lambda m: self._status_bar.setText(f"⚠ {m}"))

        self._battery_timer = QTimer(self)
        self._battery_timer.setInterval(10_000)
        self._battery_timer.timeout.connect(lambda: _spawn(self._ctrl.refresh_battery()))

    def _on_connected(self, model) -> None:
        holder = f" + {self._ctrl.device.holder.name}" if self._ctrl.device and self._ctrl.device.holder else ""
        self._title.setText(f"<h2>{model.name}{holder}</h2>")
        self._battery_timer.start()
        _spawn(self._ctrl.refresh_state())

    def stop(self) -> None:
        self._battery_timer.stop()

    async def _apply_vibration(self) -> None:
        vib = cmds.Vibration(**{attr: c.isChecked() for attr, c in self._vib_checks.items()})
        await self._ctrl.apply_vibration(vib)

    def _on_battery(self, mv) -> None:
        if mv is not None:
            self._state_labels["battery"].setText(f"{mv/1000:.3f} V")

    def _on_state(self, snap: StateSnapshot) -> None:
        if snap.battery_mv is not None:
            pct = f" ({snap.battery_percent}%)" if snap.battery_percent is not None else ""
            self._state_labels["battery"].setText(f"{snap.battery_mv/1000:.3f} V{pct}")
        if snap.holder_status is not None:
            self._state_labels["status"].setText(
                f"stati {list(snap.holder_status.states)} (raw {snap.holder_status.raw})"
            )
        if snap.diagnosis is not None:
            self._state_labels["diagnosis"].setText(str(snap.diagnosis.to_dict()))
        if snap.fw_charger is not None or snap.fw_holder is not None:
            parts = []
            if snap.fw_charger is not None:
                parts.append(f"charger {snap.fw_charger}")
            if snap.fw_holder is not None:
                parts.append(f"holder {snap.fw_holder}")
            self._state_labels["firmware"].setText(" · ".join(parts))
        if snap.device_time is not None:
            self._state_labels["time"].setText(snap.device_time)
        if snap.brightness is not None:
            for level, b in self._bright_btns.items():
                b.setChecked(level == snap.brightness)
        if snap.vibration is not None:
            for attr, c in self._vib_checks.items():
                c.setChecked(getattr(snap.vibration, attr))
        if snap.locked is not None:
            self._lock_btn.setEnabled(not snap.locked)
            self._unlock_btn.setEnabled(snap.locked)
        if snap.errors:
            self._status_bar.setText("⚠ " + "; ".join(f"{k}: {v}" for k, v in snap.errors.items()))
        else:
            self._status_bar.setText("")

    def _on_applied(self, name: str, result) -> None:
        self._status_bar.setText(f"✓ {name} applicato")
