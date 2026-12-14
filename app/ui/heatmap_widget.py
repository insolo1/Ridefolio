from __future__ import annotations

import shutil
import subprocess
import sys
import time

from PyQt5.QtCore import QThread, QUrl, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QPainter, QPixmap
from PyQt5.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.core.config import COLORS, DATA_DIR, FONT_FAMILY, HEATMAP_PATH
from app.core.database import RideDatabase
from app.core.heatmap_builder import build_heatmap
from app.core.map_renderer import MAP_PREVIEW_PATH, build_preview

PROBE_CODE = """
import sys
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication
QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
app = QApplication([])
from PyQt5.QtWebEngineWidgets import QWebEngineView
view = QWebEngineView()
view.resize(320, 240)
view.show()
app.processEvents()
print("WEBENGINE_OK")
sys.exit(0)
"""


class WebEngineProbe(QThread):
    ok = pyqtSignal(bool, str)

    def run(self) -> None:
        flags = 0
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            flags = getattr(subprocess, "CREATE_NO_WINDOW")
        try:
            result = subprocess.run(
                [sys.executable, "-c", PROBE_CODE],
                timeout=30,
                capture_output=True,
                creationflags=flags,
            )
            good = result.returncode == 0 and b"WEBENGINE_OK" in result.stdout
            detail = "" if good else (result.stderr or b"").decode("utf-8", "replace")[-400:]
            self.ok.emit(good, detail)
        except Exception as exc:
            self.ok.emit(False, str(exc))


class MapImageView(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pix: QPixmap | None = None
        self.setMinimumSize(480, 360)

    def set_pixmap(self, pix: QPixmap) -> None:
        self._pix = pix
        self.update()

    def has_pixmap(self) -> bool:
        return self._pix is not None

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(COLORS["bg"]))
        if self._pix is None:
            p.setPen(QColor(COLORS["muted"]))
            p.drawText(
                self.rect(),
                Qt.AlignCenter,
                "Карта ещё не построена.\nЗагрузите GPX или завершите тренировку.",
            )
            return
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        scaled = self._pix.scaled(
            self.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
        x = (self.width() - scaled.width()) // 2
        y = (self.height() - scaled.height()) // 2
        p.drawPixmap(x, y, scaled)
        p.end()


class HeatmapWidget(QWidget):
    load_gpx_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self._view = None
        self._web_error: str | None = None
        self._probe: WebEngineProbe | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(14)

        toolbar = QFrame()
        toolbar.setObjectName("card")
        lay = QHBoxLayout(toolbar)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(10)

        self.btn_load = QPushButton("Загрузить GPX маршрут")
        self.btn_load.setObjectName("primary")
        self.btn_load.clicked.connect(self.load_gpx_requested.emit)
        lay.addWidget(self.btn_load)

        self.btn_refresh = QPushButton("Обновить карту")
        self.btn_refresh.clicked.connect(self.refresh_map)
        lay.addWidget(self.btn_refresh)

        self.btn_export = QPushButton("Экспорт HTML")
        self.btn_export.clicked.connect(self._on_export)
        lay.addWidget(self.btn_export)

        self.btn_clear = QPushButton("Очистить историю")
        self.btn_clear.clicked.connect(self._on_clear)
        lay.addWidget(self.btn_clear)

        self.chk_interactive = QCheckBox("Интерактивная карта (WebEngine)")
        self.chk_interactive.setFont(QFont(FONT_FAMILY, 10))
        self.chk_interactive.setStyleSheet(
            f"color: {COLORS['muted']}; padding: 6px;"
        )
        self.chk_interactive.toggled.connect(self._on_toggle_interactive)
        lay.addWidget(self.chk_interactive)

        lay.addStretch(1)

        self.l_count = QLabel("Поездок в истории: 0")
        self.l_count.setFont(QFont(FONT_FAMILY, 11))
        self.l_count.setStyleSheet(f"color: {COLORS['muted']};")
        lay.addWidget(self.l_count)

        root.addWidget(toolbar)

        self._holder = QVBoxLayout()
        self._image_view = MapImageView()
        self._image_view.setStyleSheet(
            f"border: 1px solid {COLORS['border']}; border-radius: 12px;"
        )
        self._holder.addWidget(self._image_view)
        root.addLayout(self._holder, 1)

    def _ensure_view(self):
        if self._view:
            return self._view
        if self._web_error:
            return None
        try:
            from PyQt5.QtWebEngineWidgets import QWebEngineView

            self._view = QWebEngineView(self)
            try:
                self._view.page().setBackgroundColor(QColor(COLORS["bg"]))
            except Exception:
                pass
            self._holder.addWidget(self._view)
            self._image_view.hide()
        except Exception as exc:
            self._web_error = str(exc)
        return self._view

    def refresh_map(self) -> None:
        try:
            count, html_path = build_heatmap()
            build_preview()
        except Exception as exc:
            self._show_error(f"Не удалось построить тепловую карту:\n{exc}")
            return
        self.l_count.setText(f"Поездок в истории: {count}")
        if self.chk_interactive.isChecked():
            view = self._ensure_view()
            if view is not None:
                url = QUrl.fromLocalFile(html_path)
                url.setQuery(f"v={int(time.time() * 1000)}")
                view.setUrl(url)
                return
        self._show_image()

    def _show_image(self) -> None:
        pix = QPixmap(str(MAP_PREVIEW_PATH))
        if not pix.isNull():
            self._image_view.set_pixmap(pix)
            self._image_view.show()
            if self._view is not None:
                self._view.hide()

    def _on_toggle_interactive(self, checked: bool) -> None:
        if not checked:
            self._show_image()
            return
        if self._view is not None:
            self.refresh_map()
            return
        if self._probe is not None and self._probe.isRunning():
            return
        self.l_count.setText("Проверка WebEngine…")
        self._probe = WebEngineProbe(self)
        self._probe.ok.connect(self._on_probe_done)
        self._probe.start()

    def _on_probe_done(self, good: bool, detail: str) -> None:
        if good:
            self.refresh_map()
        else:
            self.chk_interactive.setChecked(False)
            self._show_error(
                "Интерактивный режим недоступен на этой системе "
                "(WebEngine не запускается).\n"
                "Используется статичная карта. Файл для экспорта всё равно "
                f"создаётся.\n\nДетали: {detail}"
            )

    def _on_export(self) -> None:
        if not HEATMAP_PATH.exists():
            self.refresh_map()
            if not HEATMAP_PATH.exists():
                self._show_error("Сначала постройте тепловую карту.")
                return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Экспорт тепловой карты",
            str(DATA_DIR / "heatmap.html"),
            "HTML файлы (*.html)",
        )
        if not path:
            return
        try:
            shutil.copyfile(HEATMAP_PATH, path)
            self.l_count.setText("Экспортировано: " + path)
        except Exception as exc:
            self._show_error(f"Ошибка экспорта:\n{exc}")

    def _on_clear(self) -> None:
        answer = QMessageBox.question(
            self,
            "Очистить историю",
            "Удалить все сохранённые поездки и перестроить тепловую карту?",
        )
        if answer != QMessageBox.Yes:
            return
        RideDatabase.clear_all()
        self.refresh_map()

    def _show_error(self, text: str) -> None:
        if self.isVisible():
            QMessageBox.warning(self, "Ridefolio", text)
        else:
            print(text)