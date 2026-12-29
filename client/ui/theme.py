"""Shared light theme for the native desktop views."""

STYLE = """
QMainWindow, QWidget#canvas { background: #f4f6fa; }
QDialog { background: white; }
QWidget { color: #202b43; font-size: 14px; }
QFrame#rail { background: white; border-right: 1px solid #e3e8f1; }
#rail QLabel { color: #63718a; font-size: 12px; }
#rail QLabel#brand { color: #14203b; font-weight: 700; font-size: 19px; letter-spacing: -0.6px; }
#rail QLabel#section { color: #78859b; font-weight: 500; padding-left: 12px; }
#rail QLabel#device { color: #202b43; font-weight: 600; font-size: 14px; }
#rail QLabel#deviceIcon { background: #edf2ff; border-radius: 10px; }
#rail QPushButton { text-align: left; padding: 12px 14px; background: transparent;
    border: none; border-radius: 9px; color: #465570; font-size: 14px; font-weight: 500; }
#rail QPushButton:hover, #rail QPushButton:focus { background: #f2f5fa; }
#rail QPushButton:checked { background: #315af2; color: white; font-weight: 600; }
#rail QFrame#divider { background: #e6eaf2; max-height: 1px; }
QLabel#heading { font-size: 25px; font-weight: 700; color: #131f38; }
QLabel#title { font-size: 16px; font-weight: 600; color: #182540; }
QLabel#count { color: #3657ba; background: #e4ebff; border-radius: 7px; padding: 3px 9px;
    font-size: 13px; font-weight: 600; }
QLabel#version { font-size: 34px; font-weight: 700; color: #315af2; }
QLabel#muted { color: #63718a; font-size: 13px; }
QLabel#feedback { color: #345184; font-size: 13px; }
QLabel#hint { color: #697991; font-size: 12px; }
QLabel#copied { color: #087a60; font-size: 12px; font-weight: 600; }
QFrame#card, QFrame#listPanel { border: 1px solid #dfe5ef; border-radius: 12px; background: white; }
QFrame#listFooter { border: none; border-top: 1px solid #e6ebf3; }
QLineEdit, QComboBox, QPlainTextEdit, QSpinBox { background: white; padding: 8px 11px; min-height: 20px;
    border: 1px solid #d8dfeb; border-radius: 8px; selection-background-color: #315af2; }
QSpinBox { padding: 4px 7px; }
QComboBox { padding-right: 24px; }
QComboBox::drop-down { border: none; width: 24px; }
QLineEdit:hover, QComboBox:hover, QPlainTextEdit:hover { border-color: #adbdd9; }
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QSpinBox:focus { border-color: #315af2; }
QLineEdit:read-only { color: #5d6a82; background: #f7f8fb; }
QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled { color: #7d8799; background: #f6f8fb; }
QPushButton { border-radius: 8px; padding: 9px 14px; min-height: 18px; background: white;
    border: 1px solid #d8dfeb; color: #30405d; font-weight: 500; }
QPushButton:hover, QPushButton:focus { background: #f5f8ff; border-color: #a5b9fc; color: #224be0; }
QPushButton:pressed { background: #e9effe; }
QPushButton#primary { background: #315af2; border-color: #315af2; color: white; font-weight: 600; }
QPushButton#primary:hover { background: #264de0; }
QPushButton#primary:pressed { background: #1a40c6; }
QPushButton#primary:focus { border-color: #142e9f; }
QPushButton#filter { font-size: 13px; padding: 9px 18px 9px 13px; }
QPushButton#filter::menu-indicator { subcontrol-position: center right; right: 8px; }
QPushButton#filter[active="true"] { background: #f1f5ff; border-color: #b9cbfe; color: #264ed6; }
QPushButton#row, QPushButton#link { color: #2d54db; font-size: 13px; border: none; padding: 5px 6px;
    background: transparent; border-radius: 6px; }
QPushButton#row { background: #ebf1ff; font-weight: 600; }
QPushButton#row[closing="true"] { color: #b44149; background: #fff0f0; }
QPushButton#row[closing="true"]:hover { background: #ffe4e4; }
QPushButton#row:hover, QPushButton#link:hover, QPushButton#row:focus, QPushButton#link:focus {
    background: #dfe8ff; }
QPushButton#detail { color: #50617c; font-size: 13px; border: none; padding: 5px 6px;
    background: transparent; border-radius: 6px; }
QPushButton#detail:hover, QPushButton#detail:focus { color: #254ee1; background: #ebf1ff; }
QPushButton:disabled, QPushButton#primary:disabled, QPushButton#row:disabled, QPushButton#link:disabled {
    color: #8995a9; border-color: #e5e8ef; background: #f2f5f9; }
QMenu, QComboBox QAbstractItemView { background: white; color: #202b43; padding: 5px;
    selection-background-color: #eaf0ff; selection-color: #2344d2; border: 1px solid #dce3ee; }
QMenu::item { padding: 7px 24px; border-radius: 5px; font-size: 13px; }
QMenu::item:selected { color: #224be0; background: #eaf0ff; }
QMenu::separator { height: 1px; background: #e6ebf3; margin: 4px; }
QHeaderView::section { background: #f6f8fc; color: #596983; padding: 10px;
    border: none; border-bottom: 1px solid #e6ebf3; font-size: 13px; font-weight: 500; }
QTableWidget { border: none; background: white; selection-background-color: #eaf0ff; selection-color: #203ba8; }
QTableWidget::item { padding: 0 6px; border-bottom: 1px solid #e8ebf1; font-size: 13px; }
QTableWidget::item:selected { color: #203ba8; background: #eaf0ff; }
QScrollArea, QWidget#content { background: transparent; border: 0; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px 1px; }
QScrollBar::handle:vertical { background: #ccd5e4; min-height: 32px; border-radius: 4px; }
QScrollBar::handle:vertical:hover { background: #acbdd7; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QProgressBar { background: #e5eaff; border: none; border-radius: 3px; max-height: 6px; }
QProgressBar::chunk { background: #315af2; border-radius: 3px; }
QTabBar::tab { color: #57647b; background: transparent; padding: 9px 14px;
    border-bottom: 2px solid #e5e8ef; font-size: 13px; }
QTabBar::tab:selected { color: #315af2; border-color: #315af2; font-weight: 600; }
QTabBar::tab:hover { color: #2449e6; }
QTabBar#sources::tab { background: white; font-size: 14px; padding: 8px 16px;
    border: 1px solid #dfe5ef; border-right: 0; }
QTabBar#sources::tab:first { border-top-left-radius: 8px; border-bottom-left-radius: 8px; }
QTabBar#sources::tab:last { border-top-right-radius: 8px; border-bottom-right-radius: 8px;
    border-right: 1px solid #dfe5ef; }
QTabBar#sources::tab:selected { background: #e4ecff; color: #254ee1; border-color: #cbd9fc; }
"""
