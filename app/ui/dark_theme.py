from __future__ import annotations

from PyQt5.QtWidgets import QApplication

from app.core.config import COLORS

QSS = f"""
QMainWindow, QDialog, #page {{ background: {COLORS["bg"]}; }}

QTabWidget::pane {{
    border: 1px solid {COLORS["border"]};
    border-radius: 8px;
    background: {COLORS["bg"]};
    top: -1px;
}}
QTabBar::tab {{
    background: {COLORS["card"]};
    color: {COLORS["muted"]};
    padding: 9px 20px;
    margin-right: 4px;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
}}
QTabBar::tab:selected {{
    color: {COLORS["text"]};
    background: #1c2330;
    border-top: 2px solid {COLORS["accent"]};
}}
QTabBar::tab:hover:!selected {{ color: {COLORS["text"]}; }}

QFrame#card, QFrame#statCard {{
    background: {COLORS["card"]};
    border: 1px solid {COLORS["border"]};
    border-radius: 12px;
}}

QPushButton {{
    background: #21262d;
    border: 1px solid {COLORS["border_hover"]};
    border-radius: 8px;
    padding: 9px 18px;
    color: {COLORS["text"]};
    font-weight: 600;
}}
QPushButton:hover {{ background: #2a3140; border-color: {COLORS["blue"]}; }}
QPushButton:pressed {{ background: #1b2027; }}
QPushButton:disabled {{
    color: #6e7681;
    background: #161b22;
    border-color: {COLORS["border"]};
}}
QPushButton#primary {{
    background: {COLORS["accent"]};
    border: none;
    color: #ffffff;
}}
QPushButton#primary:hover {{ background: {COLORS["accent_hover"]}; }}
QPushButton#success {{ background: #238636; border: none; color: #ffffff; }}
QPushButton#success:hover {{ background: #2ea043; }}

QLabel {{ color: {COLORS["text"]}; }}

QLineEdit, QDoubleSpinBox, QSpinBox {{
    background: {COLORS["bg"]};
    color: {COLORS["text"]};
    border: 1px solid {COLORS["border_hover"]};
    border-radius: 8px;
    padding: 8px 10px;
    selection-background-color: {COLORS["accent"]};
    selection-color: #ffffff;
}}
QLineEdit:focus, QDoubleSpinBox:focus, QSpinBox:focus {{ border-color: {COLORS["blue"]}; }}
QLineEdit:disabled, QDoubleSpinBox:disabled, QSpinBox:disabled {{
    color: {COLORS["muted"]};
    background: #12161c;
}}
QDoubleSpinBox::up-button, QSpinBox::up-button,
QDoubleSpinBox::down-button, QSpinBox::down-button {{
    background: #21262d;
    width: 18px;
    border: none;
}}
QDoubleSpinBox::up-button:hover, QSpinBox::up-button:hover,
QDoubleSpinBox::down-button:hover, QSpinBox::down-button:hover {{
    background: #2a3140;
}}

QCheckBox, QRadioButton {{
    color: {COLORS["text"]};
    spacing: 8px;
}}

QComboBox {{
    background: {COLORS["bg"]};
    color: {COLORS["text"]};
    border: 1px solid {COLORS["border_hover"]};
    border-radius: 8px;
    padding: 7px 10px;
}}
QComboBox:focus {{ border-color: {COLORS["blue"]}; }}
QComboBox QAbstractItemView {{
    background: {COLORS["card"]};
    color: {COLORS["text"]};
    selection-background-color: #21262d;
    selection-color: {COLORS["text"]};
    border: 1px solid {COLORS["border"]};
}}

QProgressBar {{
    background: {COLORS["bg"]};
    border: 1px solid {COLORS["border"]};
    border-radius: 6px;
    height: 10px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{
    border-radius: 5px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 {COLORS["accent"]}, stop:1 {COLORS["green"]});
}}

QStatusBar {{ background: {COLORS["card"]}; color: {COLORS["muted"]}; }}
QStatusBar::item {{ border: none; }}

QMenuBar {{
    background: {COLORS["card"]};
    color: {COLORS["text"]};
    border-bottom: 1px solid {COLORS["border"]};
}}
QMenuBar::item:selected {{ background: #21262d; }}
QMenu {{ background: {COLORS["card"]}; border: 1px solid {COLORS["border"]}; }}
QMenu::item {{ padding: 6px 22px; }}
QMenu::item:selected {{ background: #21262d; }}

QToolTip {{
    background: {COLORS["card"]};
    color: {COLORS["text"]};
    border: 1px solid {COLORS["border"]};
}}

QScrollBar:vertical {{ background: {COLORS["bg"]}; width: 10px; }}
QScrollBar::handle:vertical {{ background: #30363d; border-radius: 5px; min-height: 30px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
"""


def apply_theme(app: QApplication) -> None:
    app.setStyleSheet(QSS)


def apply_matplotlib_style() -> None:
    from matplotlib import rcParams

    rcParams["figure.facecolor"] = COLORS["bg"]
    rcParams["savefig.facecolor"] = COLORS["bg"]
    rcParams["axes.facecolor"] = COLORS["bg"]
    rcParams["axes.edgecolor"] = "#30363d"
    rcParams["axes.labelcolor"] = COLORS["muted"]
    rcParams["text.color"] = COLORS["text"]
    rcParams["xtick.color"] = COLORS["muted"]
    rcParams["ytick.color"] = COLORS["muted"]
    rcParams["grid.color"] = COLORS["border"]
    rcParams["grid.alpha"] = 0.7
    rcParams["grid.linewidth"] = 0.7
    rcParams["axes.grid"] = True
    rcParams["axes.spines.top"] = False
    rcParams["axes.spines.right"] = False
    rcParams["font.family"] = "DejaVu Sans"
    rcParams["font.size"] = 10