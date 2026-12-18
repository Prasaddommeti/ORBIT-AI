"""Futuristic dark orbital themes and Qt stylesheet builder for ORBIT AI."""

from __future__ import annotations

THEMES: dict[str, dict[str, str]] = {
    "dark_orbital": {
        "label": "Dark Orbital",
        "bg_primary": "#080D18",
        "bg_secondary": "#101827",
        "bg_elevated": "#141F33",
        "primary_blue": "#246BFD",
        "primary_blue_hover": "#3A7DFF",
        "cyan": "#00D9FF",
        "text_main": "#FFFFFF",
        "text_secondary": "#AAB6C8",
        "text_muted": "#6E7F99",
        "border": "#24334A",
        "border_glow": "#2D4B73",
        "error": "#FF4D6D",
        "warning": "#FFB020",
    },
    "midnight_cyan": {
        "label": "Midnight Cyan",
        "bg_primary": "#050B14",
        "bg_secondary": "#0B1626",
        "bg_elevated": "#102136",
        "primary_blue": "#1D8CF8",
        "primary_blue_hover": "#3DA0FF",
        "cyan": "#22E6FF",
        "text_main": "#F7FBFF",
        "text_secondary": "#A7C0D8",
        "text_muted": "#6582A1",
        "border": "#1B3654",
        "border_glow": "#275382",
        "error": "#FF4D6D",
        "warning": "#FFB020",
    },
    "deep_cobalt": {
        "label": "Deep Cobalt",
        "bg_primary": "#090C1A",
        "bg_secondary": "#11172E",
        "bg_elevated": "#172040",
        "primary_blue": "#3B66FF",
        "primary_blue_hover": "#557BFF",
        "cyan": "#38BDF8",
        "text_main": "#FFFFFF",
        "text_secondary": "#B2BCD4",
        "text_muted": "#727FA3",
        "border": "#273259",
        "border_glow": "#394B87",
        "error": "#FF4D6D",
        "warning": "#FFB020",
    },
}

PALETTE = THEMES["dark_orbital"]


def get_palette(theme_name: str = "dark_orbital") -> dict[str, str]:
    """Return color palette dictionary for the requested theme."""
    return THEMES.get(theme_name, THEMES["dark_orbital"])


def build_stylesheet(theme_name: str = "dark_orbital") -> str:
    """Build the global Qt stylesheet matching ORBIT AI's futuristic palette."""
    p = get_palette(theme_name)
    return f"""
    QMainWindow, QDialog, QWidget#RootCentral, QScrollArea {{
        background-color: {p["bg_primary"]};
        color: {p["text_main"]};
        font-family: "Segoe UI", "Inter", sans-serif;
        font-size: 13px;
        border: none;
    }}

    QFrame#HeaderBar {{
        background-color: {p["bg_secondary"]};
        border-bottom: 1px solid {p["border"]};
    }}

    QFrame#SidebarFrame {{
        background-color: {p["bg_secondary"]};
        border-right: 1px solid {p["border"]};
    }}

    QFrame#PanelCard {{
        background-color: {p["bg_secondary"]};
        border: 1px solid {p["border"]};
        border-radius: 14px;
    }}

    QFrame#InnerCard {{
        background-color: {p["bg_elevated"]};
        border: 1px solid {p["border"]};
        border-radius: 10px;
    }}

    QLabel#AppTitle {{
        color: {p["text_main"]};
        font-size: 18px;
        font-weight: 700;
        letter-spacing: 2px;
    }}

    QLabel#AppTagline {{
        color: {p["cyan"]};
        font-size: 11px;
        letter-spacing: 0.6px;
    }}

    QLabel#SectionHeader {{
        color: {p["text_main"]};
        font-size: 12px;
        font-weight: 700;
        letter-spacing: 1.2px;
    }}

    QLabel#SecondaryText {{
        color: {p["text_secondary"]};
        font-size: 12px;
    }}

    QLabel#StatusBadge {{
        background-color: #0D1B2E;
        color: {p["cyan"]};
        border: 1px solid {p["primary_blue"]};
        border-radius: 13px;
        padding: 4px 14px;
        font-size: 11px;
        font-weight: 700;
        letter-spacing: 0.8px;
    }}

    QPushButton#SidebarNavButton {{
        background-color: transparent;
        color: {p["text_secondary"]};
        border: 1px solid transparent;
        border-radius: 9px;
        padding: 10px 14px;
        text-align: left;
        font-size: 13px;
        font-weight: 500;
    }}

    QPushButton#SidebarNavButton:hover {{
        background-color: {p["bg_elevated"]};
        color: {p["text_main"]};
        border: 1px solid {p["border"]};
    }}

    QPushButton#SidebarNavButton:checked {{
        background-color: #132544;
        color: {p["cyan"]};
        border: 1px solid {p["primary_blue"]};
        font-weight: 600;
    }}

    QPushButton#PrimaryButton {{
        background-color: {p["primary_blue"]};
        color: {p["text_main"]};
        border: 1px solid {p["cyan"]};
        border-radius: 9px;
        padding: 8px 18px;
        font-weight: 600;
    }}

    QPushButton#PrimaryButton:hover {{
        background-color: {p["primary_blue_hover"]};
    }}

    QPushButton#SecondaryIconButton, QPushButton#QuickActionButton {{
        background-color: {p["bg_elevated"]};
        color: {p["text_main"]};
        border: 1px solid {p["border"]};
        border-radius: 9px;
        padding: 8px 12px;
        font-weight: 600;
    }}

    QPushButton#SecondaryIconButton:hover, QPushButton#QuickActionButton:hover {{
        border: 1px solid {p["cyan"]};
        color: {p["cyan"]};
        background-color: #172742;
    }}

    QPushButton#DangerOutlineButton {{
        background-color: {p["bg_elevated"]};
        color: {p["error"]};
        border: 1px solid #592638;
        border-radius: 8px;
        padding: 6px 12px;
        font-weight: 600;
    }}

    QPushButton#DangerOutlineButton:hover {{
        border: 1px solid {p["error"]};
        background-color: #2A1420;
    }}

    QLineEdit, QSpinBox {{
        background-color: {p["bg_primary"]};
        color: {p["text_main"]};
        border: 1px solid {p["border"]};
        border-radius: 8px;
        padding: 6px 10px;
        font-size: 13px;
        selection-background-color: {p["primary_blue"]};
    }}

    QLineEdit:focus, QSpinBox:focus {{
        border: 1px solid {p["cyan"]};
    }}

    QLineEdit#CommandLineEdit {{
        background-color: {p["bg_primary"]};
        color: {p["text_main"]};
        border: 1px solid {p["border"]};
        border-radius: 9px;
        padding: 9px 14px;
        font-size: 13px;
        selection-background-color: {p["primary_blue"]};
    }}

    QLineEdit#CommandLineEdit:focus {{
        border: 1px solid {p["cyan"]};
    }}

    QComboBox {{
        background-color: {p["bg_primary"]};
        color: {p["text_main"]};
        border: 1px solid {p["border"]};
        border-radius: 8px;
        padding: 6px 12px;
        min-width: 170px;
    }}

    QComboBox:hover {{
        border: 1px solid {p["cyan"]};
    }}

    QComboBox QAbstractItemView {{
        background-color: {p["bg_secondary"]};
        color: {p["text_main"]};
        border: 1px solid {p["border"]};
        selection-background-color: {p["primary_blue"]};
    }}

    QCheckBox {{
        color: {p["text_main"]};
        spacing: 10px;
        font-size: 13px;
    }}

    QCheckBox::indicator {{
        width: 18px;
        height: 18px;
        border-radius: 5px;
        border: 1px solid {p["border_glow"]};
        background-color: {p["bg_primary"]};
    }}

    QCheckBox::indicator:checked {{
        background-color: {p["primary_blue"]};
        border: 1px solid {p["cyan"]};
    }}

    QProgressBar {{
        background-color: {p["bg_primary"]};
        border: 1px solid {p["border"]};
        border-radius: 5px;
        height: 8px;
        text-align: center;
    }}

    QProgressBar::chunk {{
        background-color: qlineargradient(
            x1:0, y1:0, x2:1, y2:0,
            stop:0 {p["primary_blue"]}, stop:1 {p["cyan"]}
        );
        border-radius: 4px;
    }}

    QTextEdit#ConversationFeed, QListWidget#ActivityList {{
        background-color: {p["bg_primary"]};
        color: {p["text_main"]};
        border: 1px solid {p["border"]};
        border-radius: 10px;
        padding: 8px;
    }}

    QListWidget#ActivityList::item {{
        padding: 7px 8px;
        border-bottom: 1px solid #162235;
    }}

    QScrollBar:vertical {{
        background: {p["bg_primary"]};
        width: 8px;
        margin: 2px;
        border-radius: 4px;
    }}

    QScrollBar::handle:vertical {{
        background: {p["border_glow"]};
        min-height: 24px;
        border-radius: 4px;
    }}

    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}
    """
