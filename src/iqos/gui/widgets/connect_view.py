"""Connection view: scan, device list, connect."""

import asyncio

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..controller import DeviceController


class ConnectView(QWidget):
    connectRequested = Signal(str)

    def __init__(self, controller: DeviceController, parent=None):
        super().__init__(parent)
        self._ctrl = controller
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("<h2>Connetti un device IQOS</h2>"))

        row = QHBoxLayout()
        self._scan_btn = QPushButton("Scan")
        self._connect_btn = QPushButton("Connetti")
        self._connect_btn.setEnabled(False)
        row.addWidget(self._scan_btn)
        row.addWidget(self._connect_btn)
        row.addStretch()
        layout.addLayout(row)

        self._list = QListWidget()
        layout.addWidget(self._list)
        self._status = QLabel("")
        layout.addWidget(self._status)

        self._scan_btn.clicked.connect(lambda: asyncio.ensure_future(self._do_scan()))
        self._connect_btn.clicked.connect(self._emit_connect)
        self._list.itemSelectionChanged.connect(
            lambda: self._connect_btn.setEnabled(self._list.currentItem() is not None)
        )
        self._list.itemDoubleClicked.connect(lambda _item: self._emit_connect())
        controller.scanFinished.connect(self._fill)
        controller.busy.connect(lambda b: self._scan_btn.setEnabled(not b))
        controller.error.connect(lambda msg: self._status.setText(msg))

        self._populate_saved()

    def _populate_saved(self) -> None:
        from ...config import Config

        try:
            cfg = Config().load()
        except ValueError:
            return
        for label, entry in cfg.devices.items():
            target = entry.address if entry.transport == "ble" and entry.address else "usb"
            item = QListWidgetItem(f"[salvato] {label}: {entry.model} ({entry.transport})")
            item.setData(256, target)
            self._list.addItem(item)

    async def _do_scan(self) -> None:
        self._status.setText("scansione in corso…")
        await self._ctrl.scan()

    def _fill(self, found: list) -> None:
        self._status.setText(f"{len(found)} device trovati" if found else "nessun device trovato")
        for dev in found:
            name = dev.get("name") or ""
            item = QListWidgetItem(f"{dev['transport']}: {dev['address']} {name}".rstrip())
            item.setData(256, dev["address"] if dev["transport"] == "ble" else "usb")
            self._list.addItem(item)

    def _emit_connect(self) -> None:
        item = self._list.currentItem()
        if item is not None:
            self.connectRequested.emit(item.data(256))
