"""
flac_organizer/qobuz/__init__.py
=================================
Paquete Qobuz. Contiene:

    api.py        — PrivateAPI  (cliente HTTP de la API privada de Qobuz)
    catalog.py    — scan_library, save_catalog, load_catalog
    checker.py    — find_artist_id, fetch_discography, compare_artist, run_check
    downloader.py — download_album, download_batch, load_queue_from_report

Este __init__ también provee las constantes que api.py necesita en tiempo
de importacion (FOUND_PLAYWRIGHT, DIR_HOME, DIR_TEMP, _config).
"""
from __future__ import annotations

import configparser
import pathlib

# ---------------------------------------------------------------------------
# Constantes requeridas por api.py
# ---------------------------------------------------------------------------
try:
    import playwright  # noqa: F401
    FOUND_PLAYWRIGHT = True
except ImportError:
    FOUND_PLAYWRIGHT = False

DIR_HOME = pathlib.Path.home() / ".minim"
DIR_TEMP = pathlib.Path.home() / ".minim" / "tmp"
DIR_HOME.mkdir(parents=True, exist_ok=True)
DIR_TEMP.mkdir(parents=True, exist_ok=True)

_config = configparser.ConfigParser()
_cfg_file = DIR_HOME / "minim.cfg"
if _cfg_file.exists():
    _config.read(_cfg_file, encoding="utf-8")

# ---------------------------------------------------------------------------
# Exports públicos
# ---------------------------------------------------------------------------
from .api        import PrivateAPI                                          # noqa: E402
from .catalog    import scan_library, save_catalog, load_catalog            # noqa: E402
from .checker    import (find_artist_id, fetch_discography,                 # noqa: E402
                         compare_artist, run_check)
from .downloader import (download_album, download_batch,                    # noqa: E402
                         load_queue_from_report)
from .console    import run_menu as run_qobuz_menu                          # noqa: E402

__all__ = [
    # constantes
    "FOUND_PLAYWRIGHT", "DIR_HOME", "DIR_TEMP", "_config",
    # api
    "PrivateAPI",
    # catalog
    "scan_library", "save_catalog", "load_catalog",
    # checker
    "find_artist_id", "fetch_discography", "compare_artist", "run_check",
    # downloader
    "download_album", "download_batch", "load_queue_from_report",
    # menu
    "run_qobuz_menu",
]

