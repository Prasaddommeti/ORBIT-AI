"""Official ORBIT AI brand themes (black, white, purple-to-gold) and Qt stylesheet builder."""

from __future__ import annotations

# Exact official brand palette extracted from the official ORBIT AI logo
BRAND_BLACK = "#000000"
BRAND_WHITE = "#F4F4F4"
BRAND_PURPLE = "#81349A"
BRAND_GOLD = "#DFB148"
# Legacy aliases retained for compatibility across themes
BRAND_BURGUNDY = "#920840"
BRAND_PEACH = "#FFA87A"

THEMES: dict[str, dict[str, str]] = {
    "orbit_obsidian": {
        "label": "ORBIT Obsidian (Official)",
        "bg_primary": "#070609",
        "bg_secondary": "#100E15",
        "bg_elevated": "#1A1522",
        "primary_blue": BRAND_PURPLE,
        "primary_blue_hover": "#9D48BA",
        "cyan": BRAND_GOLD,
        "purple": BRAND_PURPLE,
        "gold": BRAND_GOLD,
        "burgundy": BRAND_BURGUNDY,
        "peach": BRAND_PEACH,
        "brand_white": BRAND_WHITE,
        "text_main": "#FFFFFF",
        "text_secondary": "#E2DCE8",
        "text_muted": "#9E92AE",
        "border": "#30243D",
        "border_glow": "#5E3373",
        "badge_bg": "#1B1224",
        "nav_checked_bg": "#281736",
        "hover_bg": "#23192E",
        "user_bubble_bg": "#241632",
        "user_bubble_border": "#5A3070",
        "code_bg": "#050407",
        "code_header_bg": "#140F1B",
        "thinking_bg": "#21152E",
        "list_divider": "#1E1826",
        "danger_border": "#6B263B",
        "danger_hover_bg": "#32131E",
        "hud_bg_rgba": "rgba(16, 14, 21, 242)",
        "error": "#FF5C7A",
        "warning": BRAND_GOLD,
    },
    "orbit_burgundy": {
        "label": "ORBIT Burgundy",
        "bg_primary": "#18040C",
        "bg_secondary": "#270614",
        "bg_elevated": "#3A091E",
        "primary_blue": BRAND_BURGUNDY,
        "primary_blue_hover": "#B40B4F",
        "cyan": BRAND_PEACH,
        "purple": BRAND_PURPLE,
        "gold": BRAND_GOLD,
        "burgundy": BRAND_BURGUNDY,
        "peach": BRAND_PEACH,
        "brand_white": BRAND_WHITE,
        "text_main": "#FFFFFF",
        "text_secondary": "#F4DDD6",
        "text_muted": "#C492A0",
        "border": "#591431",
        "border_glow": "#8A1A47",
        "badge_bg": "#3D081F",
        "nav_checked_bg": "#5C0A2B",
        "hover_bg": "#460B24",
        "user_bubble_bg": "#4A0A24",
        "user_bubble_border": "#7A1840",
        "code_bg": "#130309",
        "code_header_bg": "#240612",
        "thinking_bg": "#420921",
        "list_divider": "#3A0B1E",
        "danger_border": "#7A2438",
        "danger_hover_bg": "#4A1021",
        "hud_bg_rgba": "rgba(39, 6, 20, 240)",
        "error": "#FF4D6D",
        "warning": "#FFBE5C",
    },
    "dark_orbital": {
        "label": "Dark Orbital",
        "bg_primary": "#080D18",
        "bg_secondary": "#101827",
        "bg_elevated": "#141F33",
        "primary_blue": "#246BFD",
        "primary_blue_hover": "#3A7DFF",
        "cyan": "#00D9FF",
        "purple": BRAND_PURPLE,
        "gold": BRAND_GOLD,
        "burgundy": BRAND_BURGUNDY,
        "peach": BRAND_PEACH,
        "brand_white": BRAND_WHITE,
        "text_main": "#FFFFFF",
        "text_secondary": "#AAB6C8",
        "text_muted": "#6E7F99",
        "border": "#24334A",
        "border_glow": "#2D4B73",
        "badge_bg": "#0D1B2E",
        "nav_checked_bg": "#132544",
        "hover_bg": "#172742",
        "user_bubble_bg": "#13284A",
        "user_bubble_border": "#264878",
        "code_bg": "#070E1A",
        "code_header_bg": "#0D192B",
        "thinking_bg": "#112440",
        "list_divider": "#162235",
        "danger_border": "#592638",
        "danger_hover_bg": "#2A1420",
        "hud_bg_rgba": "rgba(16, 24, 39, 238)",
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
        "purple": BRAND_PURPLE,
        "gold": BRAND_GOLD,
        "burgundy": BRAND_BURGUNDY,
        "peach": BRAND_PEACH,
        "brand_white": BRAND_WHITE,
        "text_main": "#F7FBFF",
        "text_secondary": "#A7C0D8",
        "text_muted": "#6582A1",
        "border": "#1B3654",
        "border_glow": "#275382",
        "badge_bg": "#0D1B2E",
        "nav_checked_bg": "#132A48",
        "hover_bg": "#162F50",
        "user_bubble_bg": "#102845",
        "user_bubble_border": "#224A75",
        "code_bg": "#060D18",
        "code_header_bg": "#0B1829",
        "thinking_bg": "#10243C",
        "list_divider": "#14273D",
        "danger_border": "#592638",
        "danger_hover_bg": "#2A1420",
        "hud_bg_rgba": "rgba(11, 22, 38, 238)",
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
        "purple": BRAND_PURPLE,
        "gold": BRAND_GOLD,
        "burgundy": BRAND_BURGUNDY,
        "peach": BRAND_PEACH,
        "brand_white": BRAND_WHITE,
        "text_main": "#FFFFFF",
        "text_secondary": "#B2BCD4",
        "text_muted": "#727FA3",
        "border": "#273259",
        "border_glow": "#394B87",
        "badge_bg": "#151D38",
        "nav_checked_bg": "#1C2954",
        "hover_bg": "#1F2D5A",
        "user_bubble_bg": "#1A2550",
        "user_bubble_border": "#304480",
        "code_bg": "#080B16",
        "code_header_bg": "#10162B",
        "thinking_bg": "#172145",
        "list_divider": "#1C2442",
        "danger_border": "#592638",
        "danger_hover_bg": "#2A1420",
        "hud_bg_rgba": "rgba(17, 23, 46, 238)",
        "error": "#FF4D6D",
        "warning": "#FFB020",
    },
}

PALETTE = THEMES["orbit_obsidian"]


def get_palette(theme_name: str = "orbit_obsidian") -> dict[str, str]:
    """Return color palette dictionary for the requested theme."""
    return THEMES.get(theme_name, THEMES["orbit_obsidian"])


def build_stylesheet(theme_name: str = "orbit_obsidian") -> str:
    """Build the global Qt stylesheet matching ORBIT AI's official brand palette."""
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

    QFrame#BrandHeroCard {{
        background-color: {BRAND_BLACK};
        border: 1px solid {BRAND_PURPLE};
        border-radius: 16px;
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
        background-color: {p["badge_bg"]};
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
        background-color: {p["nav_checked_bg"]};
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
        background-color: {p["hover_bg"]};
    }}

    QPushButton#DangerOutlineButton {{
        background-color: {p["bg_elevated"]};
        color: {p["error"]};
        border: 1px solid {p["danger_border"]};
        border-radius: 8px;
        padding: 6px 12px;
        font-weight: 600;
    }}

    QPushButton#DangerOutlineButton:hover {{
        border: 1px solid {p["error"]};
        background-color: {p["danger_hover_bg"]};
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

    QTextEdit#ConversationFeed, QTextBrowser, QListWidget#ActivityList {{
        background-color: {p["bg_primary"]};
        color: {p["text_main"]};
        border: 1px solid {p["border"]};
        border-radius: 10px;
        padding: 8px;
    }}

    QListWidget#ActivityList::item {{
        padding: 7px 8px;
        border-bottom: 1px solid {p["list_divider"]};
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

    QSlider::groove:horizontal {{
        background: {p["bg_primary"]};
        border: 1px solid {p["border"]};
        height: 6px;
        border-radius: 3px;
    }}

    QSlider::sub-page:horizontal {{
        background: qlineargradient(
            x1:0, y1:0, x2:1, y2:0,
            stop:0 {p["primary_blue"]}, stop:1 {p["cyan"]}
        );
        border-radius: 3px;
    }}

    QSlider::handle:horizontal {{
        background: {p["text_main"]};
        border: 2px solid {p["cyan"]};
        width: 14px;
        height: 14px;
        margin: -5px 0;
        border-radius: 8px;
    }}

    QSlider::handle:horizontal:hover {{
        background: {p["cyan"]};
    }}

    QListWidget#SettingsCategoryList {{
        background-color: {p["bg_secondary"]};
        border: 1px solid {p["border"]};
        border-radius: 12px;
        padding: 6px;
        outline: none;
    }}

    QListWidget#SettingsCategoryList::item {{
        color: {p["text_secondary"]};
        padding: 9px 12px;
        border-radius: 8px;
        margin: 2px 0;
        font-size: 13px;
        font-weight: 500;
    }}

    QListWidget#SettingsCategoryList::item:hover {{
        background-color: {p["bg_elevated"]};
        color: {p["text_main"]};
    }}

    QListWidget#SettingsCategoryList::item:selected {{
        background-color: {p["nav_checked_bg"]};
        color: {p["cyan"]};
        border: 1px solid {p["primary_blue"]};
        font-weight: 600;
    }}
    """
