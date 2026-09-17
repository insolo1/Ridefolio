from __future__ import annotations

from PyQt5.QtCore import QThread, pyqtSignal
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QFileDialog,
    QMainWindow,
    QMessageBox,
    QTabWidget,
)

from app.core.config import APP_NAME, FONT_FAMILY
from app.core.database import RideDatabase
from app.core.gpx_service import parse_gpx
from app.ui.heatmap_widget import HeatmapWidget
from app.ui.stats_widget import StatsWidget
from app.ui.training_widget import TrainingWidget


class GpxLoadThread(QThread):
    done = pyqtSignal(int)
    failed = pyqtSignal(str)

    def __init__(self, path: str, parent=None) -> None:
        super().__init__(parent)
        self._path = path

    def run(self) -> None:
        try:
            ride = parse_gpx(self._path)
            ride_id = RideDatabase.add_ride(ride)
            self.done.emit(ride_id)
        except Exception as exc:
            self.failed.emit(str(exc))


class MainWindow(QMainWindow):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME} — локальный велокомпьютер и аналитика")
        self.setMinimumSize(1160, 760)
        RideDatabase.init()

        self._thread: GpxLoadThread | None = None

        self.tabs = QTabWidget()
        tab_font = QFont(FONT_FAMILY, 10)
        tab_font.setBold(True)
        self.tabs.tabBar().setFont(tab_font)
        self.tabs.tabBar().setExpanding(False)
        self.training_tab = TrainingWidget()
        self.heatmap_tab = HeatmapWidget()
        self.stats_tab = StatsWidget()
        self.tabs.addTab(self.training_tab, "Тренировка")
        self.tabs.addTab(self.heatmap_tab, "Треки и тепловая карта")
        self.tabs.addTab(self.stats_tab, "Аналитика")
        self.setCentralWidget(self.tabs)

        self.training_tab.ride_finished.connect(self._on_ride_finished)
        self.heatmap_tab.load_gpx_requested.connect(self._choose_and_parse_gpx)

        self._build_menu()
        self.statusBar().showMessage("Готово. Тепловая карта: вкладка «Треки и тепловая карта»")

    def _build_menu(self) -> None:
        file_menu = self.menuBar().addMenu("&Файл")
        load_action = file_menu.addAction("Загрузить GPX маршрут...")
        load_action.setShortcut("Ctrl+O")
        load_action.triggered.connect(self._choose_and_parse_gpx)
        export_action = file_menu.addAction("Экспорт тепловой карты (HTML)...")
        export_action.triggered.connect(self.heatmap_tab._on_export)
        file_menu.addSeparator()
        quit_action = file_menu.addAction("Выход")
        quit_action.setShortcut("Ctrl+Q")
        quit_action.triggered.connect(self.close)

        help_menu = self.menuBar().addMenu("&Справка")
        about_action = help_menu.addAction("О программе")
        about_action.triggered.connect(self._show_about)

    def _show_about(self) -> None:
        QMessageBox.about(
            self,
            "О программе",
            f"<b>{APP_NAME}</b> — локальный велокомпьютер и аналитический дашборд.<br><br>"
            "Библиотеки: PyQt5, PyQtWebEngine, gpxpy, folium, matplotlib, SQLite.<br>"
            "Работает полностью офлайн. История поездок хранится в data/rides.db.",
        )

    def _choose_and_parse_gpx(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите GPX-файл",
            "",
            "GPX файлы (*.gpx);;Все файлы (*)",
        )
        if not path:
            return
        if self._thread is not None and self._thread.isRunning():
            QMessageBox.warning(self, APP_NAME, "Файл уже загружается, подождите.")
            return
        self.statusBar().showMessage("Загрузка GPX-файла...")
        self._thread = GpxLoadThread(path, self)
        self._thread.done.connect(self._on_gpx_loaded)
        self._thread.failed.connect(self._on_gpx_failed)
        self._thread.start()

    def _on_gpx_loaded(self, ride_id: int) -> None:
        ride = RideDatabase.load_ride(ride_id)
        if ride is not None:
            self.stats_tab.show_ride(ride)
            self.statusBar().showMessage(
                f"Маршрут «{ride.name}» загружен, точек: {len(ride.points)}", 6000
            )
        self.heatmap_tab.refresh_map()
        self.tabs.setCurrentWidget(self.stats_tab)

    def _on_gpx_failed(self, message: str) -> None:
        self.statusBar().showMessage("Ошибка загрузки GPX", 5000)
        QMessageBox.warning(self, "Ошибка GPX", message)

    def _on_ride_finished(self, ride) -> None:
        self.stats_tab.show_ride(ride)
        self.heatmap_tab.refresh_map()
        self.tabs.setCurrentWidget(self.stats_tab)

    def closeEvent(self, event) -> None:
        if self._thread is not None and self._thread.isRunning():
            self._thread.wait(3000)
        super().closeEvent(event)