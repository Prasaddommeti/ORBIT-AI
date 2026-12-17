"""Futuristic dark orbital theme constants and Qt stylesheet for ORBIT AI."""

from __future__ import annotations

PALETTE = {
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
}


def build_stylesheet() -> str:
    """Build the global Qt stylesheet matching ORBIT AI's futuristic palette."""
    p = PALETTE
    return f"""
    QMainWindow, QWidget#RootCentral {{
        background-color: {p["bg_primary"]};
        color: {p["text_main"]};
        font-family: "Segoe UI", "Inter", sans-serif;
        font-size: 13px;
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
        border-radius: 12px;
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
        font-size: 13px;
        font-weight: 600;
        letter-spacing: 1px;
    }}

    QLabel#SecondaryText {{
        color: {p["text_secondary"]};
        font-size: 12px;
    }}

    QLabel#StatusBadge {{
        background-color: #0D1B2E;
        color: {p["cyan"]};
        border: 1px solid {p["primary_blue"]};
        border-radius: 12px;
        padding: 4px 12px;
        font-size: 11px;
        font-weight: 600;
        letter-spacing: 0.8px;
    }}

    QPushButton#SidebarNavButton {{
        background-color: transparent;
        color: {p["text_secondary"]};
        border: 1px solid transparent;
        border-radius: 8px;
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
        border-radius: 8px;
        padding: 8px 18px;
        font-weight: 600;
    }}

    QPushButton#PrimaryButton:hover {{
        background-color: {p["primary_blue_hover"]};
    }}

    QPushButton#SecondaryIconButton {{
        background-color: {p["bg_elevated"]};
        color: {p["cyan"]};
        border: 1px solid {p["border"]};
        border-radius: 8px;
        padding: 8px 12px;
        font-weight: 600;
    }}

    QPushButton#SecondaryIconButton:hover {{
        border: 1px solid {p["cyan"]};
        background-color: #172742;
    }}

    QLineEdit#CommandLineEdit {{
        background-color: {p["bg_primary"]};
        color: {p["text_main"]};
        border: 1px solid {p["border"]};
        border-radius: 8px;
        padding: 9px 14px;
        font-size: 13px;
        selection-background-color: {p["primary_blue"]};
    }}

    QLineEdit#CommandLineEdit:focus {{
        border: 1px solid {p["cyan"]};
    }}

    QTextEdit#ConversationFeed, QListWidget#ActivityList {{
        background-color: {p["bg_primary"]};
        color: {p["text_main"]};
        border: 1px solid {p["border"]};
        border-radius: 8px;
        padding: 8px;
    }}

    QListWidget#ActivityList::item {{
        padding: 6px 8px;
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
