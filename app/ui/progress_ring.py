from __future__ import annotations

from PyQt5.QtCore import QRectF, Qt
from PyQt5.QtGui import QColor, QFont, QPainter, QPen
from PyQt5.QtWidgets import QWidget

from app.core.config import COLORS, FONT_FAMILY


class ProgressRing(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(330, 330)
        self.setMinimumSize(330, 330)
        self._percent = 0.0
        self._title = "Цель тренировки"
        self._subtitle = "50 км"

    def set_percent(self, percent: float) -> None:
        self._percent = max(0.0, min(100.0, percent))
        self.update()

    def set_labels(self, title: str, subtitle: str) -> None:
        self._title = title
        self._subtitle = subtitle
        self.update()

    @staticmethod
    def _ring_color(percent: float) -> QColor:
        t = max(0.0, min(1.0, percent / 100.0))
        r = int(230 + (63 - 230) * t)
        g = int(45 + (185 - 45) * t)
        b = int(85 + (80 - 85) * t)
        return QColor(r, g, b)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        margin = 26
        side = self.width() - 2 * margin
        rect = QRectF(margin, margin, side, side)

        pen = QPen(QColor(COLORS["border"]), 15, Qt.SolidLine, Qt.RoundCap)
        p.setPen(pen)
        p.drawEllipse(rect)

        if self._percent > 0.2:
            pen = QPen(self._ring_color(self._percent), 15, Qt.SolidLine, Qt.RoundCap)
            p.setPen(pen)
            span = int(-self._percent / 100.0 * 360 * 16)
            p.drawArc(rect, 90 * 16, span)

        cx = self.width() / 2.0
        cy = self.height() / 2.0

        p.setPen(QColor(COLORS["muted"]))
        title_font = QFont(FONT_FAMILY, 12)
        title_font.setLetterSpacing(QFont.AbsoluteSpacing, 0.5)
        p.setFont(title_font)
        p.drawText(QRectF(0, cy - 60, self.width(), 30), Qt.AlignCenter, self._title)

        p.setPen(QColor(COLORS["text"]))
        pct_font = QFont(FONT_FAMILY, 42, QFont.Bold)
        p.setFont(pct_font)
        p.drawText(
            QRectF(0, cy - 14, self.width(), 62), Qt.AlignCenter, f"{self._percent:.0f}%"
        )

        p.setPen(QColor(COLORS["blue"]))
        p.setFont(QFont(FONT_FAMILY, 13))
        p.drawText(QRectF(0, cy + 48, self.width(), 26), Qt.AlignCenter, self._subtitle)

        p.end()