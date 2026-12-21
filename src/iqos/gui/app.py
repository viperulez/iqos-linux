"""Entry point: QApplication + qasync event loop."""

import asyncio
import sys


def main() -> int:
    from PySide6.QtWidgets import QApplication
    import qasync

    from .windows import MainWindow

    app = QApplication.instance() or QApplication(sys.argv)
    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)

    window = MainWindow()
    window.show()

    with loop:
        loop.run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
