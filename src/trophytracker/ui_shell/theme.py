"""Shared desktop palette, typography and semantic widget styling."""
import logging
from pathlib import Path

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

COLORS = {
    "background": "#14121C", "sidebar": "#0F0D16", "panel": "#1E1B2B",
    "raised": "#2A2540", "hover": "#332D4D", "input": "#181524",
    "track": "#2E2A44", "divider": "#3A3555", "outline": "#726A99",
    "text": "#ECE9F5", "secondary": "#A9A4BD", "disabled": "#6E6886",
    "on_gold": "#1A1408", "gold": "#F5B83D", "gold_hover": "#F8C963",
    "gold_pressed": "#D99E28", "gold_soft": "#3A2F1C",
    "turquoise": "#3DD6C3", "turquoise_hover": "#7BE5D8", "turquoise_soft": "#17383C",
    "danger": "#FF8A8A", "danger_soft": "#3A1E27",
    "outline_raised": "#827AA9", "silver": "#C9CCDA", "bronze": "#D98F5C", "inactive_text": "#A29AB4",
}
# Backgrounds for a game that has no cover image.
COVER_TONES = ("#F5B83D", "#3DD6C3", "#E8707A", "#8FA8FF", "#B79CFF", "#F2916B", "#6EC6E8")
SIDEBAR_WIDTH = 220
PAGE_MARGINS = (32, 28, 32, 28)
CARD_GAP = 16

_RULES = """
QWidget {{ color: {text}; font-size: 14px; }}
QMainWindow, QDialog, QWidget[role="page"] {{ background: {background}; }}
QDialog[role="editor"] {{ background: transparent; }}
QWidget[role="editorPage"] {{ background: {panel}; }}
QWidget[role="scrim"] {{ background: rgba(8, 7, 13, 165); }}
QFrame[role="sidebar"] {{ background: {sidebar}; }}
QFrame[role="panel"] {{ background: {panel}; border: 2px solid transparent; border-radius: 12px; }}
QFrame[role="panel"][highlighted="true"] {{ border-color: {gold}; }}
QFrame[role="divider"] {{ background: {track}; border: none; }}
QLabel[role="title"] {{ font-family: "@display@"; font-size: 28px; font-weight: bold; }}
QLabel[role="heading"] {{ font-family: "@display@"; font-size: 16px; font-weight: bold; }}
QLabel[role="dialogTitle"] {{ font-family: "@display@"; font-size: 21px; font-weight: bold; }}
QLabel[role="stat"] {{ font-family: "@display@"; font-size: 23px; font-weight: 500; color: {gold}; }}
QLabel[role="metric"] {{ font-family: "@display@"; font-size: 32px; font-weight: 500; color: {gold}; }}
QLabel[role="brand"] {{ font-family: "@display@"; font-size: 20px; font-weight: 500; color: {gold}; }}
QLabel[role="secondary"] {{ color: {secondary}; font-size: 13px; }}
QLabel[role="caption"] {{ color: {secondary}; font-size: 12px; }}
QLabel[role="gameTitle"] {{ font-family: "@display@"; font-size: 18px; font-weight: bold; }}
QLabel[role="amber"] {{ color: {gold}; font-size: 13px; }}
QLabel[role="inset"] {{ background: {background}; border-radius: 8px; padding: 9px 12px; font-size: 13px; }}
QLabel[role="strong"] {{ font-weight: 600; }}
QLabel[role="awardName"] {{ font-size: 12px; font-weight: 600; }}
QLabel[role="presence"] {{ color: {turquoise}; font-size: 13px; }}
QLabel[role="tile"] {{ background: {raised}; border-radius: 9px; color: {text};
                       font-family: "@display@"; font-weight: bold; }}
QLabel[role="tile"][tone="turquoise"] {{ background: {turquoise}; color: {on_gold}; }}
QLabel[role="tile"][tone="gold"] {{ color: {gold}; }}
QLabel[role="tile"][tone="danger"] {{ color: {danger}; }}
QLabel[role="tile"][tone="badgeGold"] {{ background: {gold}; color: {on_gold}; font-size: 24px; }}
QLabel[role="tile"][tone="badgeSilver"] {{ background: {silver}; color: {on_gold}; font-size: 24px; }}
QLabel[role="tile"][tone="badgeBronze"] {{ background: {bronze}; color: {on_gold}; font-size: 24px; }}
QLabel[role="tile"][tone="badgeTurquoise"] {{ background: {turquoise}; color: {on_gold}; font-size: 24px; }}
QLabel[role="pill"] {{ background: {raised}; border-radius: 12px; padding: 5px 10px;
                      font-size: 12px; font-weight: 600; }}
QLabel[role="pill"][tone="gold"] {{ background: {gold_soft}; color: {gold}; }}
QLabel[role="pill"][tone="danger"] {{ background: {danger_soft}; color: {danger}; }}
QLabel[role="pill"][tone="success"] {{ background: {turquoise_soft}; color: {turquoise}; }}
QPushButton, QToolButton {{
    min-height: 40px; padding: 0 18px; border: 2px solid transparent; border-radius: 8px;
    font-weight: 600;
}}
QComboBox, QLineEdit {{
    min-height: 42px; padding: 0 13px; border: 1px solid {outline}; border-radius: 8px;
}}
QPushButton[overflow="true"]::menu-indicator {{ width: 0px; }}
QPushButton, QToolButton {{ background: {raised}; }}
QPushButton:hover, QToolButton:hover {{ background: {hover}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {input}; }}
QPushButton[compact="true"], QToolButton[compact="true"] {{ min-height: 34px; padding: 0 14px; }}

QPushButton[variant="pill"] {{ min-height: 32px; border-radius: 18px; padding: 0 14px;
                              font-size: 13px; font-weight: 400; }}
QPushButton[variant="pill"][overflow="true"] {{ padding: 0 10px; }}
QPushButton[variant="search"] {{ text-align: left; padding-left: 14px; font-size: 13px; font-weight: 400; }}
QPushButton[variant="primary"] {{ background: {gold}; color: {on_gold}; border-color: transparent; }}
QPushButton[variant="primary"]:hover {{ background: {gold_hover}; }}
QPushButton[variant="primary"]:pressed {{ background: {gold_pressed}; }}
QPushButton[variant="ghost"], QPushButton[variant="quiet"] {{
    background: transparent; color: {turquoise}; border-color: transparent;
}}
QPushButton[variant="ghost"]:hover, QPushButton[variant="quiet"]:hover {{
    background: {raised}; color: {turquoise_hover};
}}
QPushButton[variant="ghost"]:pressed, QPushButton[variant="quiet"]:pressed {{ background: {panel}; }}
QPushButton[variant="danger"] {{ background: {danger_soft}; color: {danger}; }}
QPushButton[variant="danger"]:hover {{ background: {hover}; }}
QPushButton[variant="danger"]:pressed {{ background: {input}; }}
QPushButton[variant="chip"] {{ min-height: 32px; border-radius: 18px; padding: 0 14px;
                              font-size: 13px; font-weight: 400; }}
QPushButton[variant="chip"]:checked {{ background: {gold}; color: {on_gold}; }}
QPushButton[variant="nav"] {{ text-align: left; padding-left: 12px; color: {secondary}; font-weight: 400;
                             border-color: transparent; background: transparent; }}
QPushButton[variant="nav"]:hover {{ background: {hover}; }}
QPushButton[variant="nav"]:checked {{ background: {raised}; color: {gold}; }}
QPushButton[variant="account"] {{ background: transparent; border-color: transparent; }}
QPushButton[variant="account"]:hover {{ background: {raised}; }}
QPushButton:disabled, QToolButton:disabled {{ background: {track}; color: {inactive_text}; }}
QLineEdit, QComboBox, QAbstractItemView {{
    background: {input}; border: 1px solid {outline}; border-radius: 8px;
    selection-background-color: {raised}; selection-color: {text};
}}
QLineEdit[invalid="true"] {{ border-color: {danger}; }}
QComboBox {{ padding-right: 28px; }}
QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: top right;
                        width: 26px; border: none; background: transparent; }}
QComboBox::down-arrow {{ image: url("@combo_arrow@"); width: 12px; height: 8px; }}
QComboBox[variant="pill"] {{ min-height: 34px; border: 2px solid transparent; border-radius: 18px;
                            background: {raised}; font-size: 13px; }}
QComboBox[variant="pill"]:hover {{ background: {hover}; }}
QTableView[role="cards"], QTableView[role="cards"]:focus {{ background: transparent; border: none; }}
QHeaderView, QHeaderView:focus {{ border: none; border-radius: 0; }}
QHeaderView::section {{ background: {raised}; padding: 0 8px; border: none;
                         border-bottom: 1px solid {divider}; }}
QPushButton:focus, QToolButton:focus, QLineEdit:focus, QComboBox:focus,
QAbstractItemView:focus, QPushButton[variant="primary"]:focus,
QPushButton[variant="ghost"]:focus, QPushButton[variant="danger"]:focus,
QPushButton[variant="quiet"]:focus, QPushButton[variant="account"]:focus,
QPushButton[variant="chip"]:focus, QPushButton[variant="chip"]:checked:focus {{
    border-color: {turquoise};
}}
QLineEdit:focus, QComboBox:focus {{ border-width: 2px; min-height: 40px; padding-left: 12px; }}
QComboBox[variant="pill"]:focus {{ min-height: 34px; padding-left: 13px; }}
QPushButton[role="textAction"] {{
    min-height: 20px; padding: 0; border: none; border-bottom: 2px solid transparent; border-radius: 0;
    background: transparent; font-size: 13px; font-weight: 400;
}}
QPushButton[role="textAction"]:hover {{ background: transparent; }}
QPushButton[role="textAction"][variant="ghost"] {{ color: {turquoise}; font-size: 14px; }}
QPushButton[role="titleLink"] {{
    min-height: 18px; padding: 0; border: none; border-bottom: 2px solid transparent; border-radius: 0;
    background: transparent; text-align: left;
}}
QPushButton[role="titleLink"]:hover {{ color: {gold}; background: transparent; }}
QPushButton[role="textAction"]:focus, QPushButton[role="titleLink"]:focus {{ border-bottom-color: {turquoise}; }}
QPushButton[variant="nav"]:focus {{ border-color: transparent; }}
QPushButton[variant="nav"][keyboardFocus="true"]:focus {{ border-color: {turquoise}; }}
QTabBar::tab {{
    color: {secondary}; background: transparent; border: 2px solid transparent;
    min-height: 40px; padding: 0 18px; border-bottom-width: 3px; border-top-left-radius: 8px; border-top-right-radius: 8px;
}}
QTabBar::tab:hover {{ background: {raised}; color: {text}; }}
QTabBar::tab:selected {{ color: {gold}; border-bottom-color: {gold}; font-weight: 600; }}
QTabBar::tab:selected:focus {{ border-color: {turquoise}; }}
QTabBar::tear {{ width: 0; }}
QTabWidget::pane {{ border: 1px solid {outline}; border-radius: 8px; }}
QCheckBox {{ spacing: 8px; padding: 3px; border: 2px solid transparent; }}
QCheckBox:focus {{ border-color: {turquoise}; border-radius: 5px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; }}
QMenu, QToolTip {{ background: {panel}; color: {text}; border: 2px solid {outline};
                   border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 8px 24px; }}
QMenu::item:selected {{ background: {hover}; }}
QMenu::item:disabled {{ color: {inactive_text}; }}
QScrollArea {{ border: none; background: transparent; }}
QScrollBar {{ background: transparent; border: none; margin: 0; }}
QScrollBar:vertical {{ width: 10px; }}
QScrollBar[compact="true"]:vertical {{ width: 7px; }}
QScrollBar:horizontal {{ height: 10px; }}
QScrollBar::handle {{ background: {disabled}; border-radius: 5px; }}
QScrollBar::handle:vertical {{ min-height: 28px; }}
QScrollBar::handle:horizontal {{ min-width: 18px; }}
QScrollBar::handle:hover {{ background: {secondary}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QProgressBar {{ border: none; border-radius: 3px; background: {track}; }}
QProgressBar::chunk {{ background: {gold}; border-radius: 3px; }}
QProgressBar[mode="softcore"]::chunk {{ background: {turquoise}; }}
"""


def apply_theme(app: QApplication, assets: Path) -> None:
    """Load the bundled theme assets and apply the dark theme to all windows."""
    from .console_icons import load_console_icons

    load_console_icons(assets)
    log = logging.getLogger(__name__)
    loaded = set()
    for family, weights in (("Inter", ("Regular", "Medium", "SemiBold", "Bold")),
                            ("SpaceGrotesk", ("Medium", "Bold"))):
        for weight in weights:
            path = assets / "fonts" / f"{family}-{weight}.ttf"
            font_id = QFontDatabase.addApplicationFont(str(path))
            if font_id < 0:
                log.warning("Could not load bundled font %s", path.name)
            else:
                loaded.update(QFontDatabase.applicationFontFamilies(font_id))
    available = set(QFontDatabase.families())
    fallback = next((family for family in ("Noto Sans", "Segoe UI") if family in available),
                    app.font().family())
    body = "Inter" if "Inter" in loaded else fallback
    display = "Space Grotesk" if "Space Grotesk" in loaded else body
    font = QFont()
    font.setFamilies([body, "Noto Sans", "Segoe UI"])
    font.setPixelSize(14)
    app.setStyle("Fusion")
    app.setFont(font)
    palette = QPalette()
    for role, token in {
        "Window": "background", "Base": "input", "AlternateBase": "panel",
        "WindowText": "text", "Text": "text", "ButtonText": "text", "Button": "raised",
        "Highlight": "hover", "HighlightedText": "text", "Link": "turquoise",
        "ToolTipBase": "panel", "ToolTipText": "text", "PlaceholderText": "secondary",
        "Accent": "turquoise",
    }.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(COLORS[token]))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText, QPalette.ColorRole.WindowText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(COLORS["inactive_text"]))
    app.setPalette(palette)
    arrow = (assets / "branding" / "combo-arrow.png").resolve().as_posix()
    app.setStyleSheet(_RULES.format(**COLORS).replace("@display@", display)
                      .replace("@combo_arrow@", arrow))
