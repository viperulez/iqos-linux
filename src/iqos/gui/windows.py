"""Main window: stacks the connection and panel views."""

import asyncio

from PySide6.QtWidgets import QStackedWidget

from .controller import DeviceController
from .widgets.connect_view import ConnectView
from .widgets.panel_view import PanelView


class MainWindow(QStackedWidget):
    def __init__(self, controller: DeviceController | None = None):
        super().__init__()
        self.setWindowTitle("IQOS")
        self.resize(560, 520)
        self.controller = controller or DeviceController()

        self._connect_view = ConnectView(self.controller)
        self._panel_view = PanelView(self.controller)
        self.addWidget(self._connect_view)
        self.addWidget(self._panel_view)

        self._connect_view.connectRequested.connect(
            lambda target: asyncio.ensure_future(self.controller.connect(target))
        )
        self._panel_view.disconnectRequested.connect(
            lambda: asyncio.ensure_future(self._disconnect())
        )
        self.controller.connected.connect(lambda _m: self.setCurrentWidget(self._panel_view))
        self.controller.disconnected.connect(lambda: self.setCurrentWidget(self._connect_view))

    async def _disconnect(self) -> None:
        self._panel_view.stop()
        await self.controller.disconnect()
