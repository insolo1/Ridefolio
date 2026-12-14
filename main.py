import sys

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

from app.core.config import ensure_dirs
from app.ui.dark_theme import apply_matplotlib_style, apply_theme
from app.ui.main_window import MainWindow


def main() -> int:
    ensure_dirs()
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
    app = QApplication(sys.argv)
    app.setApplicationName("Ridefolio")
    app.setOrganizationName("DIY")
    apply_theme(app)
    apply_matplotlib_style()
    window = MainWindow()
    window.resize(1320, 860)
    window.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())