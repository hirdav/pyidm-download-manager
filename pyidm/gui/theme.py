"""Colours and Qt stylesheet (Firecrawl-style: warm orange on off-white)."""
from __future__ import annotations


class T:
    primary = "#FF4C00"        # buttons, progress, selection accents
    primary_hover = "#E64400"
    primary_pressed = "#CC3D00"
    primary_soft = "#FFE9DF"   # selected rows / hover tints
    primary_tint = "#F9C2AB"
    bg = "#F9F9F9"
    surface = "#FFFFFF"
    surface_alt = "#F4F4F4"
    button = "#EFEFEF"         # secondary buttons
    button_hover = "#E5E5E5"
    border = "#E6E6E6"
    text = "#262626"
    muted = "#8A8A8A"
    done = "#1A9F5B"
    error = "#E5484D"
    paused = "#B7791F"
    queued = "#9A9A9A"


STYLE = f"""
QMainWindow, QDialog {{ background: {T.bg}; }}
QWidget {{ color: {T.text}; }}

/* toolbar */
QToolBar {{ background: {T.surface}; border: none; border-bottom: 1px solid {T.border};
           spacing: 2px; padding: 6px 8px; }}
QToolBar::separator {{ background: {T.border}; width: 1px; margin: 6px 6px; }}
QToolButton {{ padding: 5px 10px; border-radius: 8px; color: {T.text}; }}
QToolButton:hover {{ background: {T.primary_soft}; color: {T.primary}; }}
QToolButton:pressed {{ background: {T.primary_tint}; }}
QToolButton:disabled {{ color: {T.muted}; }}

/* buttons: secondary = soft grey, primary (default) = orange */
QPushButton {{ background: {T.button}; color: {T.text}; border: none; border-radius: 8px;
              padding: 7px 16px; min-height: 18px; font-weight: 500; }}
QPushButton:hover {{ background: {T.button_hover}; }}
QPushButton:pressed {{ background: {T.border}; }}
QPushButton:disabled {{ color: {T.muted}; }}
QPushButton[primary="true"] {{ background: {T.primary}; color: #FFFFFF; border-radius: 10px; font-weight: 600; }}
QPushButton[primary="true"]:hover {{ background: {T.primary_hover}; }}
QPushButton[primary="true"]:pressed {{ background: {T.primary_pressed}; }}
QPushButton:focus {{ outline: none; }}

/* inputs */
QLineEdit, QSpinBox, QTimeEdit, QComboBox {{ background: {T.surface}; border: 1px solid {T.border};
              border-radius: 8px; padding: 6px 8px; selection-background-color: {T.primary};
              selection-color: #FFFFFF; }}
QLineEdit:focus, QSpinBox:focus, QTimeEdit:focus, QComboBox:focus {{ border: 1px solid {T.primary}; }}
QSpinBox::up-button, QSpinBox::down-button, QTimeEdit::up-button, QTimeEdit::down-button {{
              border: none; width: 16px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1px solid #C8C8C8;
              background: {T.surface}; }}
QCheckBox::indicator:checked {{ background: {T.primary}; border-color: {T.primary}; }}
QGroupBox {{ border: 1px solid {T.border}; border-radius: 10px; margin-top: 14px; padding: 10px 8px 8px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 4px; color: {T.muted}; font-weight: 600; }}

/* sidebar and list: colours come from the palette (gui/app.py). Per-item
   stylesheet rules make Qt restyle every cell on every repaint, so the big
   views deliberately have only plain frame rules here. */
QTreeWidget {{ background: {T.bg}; border: none; border-right: 1px solid {T.border}; padding-top: 8px; }}
QTableView {{ background: {T.surface}; border: none; gridline-color: transparent; }}
QHeaderView::section {{ background: {T.surface}; color: {T.muted}; padding: 8px 6px; border: none;
              border-bottom: 1px solid {T.border}; font-weight: 600; }}
QListWidget {{ background: {T.surface}; border: 1px solid {T.border}; border-radius: 10px; padding: 4px; }}

QSplitter::handle {{ background: {T.border}; }}
QStatusBar {{ background: {T.surface}; border-top: 1px solid {T.border}; color: {T.muted}; }}
QMenu {{ background: {T.surface}; border: 1px solid {T.border}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 6px 18px; border-radius: 6px; }}
QMenu::item:selected {{ background: {T.primary_soft}; color: {T.primary}; }}
QToolTip {{ background: {T.text}; color: #FFFFFF; border: none; padding: 4px 8px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #D4D4D4; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {T.muted}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: #D4D4D4; border-radius: 4px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
"""
