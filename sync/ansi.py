"""
sync/ansi.py — Helpers de color y formato ANSI compartidos.

Usado por sync/console.py y qobuz/console.py para mantener
una paleta visual consistente en toda la aplicación.
"""
from __future__ import annotations

import os
import re
import sys


# ---------------------------------------------------------------------------
# Activación de ANSI en Windows
# ---------------------------------------------------------------------------

def _supports_color() -> bool:
    if sys.platform == "win32":
        try:
            import ctypes
            import ctypes.wintypes
            kernel32: ctypes.WinDLL = ctypes.windll.kernel32  # type: ignore[attr-defined]
            set_mode  = kernel32["SetConsoleMode"]
            get_handle = kernel32["GetStdHandle"]
            set_mode(get_handle(-11), 7)
            return True
        except Exception:
            return False
    return hasattr(sys.stdout, "isatty") and sys.stdout.isatty()


_COLOR = _supports_color()


def _c(code: str, text: str) -> str:
    return f"{code}{text}\033[0m" if _COLOR else text


# ---------------------------------------------------------------------------
# Paleta de colores
# ---------------------------------------------------------------------------

def bold_green(t: str)   -> str: return _c("\033[1;32m", t)
def bold_yellow(t: str)  -> str: return _c("\033[1;33m", t)
def bold_red(t: str)     -> str: return _c("\033[1;31m", t)
def bold_cyan(t: str)    -> str: return _c("\033[1;36m", t)
def bold(t: str)         -> str: return _c("\033[1m",    t)
def white(t: str)        -> str: return _c("\033[97m",   t)
def dim(t: str)          -> str: return _c("\033[2m",    t)


# ---------------------------------------------------------------------------
# Helpers de layout
# ---------------------------------------------------------------------------

def clear() -> None:
    os.system("cls" if sys.platform == "win32" else "clear")


def vis_len(s: str) -> int:
    """Longitud visual de un string ignorando códigos ANSI."""
    return len(re.sub(r"\033\[[0-9;]*m", "", s))


def short(text: str, max_len: int) -> str:
    """Trunca un string a max_len caracteres añadiendo '…' si es necesario."""
    if len(text) <= max_len:
        return text
    return "…" + text[-(max_len - 1):]


# ---------------------------------------------------------------------------
# Componentes de caja (box drawing)
# ---------------------------------------------------------------------------

# Ancho interior de todas las cajas del proyecto
BOX_W = 72

# Anchos fijos de columnas del menú
KEY_W   = 3   # "[1]"
LABEL_W = 21  # label de opción


def box_top() -> None:
    print(bold_cyan("╔" + "═" * BOX_W + "╗"))


def box_mid() -> None:
    print(bold_cyan("╠" + "═" * BOX_W + "╣"))


def box_bot() -> None:
    print(bold_cyan("╚" + "═" * BOX_W + "╝"))


def box_div() -> None:
    print(bold_cyan("╟") + dim("─" * BOX_W) + bold_cyan("╢"))


def box_title(title: str) -> None:
    pad_l = (BOX_W - len(title)) // 2
    pad_r = BOX_W - len(title) - pad_l
    print(bold_cyan("║") + " " * pad_l + bold_cyan(title) + " " * pad_r + bold_cyan("║"))


def box_row(content: str) -> None:
    """Imprime una línea dentro de la caja con padding exacto."""
    pad = max(0, BOX_W - vis_len(content))
    print(bold_cyan("║") + content + " " * pad + bold_cyan("║"))


def menu_option(key: str, label: str, desc: str, highlight: bool = False) -> None:
    """Fila de opción de menú con columnas de ancho fijo."""
    kc = bold_green if highlight else white
    lc = bold_green if highlight else white
    k  = kc(key.ljust(KEY_W))
    lb = lc(label.ljust(LABEL_W))
    ds = dim(desc)
    box_row(f"  {k}   {lb}  {ds}")


def section(title: str) -> None:
    """Encabezado de sección dentro del contenido (fuera de caja)."""
    print(f"\n  {bold_cyan(title)}")
    print(f"  {dim('─' * BOX_W)}")


