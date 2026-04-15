"""
console.py — Interacción con el usuario en terminal.

Responsabilidades
-----------------
- Mostrar el menú de opciones al usuario
- Configurar el logging (solo archivo, para no interferir con tqdm)
- Mostrar progreso en tiempo real con tqdm.write() sin romper la barra
- Orquestar el pipeline completo: descubrir → procesar → reportar
- Guardar los cachés al finalizar (incluso con Ctrl+C)

Lo que NO hace
--------------
- Lógica de comparación de álbumes  → service.py
- Acceso a archivos / metadatos     → repositories.py
- Formato de CSV o resumen final    → reports.py
"""

from __future__ import annotations

import logging
import os
import re
import sys

from tqdm import tqdm

from .cache import MD5Cache
from .auditor import SourceAuditor
from .dedup import DedupService, DuplicatePair, DedupResult, BadNameEntry, ArtistFixService
from .models import SyncStatus, AlbumResult, AlbumWarning, WarningType
from .reports import ReportService
from .repositories import LibraryRepository, SourceRepository
from .service import SyncService


# ---------------------------------------------------------------------------
# Colores ANSI
# ---------------------------------------------------------------------------

def _supports_color() -> bool:
    if sys.platform == "win32":
        try:
            import ctypes
            import ctypes.wintypes
            kernel32: ctypes.WinDLL = ctypes.windll.kernel32  # type: ignore[attr-defined]
            set_mode = kernel32["SetConsoleMode"]
            get_handle = kernel32["GetStdHandle"]
            set_mode(get_handle(-11), 7)
            return True
        except Exception:
            return False
    return hasattr(sys.stdout, "isatty") and sys.stdout.isatty()


_COLOR = _supports_color()

def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _COLOR else text

def _green(t: str)       -> str: return _c("32",   t)
def _yellow(t: str)      -> str: return _c("33",   t)
def _red(t: str)         -> str: return _c("31",   t)
def _cyan(t: str)        -> str: return _c("36",   t)
def _magenta(t: str)     -> str: return _c("35",   t)
def _white(t: str)       -> str: return _c("97",   t)
def _dim(t: str)         -> str: return _c("2",    t)
def _bold(t: str)        -> str: return _c("1",    t)
def _bold_cyan(t: str)   -> str: return _c("1;36", t)
def _bold_green(t: str)  -> str: return _c("1;32", t)
def _bold_yellow(t: str) -> str: return _c("1;33", t)
def _bold_red(t: str)    -> str: return _c("1;31", t)


# ---------------------------------------------------------------------------
# Layout — ancho fijo para alineación consistente
# ---------------------------------------------------------------------------

W = 72   # ancho interior del marco (entre ║ y ║)


def _rule(char: str = "─", color_fn=_dim) -> str:
    return color_fn(char * W)


def _box_line(content: str) -> str:
    """Línea interior del marco: │ content │"""
    return _dim("│") + content + _dim("│")


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def setup_logging(log_file: str) -> None:
    os.makedirs(os.path.dirname(log_file), exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    root.addHandler(handler)


# ---------------------------------------------------------------------------
# Helpers de display
# ---------------------------------------------------------------------------

def _short(path: str, max_len: int = 48) -> str:
    """Trunca por la izquierda para preservar el nombre del álbum."""
    return path if len(path) <= max_len else "…" + path[-(max_len - 1):]


def _display_result(result: AlbumResult, bar: tqdm) -> None:
    """
    Escribe resultados relevantes sin romper la barra de progreso.
      NEW  → verde        ALT → amarillo        ERR → rojo
    SKIPPED es silencioso.
    """
    if result.status == SyncStatus.NEW:
        suffix = _dim(f" [{result.disk_suffix}]") if result.disk_suffix else ""
        bar.write(f"  {_bold_green('[ NEW ]')}  {_short(result.dest_path)}{suffix}")

    elif result.status == SyncStatus.ALT:
        suffix = _dim(f" [{result.disk_suffix}]") if result.disk_suffix else ""
        bar.write(f"  {_bold_yellow('[ ALT ]')}  {_short(result.dest_path)}{suffix}")
        for t in result.alt_tracks:
            reason = result.alt_reasons.get(t, "")
            reason_str = _dim(f"  ↳  {reason}") if reason else ""
            bar.write(f"           {_dim(t)}{reason_str}")

    elif result.status == SyncStatus.ERROR:
        bar.write(f"  {_bold_red('[ ERR ]')}  {_short(result.source_path)}")
        if result.error_msg:
            bar.write(f"           {_dim(result.error_msg)}")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _strip_quality(name: str) -> str:
    """Elimina el quality tag '[24bit-96.0kHz]' y extensiones del nombre de carpeta."""
    name = re.sub(r"\s*\[\d+bit-[\d.]+kHz]", "", name)
    name = re.sub(r",?\s*FLAC.*$", "", name, flags=re.IGNORECASE)
    return name.strip()


def _vis_len(s: str) -> int:
    """Longitud visible de un string ignorando códigos ANSI."""
    return len(re.sub(r"\033\[[0-9;]*m", "", s))


def _clear() -> None:
    """Limpia la consola (Windows y Unix)."""
    os.system("cls" if sys.platform == "win32" else "clear")


# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------

def _inner(content: str) -> None:
    """Imprime una línea dentro del marco con padding exacto hasta ║ derecho.
    Estructura: ║ + content(vis) + padding + ║   total = W + 2
    """
    vis = _vis_len(content)
    pad = max(0, W - vis)
    print(_bold_cyan("║") + content + " " * pad + _bold_cyan("║"))


def _inner_div() -> None:
    print(_bold_cyan("╟") + _dim("─" * W) + _bold_cyan("╢"))


# Anchos de columna fijos para filas de menú.
# Cada fila empieza con un espacio de margen " " ya incluido en el content.
# Estructura visible: " " + " [K] " + " " + label + " " + desc
_KEY_W   = 3    # "[1]"
_LABEL_W = 21   # "Sync Music Library" cabe en 21 con padding


def _opt_row(key: str, key_fn, label: str, label_fn, desc: str) -> None:
    """Fila de menú con columnas de ancho fijo. Delega el padding a _inner."""
    k = key_fn(key.ljust(_KEY_W))
    l = label_fn(label.ljust(_LABEL_W))
    d = _dim(desc)
    _inner(f"  {k}   {l}  {d}")


def _print_header(source: str, destination: str, highlight: int = 1) -> None:
    title  = "CRATE  CURATOR"
    # Cada columna ocupa la mitad del ancho interior (W=72 → 36 cada una)
    COL    = W // 2   # 36

    def _cell(key: str, label: str, active: bool) -> str:
        """Celda de una columna: '  [K]  Label' con ancho fijo = COL."""
        k_fn = _bold_green if active else _white
        l_fn = _bold_green if active else _white
        k    = k_fn(key)
        l    = l_fn(label)
        content = f"  {k}   {l}"
        pad = COL - _vis_len(content)
        return content + " " * max(0, pad)

    def _row(n_left: int, key_left: str, label_left: str,
             n_right: int, key_right: str, label_right: str) -> None:
        left  = _cell(key_left,  label_left,  n_left  == highlight)
        right = _cell(key_right, label_right, n_right == highlight)
        print(_bold_cyan("║") + left + right + _bold_cyan("║"))

    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    pad_l = (W - len(title)) // 2
    pad_r = W - len(title) - pad_l
    print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _row(1, "[1]", "Sync Music Library", 2, "[2]", "Utils")
    _row(3, "[3]", "Settings",           0, "[0]", "Exit")
    print(_bold_cyan("╚" + "═" * W + "╝"))



# ---------------------------------------------------------------------------
# Settings submenu
# ---------------------------------------------------------------------------

_SETTINGS       = object()
_BACK           = object()
_CHANGE_PATHS_S = object()
_INVAL_SRC      = object()
_INVAL_DST      = object()

# Sync Music Library sentinels
_SYNC_LIBRARY = object()
_UTILS        = object()

# Qobuz submenu
_QOBUZ_MENU        = object()
_QOBUZ_ALL_LIBRARY = object()
_QOBUZ_FROM_FILE   = object()
_QOBUZ_FROM_ARTIST = object()

# Utils (Library cleanup)
_CLEANUP_DEDUP    = object()
_CLEANUP_BADNAMES = object()
_CLEANUP_DATEFIX  = object()
_CLEANUP_ARTIST   = object()
_CLEANUP_AUDIT    = object()


def _print_settings_header(highlight: int = 0) -> None:
    title = "SETTINGS"

    def _opt(n: int, key: str, label: str, desc: str) -> None:
        if n == highlight:
            _opt_row(key, _bold_green, label, _bold_green, desc)
        else:
            _opt_row(key, _white, label, _white, desc)

    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    pad_l = (W - len(title)) // 2
    pad_r = W - len(title) - pad_l
    print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _opt(1, "[1]", "Change paths",            "— update Source / Destination")
    _opt(2, "[2]", "Invalidate Source cache", "— force rehash on next run")
    _opt(3, "[3]", "Invalidate Dest. cache",  "— force rehash on next run")
    _opt_row("[0]", _dim, "Back", _dim,        "")
    print(_bold_cyan("╚" + "═" * W + "╝"))


def _ask_settings() -> object:
    """Lee la opción del submenú Settings."""
    print()
    choice = input(f"  {_bold('›')} ").strip()

    if choice == "0":
        return _BACK
    if choice in ("1", "2", "3"):
        n = int(choice)
        _clear()
        _print_settings_header(highlight=n)
        if choice == "1": return _CHANGE_PATHS_S
        if choice == "2": return _INVAL_SRC
        if choice == "3": return _INVAL_DST

    print(f"\n  {_bold_red('[!]')}  Invalid option — enter 0, 1, 2 or 3.")
    return _ask_settings()


def _invalidate_cache(cache_file: str, label: str, logger: logging.Logger) -> None:
    """
    Pide confirmación y borra el archivo de caché indicado.
    Advierte al usuario del impacto en el tiempo de procesamiento.
    """
    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    title = "INVALIDATE  CACHE"
    pad_l = (W - len(title)) // 2
    pad_r = W - len(title) - pad_l
    print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _inner(f"  {_bold_yellow('Cache  :')}  {_white(label)}")
    _inner(f"  {_bold_yellow('File   :')}  {_dim(_short(cache_file, W - 12))}")
    _inner_div()
    _inner(f"  {_bold_red('⚠  Warning')}")
    _inner(_dim("  Deleting this cache forces a full MD5 rehash"))
    _inner(_dim("  on the next run, which may take several minutes"))
    _inner(_dim("  depending on the size of your collection."))
    _inner_div()
    _inner(f"  {_white('[Y]')}  {_dim('— Yes, delete the cache')}")
    _inner(f"  {_dim('[N / Enter]  — Cancel')}")
    print(_bold_cyan("╚" + "═" * W + "╝"))
    print()

    confirm = input(f"  {_bold('›')} ").strip().lower()
    if confirm == "y":
        try:
            if os.path.exists(cache_file):
                os.remove(cache_file)
                print(f"\n  {_bold_green('[✓]')}  {label} cache deleted successfully.\n")
                logger.info("Cache invalidated: %s", cache_file)
            else:
                print(f"\n  {_dim('[—]')}  Cache file not found — nothing to delete.\n")
        except OSError as exc:
            print(f"\n  {_bold_red('[!]')}  Could not delete cache: {exc}\n")
            logger.error("Failed to delete cache %s: %s", cache_file, exc)
    else:
        print(f"\n  {_dim('[—]')}  Cancelled.\n")



# ---------------------------------------------------------------------------
# Qobuz submenu
# ---------------------------------------------------------------------------

def _print_qobuz_header(highlight: int = 0) -> None:
    title = "SYNC  TO  QOBUZ"

    def _opt(n: int, key: str, label: str, desc: str) -> None:
        if n == highlight:
            _opt_row(key, _bold_green, label, _bold_green, desc)
        else:
            _opt_row(key, _white, label, _white, desc)

    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    pad_l = (W - len(title)) // 2
    pad_r = W - len(title) - pad_l
    print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _opt(1, "[1]", "All library",   "— compare every artist vs Qobuz")
    _opt(2, "[2]", "From file",     "— load artist list from a text file")
    _opt(3, "[3]", "Single artist", "— compare one artist vs Qobuz")
    _opt_row("[0]", _dim, "Back", _dim, "")
    print(_bold_cyan("╚" + "═" * W + "╝"))


def _ask_qobuz_mode() -> object:
    print()
    choice = input(f"  {_bold('›')} ").strip()
    if choice == "0":
        return _BACK
    if choice in ("1", "2", "3"):
        n = int(choice)
        _clear()
        _print_qobuz_header(highlight=n)
        if choice == "1": return _QOBUZ_ALL_LIBRARY
        if choice == "2": return _QOBUZ_FROM_FILE
        if choice == "3": return _QOBUZ_FROM_ARTIST
    print(f"\n  {_bold_red('[!]')}  Invalid option — enter 0, 1, 2 or 3.")
    return _ask_qobuz_mode()


def _run_qobuz_pipeline(library: str, report_folder: str,
                        artist_filter: "list[str] | None" = None) -> None:
    """
    Compara la biblioteca local contra Qobuz artista a artista.
    Genera un JSON de reporte en report_folder.
    Si artist_filter es None procesa toda la biblioteca.

    Estrategia anti-rate-limit:
      - Un request de búsqueda (search_artists) por artista.
      - Un request de discografía (get_artist+albums) por artista.
      - Pausa DELAY_BETWEEN_ARTISTS segundos entre artistas.
      - La comparación es local (sin más requests a la API).
    """
    import time
    import json
    import datetime

    DELAY_BETWEEN_ARTISTS = 1.5   # segundos entre artistas

    try:
        from qobuz import PrivateAPI, find_artist_id, fetch_discography
        from qobuz import compare_artist, scan_library, save_catalog, load_catalog
    except ImportError as exc:
        print(f"\n  {_bold_red('[!]')}  Qobuz module not available: {exc}\n")
        return

    logger = logging.getLogger(__name__)

    # ---- 1. Inicializar API -----------------------------------------------
    print(f"\n  {_dim('Initializing Qobuz API...')}", end="", flush=True)
    try:
        api = PrivateAPI()
        print(f"\r  {_bold_green('[OK ]')}  Qobuz API ready              ")
    except Exception as exc:
        print(f"\r  {_bold_red('[!]')}  Cannot initialize Qobuz API: {exc}\n")
        return

    # ---- 2. Catálogo local ------------------------------------------------
    catalog_path = os.path.join(report_folder, "library_catalog.json")
    print(f"  {_dim('Scanning local library...')}")

    if os.path.exists(catalog_path):
        catalog = load_catalog(catalog_path)
        print(f"  {_bold_green('[OK ]')}  Catalog loaded  "
              f"{_dim(f'({len(catalog)} artists)')}")
    else:
        catalog = scan_library(library)
        save_catalog(catalog, catalog_path)
        print(f"  {_bold_green('[OK ]')}  Library scanned  "
              f"{_dim(f'({len(catalog)} artists)')}")

    # ---- 3. Filtrar artistas ----------------------------------------------
    if artist_filter:
        artists_to_check = {
            k: v for k, v in catalog.items()
            if k in artist_filter
        }
        not_found = [a for a in artist_filter if a not in catalog]
        if not_found:
            print(f"\n  {_bold_yellow('[!]')}  Not found in library: "
                  f"{_dim(', '.join(not_found))}")
    else:
        artists_to_check = catalog

    total_artists = len(artists_to_check)
    if not total_artists:
        print(f"\n  {_bold_red('[!]')}  No artists to process.\n")
        return

    print(f"\n  {_dim('Processing')}  {_bold_cyan(str(total_artists))}  "
          f"{_dim('artist(s)...')}\n")

    # ---- 4. Comparar artista a artista ------------------------------------
    report: dict = {}
    upgrades_total = 0
    missing_total  = 0

    for idx, (artist_name, local_albums) in enumerate(artists_to_check.items(), 1):
        prefix = f"  [{idx:>3}/{total_artists}]  {_white(artist_name[:35].ljust(35))}"

        qobuz_id = find_artist_id(api, artist_name)
        if qobuz_id is None:
            print(f"{prefix}  {_dim('— not found on Qobuz')}")
            report[artist_name] = {
                "error": "Not found on Qobuz",
                "upgrades_available": [], "missing_in_local": [], "up_to_date": [],
            }
            time.sleep(DELAY_BETWEEN_ARTISTS)
            continue

        qobuz_albums = fetch_discography(api, qobuz_id)
        result       = compare_artist(local_albums, qobuz_albums, artist_name)
        report[artist_name] = result

        u  = len(result["upgrades_available"])
        m  = len(result["missing_in_local"])
        upgrades_total += u
        missing_total  += m

        status = ""
        if u:   status += f"  {_bold_yellow(f'⬆ {u}')}"
        if m:   status += f"  {_bold_red(f'○ {m}')}"
        if not u and not m: status = f"  {_dim('✓ up to date')}"
        print(f"{prefix}{status}")

        logger.info("Qobuz check: %s — %d upgrades, %d missing", artist_name, u, m)

        # Pausa cortés entre artistas para no saturar la API
        if idx < total_artists:
            time.sleep(DELAY_BETWEEN_ARTISTS)

    # ---- 5. Guardar reporte -----------------------------------------------
    ts          = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    report_path = os.path.join(report_folder, f"qobuz_report_{ts}.json")
    os.makedirs(report_folder, exist_ok=True)
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    # ---- 6. Resumen -------------------------------------------------------
    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    _inner(_bold_cyan("  QOBUZ  SYNC  COMPLETE"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _inner(_dim("  Artists processed  :  ") + _bold(str(total_artists)))
    _inner_div()
    _inner("  " + _bold_yellow(f"[ ⬆ ]  {upgrades_total:>4}") + _dim("  album(s) with better quality on Qobuz"))
    _inner("  " + _bold_red(  f"[ ○ ]  {missing_total:>4}")  + _dim("  album(s) not in local library"))
    _inner_div()
    _inner(_dim("  Report saved  →  ") + _white(_short(report_path, W - 20)))
    print(_bold_cyan("╚" + "═" * W + "╝"))
    print()
    input(f"  {_dim('Press Enter to return to menu…')}")


# ---------------------------------------------------------------------------
# Menú principal  (3 opciones)
# ---------------------------------------------------------------------------

def _ask_mode(source: str, destination: str) -> "object | None":
    """Lee la opción principal y devuelve el sentinel correspondiente."""
    print()
    choice = input(f"  {_bold('›')} ").strip()

    if choice in ("0", "1", "2", "3"):
        n = int(choice)
        if choice == "0": return None
        if choice == "1": return _SYNC_LIBRARY
        if choice == "2": return _UTILS
        if choice == "3": return _SETTINGS

    print(f"\n  {_bold_red('[!]')}  Invalid option — enter 0–3.")
    return _ask_mode(source, destination)


# ---------------------------------------------------------------------------
# Sync Music Library submenu
# ---------------------------------------------------------------------------

def _print_sync_library_header(highlight: int = 0) -> None:
    title = "SYNC  MUSIC  LIBRARY"

    def _opt(n: int, key: str, label: str, desc: str) -> None:
        if n == highlight:
            _opt_row(key, _bold_green, label, _bold_green, desc)
        else:
            _opt_row(key, _white, label, _white, desc)

    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    pad_l = (W - len(title)) // 2
    pad_r = W - len(title) - pad_l
    print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _opt(1, "[1]", "External Library", "— analyze & sync from Source folder")
    _opt(2, "[2]", "Qobuz",            "— compare library vs Qobuz catalog")
    _opt_row("[0]", _dim, "Back", _dim, "")
    print(_bold_cyan("╚" + "═" * W + "╝"))


def _ask_sync_library_mode() -> object:
    print()
    choice = input(f"  {_bold('›')} ").strip()
    if choice == "0":
        return _BACK
    if choice in ("1", "2"):
        if choice == "1": return _SYNC_LIBRARY_EXT
        if choice == "2": return _QOBUZ_MENU
    print(f"\n  {_bold_red('[!]')}  Invalid option — enter 0, 1 or 2.")
    return _ask_sync_library_mode()


_SYNC_LIBRARY_EXT = object()   # sentinel External Library


# ---------------------------------------------------------------------------
# External Library — analyze-first flow
# ---------------------------------------------------------------------------

def _run_external_library_flow(
    source_repo:       SourceRepository,
    library_repo:      LibraryRepository,
    source_cache:      MD5Cache,
    library_cache:     MD5Cache,
    reporter:          ReportService,
    min_tracks:        int   = 3,
    min_duration_sec:  int   = 60,
    short_track_ratio: float = 0.33,
) -> None:
    """
    1. Corre el análisis (dry-run) + auditoría de calidad de Source
    2. Muestra pantalla de resultados con sección de warnings
    3. Si el usuario elige copiar, lanza la copia y muestra resumen final
    """
    logger = logging.getLogger(__name__)

    auditor          = SourceAuditor(source_repo, min_tracks, min_duration_sec, short_track_ratio)
    results, entries, warnings = _run_analysis(
        source_repo, library_repo, source_cache, library_cache, auditor=auditor
    )
    if results is None:
        return

    csv_path   = reporter.save_csv(results)
    audit_path = reporter.save_audit_csv(warnings) if warnings else None
    logger.info("Analysis complete. Sync CSV: %s", csv_path)
    if audit_path:
        logger.info("Audit warnings: %d  →  %s", len(warnings), audit_path)

    _show_analysis_results(
        results=results,
        warnings=warnings,
        reporter=reporter,
        csv_path=csv_path,
        audit_path=audit_path,
        source_repo=source_repo,
        library_repo=library_repo,
        source_cache=source_cache,
        library_cache=library_cache,
    )


def _run_analysis(
    source_repo:       SourceRepository,
    library_repo:      LibraryRepository,
    source_cache:      MD5Cache,
    library_cache:     MD5Cache,
    auditor:           "SourceAuditor | None" = None,
) -> "tuple[list, list, list] | tuple[None, None, None]":
    """
    Dry-run pipeline fusionado con auditoría de Source.
    Devuelve (results, entries, warnings) o (None, None, None) si no hay álbumes.
    Ambas operaciones se ejecutan en el mismo loop con una sola barra de progreso.
    """
    logger  = logging.getLogger(__name__)
    service = SyncService(source_repo, library_repo)

    entries = source_repo.collect_album_paths()
    if not entries:
        print(f"\n  {_bold_red('[!]')}  No albums found in Source — check the path.\n")
        logger.warning("No albums found in source.")
        return None, None, None

    multi      = sum(1 for e in entries if e.disk_suffix)
    albums_str = f"{len(entries)} album{'s' if len(entries) != 1 else ''}"
    print(f"\n  {_dim('External library —')}  {_bold_cyan(albums_str)} found\n")
    logger.info("Albums: %d total (%d multi-disc)", len(entries), multi)

    results:  list = []
    warnings: list = []
    bar_fmt = "  " + _bold_green("Analyzing...") + "  {bar:20}  {n_fmt:>4}/{total_fmt}  {elapsed}"

    try:
        with tqdm(
            total=len(entries), desc="", unit="",
            bar_format=bar_fmt, dynamic_ncols=False,
            ncols=90, mininterval=0.1, leave=True, file=sys.stderr,
        ) as bar:
            for entry in entries:
                result = service.process_album(entry, copy_enabled=False)
                results.append(result)
                if auditor:
                    warnings.extend(auditor.audit_album(entry, metadata=result.metadata))
                bar.update(1)
    finally:
        source_cache.save_compact(source_repo.get_all_seen_files())
        library_cache.save()
        source_repo.reset_seen_files()

    return results, entries, warnings


def _show_analysis_results(
    results:       list,
    warnings:      list,
    reporter:      ReportService,
    csv_path:      str,
    audit_path:    "str | None",
    source_repo:   SourceRepository,
    library_repo:  LibraryRepository,
    source_cache:  MD5Cache,
    library_cache: MD5Cache,
) -> None:
    """Pantalla de resultados del análisis con opciones de copia."""
    new_r   = [r for r in results if r.status == SyncStatus.NEW]
    alt_r   = [r for r in results if r.status == SyncStatus.ALT]
    skipped = [r for r in results if r.status == SyncStatus.SKIPPED]
    err_r   = [r for r in results if r.status == SyncStatus.ERROR]
    total   = len(results)

    few_r   = [w for w in warnings if w.warning_type == WarningType.FEW_TRACKS]
    short_r = [w for w in warnings if w.warning_type == WarningType.SHORT_TRACKS]

    def _draw_box() -> None:
        print()
        print(_bold_cyan("╔" + "═" * W + "╗"))
        title = "ANALYSIS  COMPLETE"
        pad_l = (W - len(title)) // 2
        pad_r = W - len(title) - pad_l
        print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
        print(_bold_cyan("╠" + "═" * W + "╣"))
        _inner(_dim("  Source      :  ") + _white(_short(source_repo._source, W - 20)))
        _inner(_dim("  Destination :  ") + _white(_short(library_repo._library, W - 20)))
        print(_bold_cyan("╠" + "═" * W + "╣"))
        # --- Conteos ---
        _inner("  " + _bold_green("[ NEW ]") + f"  {len(new_r):>4}  " + _dim("album(s) not in Destination"))
        _inner("  " + _dim(f"[ --- ]  {len(skipped):>4}  album(s) already in sync"))
        if alt_r:
            _inner("  " + _bold_yellow("[ ALT ]") + f"  {len(alt_r):>4}  " + _dim("album(s) with differing tracks"))
        if err_r:
            _inner("  " + _bold_red("[ ERR ]") + f"  {len(err_r):>4}  " + _dim("error(s) — check the log"))
        if few_r:
            _inner("  " + _bold_yellow("[ WRN ]") + f"  {len(few_r):>4}  " + _dim("incomplete album(s)  (few tracks)"))
        if short_r:
            _inner("  " + _bold_yellow("[ WRN ]") + f"  {len(short_r):>4}  " + _dim("corrupted album(s)  (short tracks)"))
        # --- Total + reportes (misma sección, labels alineados) ---
        _inner_div()
        _inner(_dim("  Analyzed       : ") + _bold(str(total)))
        if audit_path:
            _inner(_dim("  Audit report   : ") + _white(os.path.basename(audit_path)))
        _inner(_dim("  Sync report    : ") + _white(os.path.basename(csv_path)))
        _inner(_dim("  Location       : ") + _dim(_short(os.path.dirname(csv_path), W - 18)))
        # --- Opciones (una sola sección) ---
        print(_bold_cyan("╠" + "═" * W + "╣"))
        if new_r or alt_r:
            _inner(f"  {_white('[1]')}  {_dim('— Copy new albums only')}")
            _inner(f"  {_white('[2]')}  {_dim('— Copy new albums + ALT tracks')}")
        _inner(f"  {_dim('[Enter]  — Return to menu')}")
        print(_bold_cyan("╚" + "═" * W + "╝"))
        print()

    while True:
        _draw_box()
        choice = input(f"  {_bold('›')} ").strip().lower()

        if choice in ("1", "2") and (new_r or alt_r):
            _run_copy(
                source_repo=source_repo,
                library_repo=library_repo,
                source_cache=source_cache,
                library_cache=library_cache,
                reporter=reporter,
                copy_alt=(choice == "2"),
            )
        return


def _run_copy(
    source_repo:   SourceRepository,
    library_repo:  LibraryRepository,
    source_cache:  MD5Cache,
    library_cache: MD5Cache,
    reporter:      ReportService,
    copy_alt:      bool,
) -> None:
    """Pipeline de copia + pantalla de resumen final."""
    logger  = logging.getLogger(__name__)
    service = SyncService(source_repo, library_repo)

    mode_log = "COPY+ALT" if copy_alt else "COPY"
    mode     = "Syncing (NEW + ALT)..." if copy_alt else "Syncing (NEW only)..."
    logger.info("Copy pipeline started [mode: %s]", mode_log)

    entries = source_repo.collect_album_paths()
    if not entries:
        print(f"\n  {_bold_red('[!]')}  No albums found in Source.\n")
        return

    results = []
    bar_fmt = "  " + _bold_green(mode) + "  {bar:20}  {n_fmt:>4}/{total_fmt}  {elapsed}"

    try:
        with tqdm(
            total=len(entries), desc="", unit="",
            bar_format=bar_fmt, dynamic_ncols=False,
            ncols=90, mininterval=0.1, leave=True, file=sys.stderr,
        ) as bar:
            for entry in entries:
                result = service.process_album(entry, copy_enabled=True, copy_alt=copy_alt)
                results.append(result)
                bar.update(1)
    finally:
        source_cache.save_compact(source_repo.get_all_seen_files())
        library_cache.save()
        source_repo.reset_seen_files()

    csv_path = reporter.save_csv(results)
    logger.info("Copy complete. CSV: %s", csv_path)

    new_r = [r for r in results if r.status == SyncStatus.NEW]
    alt_r = [r for r in results if r.status == SyncStatus.ALT]
    skipped = [r for r in results if r.status == SyncStatus.SKIPPED]
    err_r = [r for r in results if r.status == SyncStatus.ERROR]

    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    title = "SYNC  COMPLETE"
    pad_l = (W - len(title)) // 2
    pad_r = W - len(title) - pad_l
    print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _inner(_dim("  Total processed  :  ") + _bold(str(len(results))))
    _inner_div()
    _inner("  " + _bold_green("[ NEW ]") + f"  {len(new_r):>4}  " + _dim("album(s) copied to Destination"))
    _inner("  " + _bold_yellow("[ ALT ]") + f"  {len(alt_r):>4}  " + _dim("album(s) with differing tracks"))
    _inner("  " + _dim(f"[ --- ]  {len(skipped):>4}  album(s) already in sync"))
    if err_r:
        _inner("  " + _bold_red("[ ERR ]") + f"  {len(err_r):>4}  " + _dim("error(s) — check the log"))
    _inner_div()
    report_name = os.path.basename(csv_path)
    report_dir  = os.path.dirname(csv_path)
    _inner(_dim("  Report  ") + _white(report_name) + _dim("  generated in:"))
    _inner(_dim("  ") + _dim(_short(report_dir, W - 4)))
    _inner(f"  {_dim('[Enter]  — Return to menu')}")
    print(_bold_cyan("╚" + "═" * W + "╝"))
    print()

    input(f"  {_bold('›')} ")


# ---------------------------------------------------------------------------
# Change paths dialog
# ---------------------------------------------------------------------------

def _ask_paths(current_source: str, current_dest: str) -> "tuple[str, str]":
    """Pide nuevas rutas. Enter conserva el valor actual. Valida existencia."""
    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    title = "CHANGE  PATHS"
    pad_l = (W - len(title)) // 2
    pad_r = W - len(title) - pad_l
    print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _inner(_dim("  Source      :  ") + _white(current_source or "(not set)"))
    _inner(_dim("  Destination :  ") + _white(current_dest  or "(not set)"))
    print(_bold_cyan("╚" + "═" * W + "╝"))

    print()
    new_source = input(f"  {_dim('New Source      — Enter to keep ›')} ").strip()
    if new_source:
        if not os.path.isdir(new_source):
            print(f"  {_bold_red('[!]')}  Path not found — keeping previous.")
            new_source = current_source
    else:
        new_source = current_source

    print()
    new_dest = input(f"  {_dim('New Destination — Enter to keep ›')} ").strip()
    if new_dest:
        if not os.path.isdir(new_dest):
            print(f"  {_bold_red('[!]')}  Path not found — keeping previous.")
            new_dest = current_dest
    else:
        new_dest = current_dest

    return new_source, new_dest



# ---------------------------------------------------------------------------
# Library Cleanup submenu
# ---------------------------------------------------------------------------

def _print_cleanup_header(highlight: int = 0) -> None:
    title = "LIBRARY  CLEANUP"

    def _opt(n: int, key: str, label: str, desc: str) -> None:
        if n == highlight:
            _opt_row(key, _bold_green, label, _bold_green, desc)
        else:
            _opt_row(key, _white, label, _white, desc)

    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    pad_l = (W - len(title)) // 2
    pad_r = W - len(title) - pad_l
    print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _opt(1, "[1]", "Date duplicates",  "— find YYYY-MM-DD / YYYY same-quality pairs")
    _opt(2, "[2]", "Malformed names",  "— find folders with unexpected naming")
    _opt(3, "[3]", "Fix date format",  "— rename YYYY-MM-DD folders to YYYY")
    _opt(4, "[4]", "Fix artist names", "— fix multi-artist folders with Python list format")
    _opt(5, "[5]", "Library audit",    "— find incomplete or corrupted albums")
    _opt_row("[0]", _dim, "Back", _dim, "")
    print(_bold_cyan("╚" + "═" * W + "╝"))


def _ask_cleanup_mode() -> object:
    print()
    choice = input(f"  {_bold('›')} ").strip()
    if choice == "0":
        return _BACK
    if choice in ("1", "2", "3", "4", "5"):
        n = int(choice)
        _clear()
        _print_cleanup_header(highlight=n)
        if choice == "1": return _CLEANUP_DEDUP
        if choice == "2": return _CLEANUP_BADNAMES
        if choice == "3": return _CLEANUP_DATEFIX
        if choice == "4": return _CLEANUP_ARTIST
        if choice == "5": return _CLEANUP_AUDIT
    print(f"\n  {_bold_red('[!]')}  Invalid option — enter 0–5.")
    return _ask_cleanup_mode()


# ---------------------------------------------------------------------------
# Library Cleanup pipeline — Date duplicates
# ---------------------------------------------------------------------------

def _run_dedup_pipeline(library: str) -> None:
    """
    Flujo completo de limpieza de duplicados por fecha:

    1. Escanea Library buscando pares  YYYY-MM-DD … ↔ YYYY …
    2. Muestra la lista con confirmación individual o global
    3. Borra las carpetas con fecha completa tras confirmar
    """
    logger = logging.getLogger(__name__)

    if not library:
        print(f"\n  {_bold_red('[!]')}  Destination not configured — use Settings.\n")
        input(f"  {_dim('Press Enter to continue…')}")
        return

    # ---- 1. Escanear ---------------------------------------------------
    print(f"\n  {_dim('Scanning for duplicates…')}")
    service = DedupService(library)
    pairs   = service.find_duplicates()

    if not pairs:
        print()
        print(_bold_cyan("╔" + "═" * W + "╗"))
        title = "LIBRARY  CLEANUP"
        pad_l = (W - len(title)) // 2
        pad_r = W - len(title) - pad_l
        print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
        print(_bold_cyan("╠" + "═" * W + "╣"))
        _inner(f"  {_bold_green('[✓]')}  No duplicates found — library is clean.")
        print(_bold_cyan("╚" + "═" * W + "╝"))
        print()
        input(f"  {_dim('Press Enter to return to menu…')}")
        return

    # ---- 2. Mostrar pares detectados -----------------------------------
    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    title = "LIBRARY  CLEANUP"
    pad_l = (W - len(title)) // 2
    pad_r = W - len(title) - pad_l
    print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _inner(_dim(f"  Found {len(pairs)} duplicate pair(s).  Folders to DELETE are marked [✗]."))
    _inner(_dim(f"  Folders to KEEP are marked [✓]."))
    print(_bold_cyan("╠" + "═" * W + "╣"))

    for i, pair in enumerate(pairs, 1):
        idx_str = _dim(f"  {i:>3}.")
        artist  = _white(pair.artist[:28].ljust(28))
        _inner(f"{idx_str}  {artist}")
        fd_name = os.path.basename(pair.full_date_folder)
        yd_name = os.path.basename(pair.year_only_folder)
        _inner(f"       {_bold_red('[✗]')}  {_dim(_short(fd_name, W - 12))}")
        _inner(f"       {_bold_green('[✓]')}  {_dim(_short(yd_name, W - 12))}")
        if i < len(pairs):
            _inner_div()

    print(_bold_cyan("╠" + "═" * W + "╣"))
    _inner(_dim("  This operation cannot be undone."))
    _inner_div()
    _inner(f"  {_white('[Y]')}  {_dim('— Delete ALL full-date folders listed above')}")
    _inner(f"  {_dim('[N / Enter]  — Cancel, nothing will be deleted')}")
    print(_bold_cyan("╚" + "═" * W + "╝"))
    print()

    confirm = input(f"  {_bold('›')} ").strip().lower()
    if confirm != "y":
        print(f"\n  {_dim('[—]')}  Cancelled — no files were deleted.\n")
        input(f"  {_dim('Press Enter to return to menu…')}")
        return

    # ---- 3. Eliminar ---------------------------------------------------
    print(f"\n  {_dim('Deleting…')}")
    result = service.delete_full_date_folders(pairs)

    # ---- 4. Resumen ----------------------------------------------------
    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    title2 = "CLEANUP  COMPLETE"
    pad_l2 = (W - len(title2)) // 2
    pad_r2 = W - len(title2) - pad_l2
    print(_bold_cyan("║") + " " * pad_l2 + _bold_cyan(title2) + " " * pad_r2 + _bold_cyan("║"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _inner(_dim("  Pairs found    :  ") + _bold(str(result.pairs_found)))
    _inner(_dim("  Folders deleted:  ") + _bold_green(str(result.pairs_deleted)))
    if result.errors:
        _inner_div()
        _inner(_bold_red(f"  Errors ({len(result.errors)}):"))
        for err in result.errors[:5]:   # máximo 5 en pantalla
            _inner(f"    {_dim(_short(err, W - 6))}")
        if len(result.errors) > 5:
            _inner(_dim(f"    … and {len(result.errors) - 5} more — see log for details"))
    print(_bold_cyan("╚" + "═" * W + "╝"))
    print()

    logger.info(
        "Dedup complete — %d deleted, %d errors",
        result.pairs_deleted, len(result.errors),
    )
    input(f"  {_dim('Press Enter to return to menu…')}")


# ---------------------------------------------------------------------------
# Library Cleanup pipeline — Malformed names
# ---------------------------------------------------------------------------

def _run_badnames_pipeline(library: str) -> None:
    """
    Escanea todas las carpetas de álbum en Library y reporta las que no siguen
    la nomenclatura 'YYYY - Title [Xbit-Y.YkHz]'.

    Solo reporta — NO borra ni renombra nada (el usuario debe corregir manualmente
    o via sync, ya que el nombre correcto depende de los metadatos del audio).
    """
    logger = logging.getLogger(__name__)

    if not library:
        print(f"\n  {_bold_red('[!]')}  Destination not configured — use Settings.\n")
        input(f"  {_dim('Press Enter to continue…')}")
        return

    print(f"\n  {_dim('Scanning for malformed folder names…')}")
    service            = DedupService(library)
    bad, total_scanned = service.find_bad_names()

    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    title = "MALFORMED  NAMES"
    pad_l = (W - len(title)) // 2
    pad_r = W - len(title) - pad_l
    print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _inner(_dim(f"  Scanned  :  ") + _bold(str(total_scanned)) + _dim("  album folder(s)"))
    _inner(_dim(f"  Problems :  ") + (_bold_yellow(str(len(bad))) if bad else _bold_green("0")))
    print(_bold_cyan("╠" + "═" * W + "╣"))

    if not bad:
        _inner(f"  {_bold_green('[✓]')}  All folder names follow the expected format.")
        print(_bold_cyan("╚" + "═" * W + "╝"))
        print()
        input(f"  {_dim('Press Enter to return to menu…')}")
        return

    # Mostrar lista de problemas (paginada si son muchos)
    PAGE = 20
    for i, entry in enumerate(bad, 1):
        folder_name = os.path.basename(entry.folder)
        artist_str  = _dim(entry.artist[:22].ljust(22))
        _inner(f"  {_dim(f'{i:>3}.')}  {artist_str}  {_bold_yellow('⚠')}")
        _inner(f"        {_dim(_short(folder_name, W - 10))}")
        _inner(f"        {_dim('↳ ')}{_yellow(entry.reason)}")
        if i < len(bad):
            _inner_div()
        if i % PAGE == 0 and i < len(bad):
            print(_bold_cyan("╠" + "═" * W + "╣"))
            _inner(f"  {_dim(f'Showing {i}/{len(bad)} — press Enter for more, [Q] to stop')}")
            print(_bold_cyan("╚" + "═" * W + "╝"))
            print()
            key = input(f"  {_bold('›')} ").strip().lower()
            if key == "q":
                break
            print()
            print(_bold_cyan("╔" + "═" * W + "╗"))
            print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
            print(_bold_cyan("╠" + "═" * W + "╣"))

    print(_bold_cyan("╠" + "═" * W + "╣"))

    fixable_count = sum(1 for e in bad if e.is_fixable)
    _inner(_dim("  This report is read-only — no files were modified."))
    if fixable_count:
        _inner(_dim(f"  {fixable_count} issue(s) with full-date format — use [3] Fix date format to correct."))
    else:
        _inner(_dim("  To fix: rename folders manually or re-sync from Source."))
    print(_bold_cyan("╚" + "═" * W + "╝"))
    print()

    logger.info("Bad names scan: %d/%d malformed (%d fixable)",
                len(bad), total_scanned, fixable_count)
    input(f"  {_dim('Press Enter to return to menu…')}")


# ---------------------------------------------------------------------------
# Library Cleanup pipeline — Fix date format
# ---------------------------------------------------------------------------

def _run_datefix_pipeline(library: str) -> None:
    """
    Flujo de corrección de formato de fecha en nombres de carpeta:

    1. Escanea Library buscando carpetas  YYYY-MM-DD - Title [...]
    2. Muestra la lista de renombramientos propuestos (ANTES → DESPUÉS)
    3. Pide confirmación [Y] antes de tocar nada
    4. Ejecuta los renames y muestra resumen

    Si el destino ya existe la carpeta se omite (no sobreescribe).
    """
    logger = logging.getLogger(__name__)

    if not library:
        print(f"\n  {_bold_red('[!]')}  Destination not configured — use Settings.\n")
        input(f"  {_dim('Press Enter to continue…')}")
        return

    # ---- 1. Escanear ---------------------------------------------------
    print(f"\n  {_dim('Scanning for full-date folder names…')}")
    service = DedupService(library)
    issues  = service.find_date_format_issues()

    # ---- 2. Sin resultados ---------------------------------------------
    if not issues:
        print()
        print(_bold_cyan("╔" + "═" * W + "╗"))
        title = "FIX  DATE  FORMAT"
        pad_l = (W - len(title)) // 2
        pad_r = W - len(title) - pad_l
        print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
        print(_bold_cyan("╠" + "═" * W + "╣"))
        _inner(f"  {_bold_green('[✓]')}  No full-date folders found — nothing to fix.")
        print(_bold_cyan("╚" + "═" * W + "╝"))
        print()
        input(f"  {_dim('Press Enter to return to menu…')}")
        return

    # ---- 3. Mostrar lista de cambios propuestos ------------------------
    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    title = "FIX  DATE  FORMAT"
    pad_l = (W - len(title)) // 2
    pad_r = W - len(title) - pad_l
    print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _inner(_dim(f"  Found {len(issues)} folder(s) with full-date format."))
    _inner(_dim(  "  Proposed renames (original → corrected):"))
    print(_bold_cyan("╠" + "═" * W + "╣"))

    PAGE = 15
    for i, entry in enumerate(issues, 1):
        old_name = os.path.basename(entry.folder_path)
        artist_str = _dim(f"  {i:>3}.  ") + _white(entry.artist[:24].ljust(24))
        _inner(artist_str)
        # Mostrar solo la parte de fecha cambiada en rojo/verde para claridad
        _inner(f"        {_bold_red('✗')}  {_dim(_short(old_name, W - 10))}")
        _inner(f"        {_bold_green('✓')}  {_dim(_short(entry.new_name, W - 10))}")
        if i < len(issues):
            _inner_div()

        # Paginación
        if i % PAGE == 0 and i < len(issues):
            print(_bold_cyan("╠" + "═" * W + "╣"))
            _inner(f"  {_dim(f'Showing {i}/{len(issues)} — press Enter for more, [Q] to stop')}")
            print(_bold_cyan("╚" + "═" * W + "╝"))
            print()
            key = input(f"  {_bold('›')} ").strip().lower()
            if key == "q":
                # Mostrar solo el resumen sin continuar la lista
                issues = issues[:i]  # limitar a lo ya mostrado si el usuario sale
                break
            print()
            print(_bold_cyan("╔" + "═" * W + "╗"))
            print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
            print(_bold_cyan("╠" + "═" * W + "╣"))

    print(_bold_cyan("╠" + "═" * W + "╣"))
    _inner(_dim("  ⚠  Folders will be renamed in place.  This cannot be undone."))
    _inner(_dim("     If a destination name already exists, that folder is skipped."))
    _inner_div()
    _inner(f"  {_white('[Y]')}  {_dim('— Rename ALL folders listed above')}")
    _inner(f"  {_dim('[N / Enter]  — Cancel, nothing will be changed')}")
    print(_bold_cyan("╚" + "═" * W + "╝"))
    print()

    confirm = input(f"  {_bold('›')} ").strip().lower()
    if confirm != "y":
        print(f"\n  {_dim('[—]')}  Cancelled — no folders were renamed.\n")
        input(f"  {_dim('Press Enter to return to menu…')}")
        return

    # ---- 4. Ejecutar renames -------------------------------------------
    print(f"\n  {_dim('Renaming…')}")
    result = service.rename_to_year_only(issues)

    # ---- 5. Resumen ----------------------------------------------------
    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    title2 = "FIX  COMPLETE"
    pad_l2 = (W - len(title2)) // 2
    pad_r2 = W - len(title2) - pad_l2
    print(_bold_cyan("║") + " " * pad_l2 + _bold_cyan(title2) + " " * pad_r2 + _bold_cyan("║"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _inner(_dim("  Candidates found  :  ") + _bold(str(result.total_found)))
    _inner(_dim("  Renamed           :  ") + _bold_green(str(result.renamed)))
    if result.skipped:
        _inner(_dim("  Skipped (conflict):  ") + _bold_yellow(str(result.skipped)))
    if result.errors:
        _inner_div()
        _inner(_bold_red(f"  Errors ({len(result.errors)}):"))
        for err in result.errors[:5]:
            _inner(f"    {_dim(_short(err, W - 6))}")
        if len(result.errors) > 5:
            _inner(_dim(f"    … and {len(result.errors) - 5} more — see log"))
    print(_bold_cyan("╚" + "═" * W + "╝"))
    print()

    logger.info(
        "DateFix complete — %d renamed, %d skipped, %d errors",
        result.renamed, result.skipped, len(result.errors),
    )
    input(f"  {_dim('Press Enter to return to menu…')}")


# ---------------------------------------------------------------------------
# Library Cleanup pipeline — Fix artist names
# ---------------------------------------------------------------------------

def _run_artistfix_pipeline(library: str) -> None:
    """
    Detecta carpetas de artista cuyo nombre es una lista Python serializada
    (ej. "Eurythmics', 'Annie Lennox', 'Dave Stewart") y las renombra al
    formato limpio ("Eurythmics, Annie Lennox, Dave Stewart").

    Flujo:
    1. Escanea el primer nivel de Library
    2. Muestra los cambios propuestos (ANTES → DESPUÉS)
    3. Pide confirmación [Y]
    4. Ejecuta los renames y muestra resumen
    """
    logger = logging.getLogger(__name__)

    if not library:
        print(f"\n  {_bold_red('[!]')}  Destination not configured — use Settings.\n")
        input(f"  {_dim('Press Enter to continue…')}")
        return

    # ---- 1. Escanear ---------------------------------------------------
    print(f"\n  {_dim('Scanning for malformed artist folder names…')}")
    service = ArtistFixService(library)
    issues  = service.find_artist_name_issues()

    title = "FIX  ARTIST  NAMES"
    pad_l = (W - len(title)) // 2
    pad_r = W - len(title) - pad_l

    # ---- 2. Sin resultados ---------------------------------------------
    if not issues:
        print()
        print(_bold_cyan("╔" + "═" * W + "╗"))
        print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
        print(_bold_cyan("╠" + "═" * W + "╣"))
        _inner(f"  {_bold_green('[✓]')}  No malformed artist folder names found.")
        print(_bold_cyan("╚" + "═" * W + "╝"))
        print()
        input(f"  {_dim('Press Enter to return to menu…')}")
        return

    # ---- 3. Mostrar cambios propuestos ---------------------------------
    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _inner(_dim(f"  Found {len(issues)} artist folder(s) with Python list format."))
    _inner(_dim(  "  Proposed renames (original → corrected):"))
    print(_bold_cyan("╠" + "═" * W + "╣"))

    PAGE = 15
    for i, entry in enumerate(issues, 1):
        old_name = os.path.basename(entry.folder_path)
        _inner(f"  {_dim(f'{i:>3}.')}")
        _inner(f"    {_bold_red('✗')}  {_dim(_short(old_name,        W - 8))}")
        _inner(f"    {_bold_green('✓')}  {_white(_short(entry.new_name, W - 8))}")
        if i < len(issues):
            _inner_div()

        if i % PAGE == 0 and i < len(issues):
            print(_bold_cyan("╠" + "═" * W + "╣"))
            _inner(_dim(f"  Showing {i}/{len(issues)} — press Enter for more, [Q] to stop"))
            print(_bold_cyan("╚" + "═" * W + "╝"))
            print()
            key = input(f"  {_bold('›')} ").strip().lower()
            if key == "q":
                issues = issues[:i]
                break
            print()
            print(_bold_cyan("╔" + "═" * W + "╗"))
            print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
            print(_bold_cyan("╠" + "═" * W + "╣"))

    print(_bold_cyan("╠" + "═" * W + "╣"))
    _inner(_dim("  ⚠  Folders will be renamed in place.  This cannot be undone."))
    _inner(_dim("     If a destination name already exists, that folder is skipped."))
    _inner_div()
    _inner(f"  {_white('[Y]')}  {_dim('— Rename ALL folders listed above')}")
    _inner(f"  {_dim('[N / Enter]  — Cancel, nothing will be changed')}")
    print(_bold_cyan("╚" + "═" * W + "╝"))
    print()

    confirm = input(f"  {_bold('›')} ").strip().lower()
    if confirm != "y":
        print(f"\n  {_dim('[—]')}  Cancelled — no folders were renamed.\n")
        input(f"  {_dim('Press Enter to return to menu…')}")
        return

    # ---- 4. Ejecutar renames -------------------------------------------
    print(f"\n  {_dim('Renaming…')}")
    result = service.rename_artist_folders(issues)

    # ---- 5. Resumen ----------------------------------------------------
    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    title2 = "FIX  COMPLETE"
    pad_l2 = (W - len(title2)) // 2
    pad_r2 = W - len(title2) - pad_l2
    print(_bold_cyan("║") + " " * pad_l2 + _bold_cyan(title2) + " " * pad_r2 + _bold_cyan("║"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _inner(_dim("  Candidates found  :  ") + _bold(str(result.total_found)))
    _inner(_dim("  Renamed           :  ") + _bold_green(str(result.renamed)))
    if result.skipped:
        _inner(_dim("  Skipped (conflict):  ") + _bold_yellow(str(result.skipped)))
    if result.errors:
        _inner_div()
        _inner(_bold_red(f"  Errors ({len(result.errors)}):"))
        for err in result.errors[:5]:
            _inner(f"    {_dim(_short(err, W - 6))}")
        if len(result.errors) > 5:
            _inner(_dim(f"    … and {len(result.errors) - 5} more — see log"))
    print(_bold_cyan("╚" + "═" * W + "╝"))
    print()

    logger.info("ArtistFix complete — %d renamed, %d skipped, %d errors",
                result.renamed, result.skipped, len(result.errors))
    input(f"  {_dim('Press Enter to return to menu…')}")


# ---------------------------------------------------------------------------
# Utils — Library Audit pipeline
# ---------------------------------------------------------------------------

def _run_library_audit_pipeline(
    library_repo:      LibraryRepository,
    reporter:          ReportService,
    min_tracks:        int   = 3,
    min_duration_sec:  int   = 60,
    short_track_ratio: float = 0.33,
) -> None:
    """
    Audita la biblioteca principal (Destination) en busca de álbumes
    incompletos (pocos tracks) o corruptos (pistas muy cortas).

    Reutiliza SourceAuditor pasándole LibraryRepository, que implementa
    la misma interfaz list_flac_files(). Solo genera reporte — no modifica nada.
    """
    logger = logging.getLogger(__name__)

    if not library_repo._library:
        print(f"\n  {_bold_red('[!]')}  Destination not configured — use Settings.\n")
        input(f"  {_dim('Press Enter to continue…')}")
        return

    print(f"\n  {_dim('Scanning library…')}")
    entries = library_repo.collect_album_paths()

    if not entries:
        print(f"\n  {_bold_red('[!]')}  No albums found in Destination.\n")
        input(f"  {_dim('Press Enter to continue…')}")
        return

    albums_str = f"{len(entries)} album{'s' if len(entries) != 1 else ''}"
    print(f"  {_dim('Destination —')}  {_bold_cyan(albums_str)} found\n")

    auditor  = SourceAuditor(library_repo, min_tracks, min_duration_sec, short_track_ratio)
    warnings: list = []

    bar_fmt = "  " + _bold_yellow("Auditing...") + "  {bar:20}  {n_fmt:>4}/{total_fmt}  {elapsed}"
    with tqdm(
        total=len(entries), desc="", unit="",
        bar_format=bar_fmt, dynamic_ncols=False,
        ncols=90, mininterval=0.1, leave=True, file=sys.stderr,
    ) as bar:
        warnings = auditor.audit(entries, on_progress=lambda: bar.update(1))

    few_r   = [w for w in warnings if w.warning_type == WarningType.FEW_TRACKS]
    short_r = [w for w in warnings if w.warning_type == WarningType.SHORT_TRACKS]

    # --- Result box ---
    print()
    print(_bold_cyan("╔" + "═" * W + "╗"))
    title = "LIBRARY  AUDIT  COMPLETE"
    pad_l = (W - len(title)) // 2
    pad_r = W - len(title) - pad_l
    print(_bold_cyan("║") + " " * pad_l + _bold_cyan(title) + " " * pad_r + _bold_cyan("║"))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _inner(_dim("  Destination  :  ") + _white(_short(library_repo._library, W - 20)))
    print(_bold_cyan("╠" + "═" * W + "╣"))
    _inner(_dim("  Albums scanned  :  ") + _bold(str(len(entries))))
    _inner_div()

    if not warnings:
        _inner(f"  {_bold_green('[✓]')}  No issues found — library looks clean.")
    else:
        _inner("  " + _bold_yellow("[ WARN ]") + f"  {len(warnings):>3}  " + _dim("issue(s) detected"))
        if few_r:
            _inner("  " + _dim(f"  ↳  {len(few_r):>2}  incomplete album(s)  (few tracks)"))
            for w in few_r:
                _inner(_dim(f"       {_short(w.artist + ' — ' + w.album, W - 10)}  {w.detail}"))
        if short_r:
            _inner("  " + _dim(f"  ↳  {len(short_r):>2}  corrupted album(s)  (short tracks)"))
            for w in short_r:
                _inner(_dim(f"       {_short(w.artist + ' — ' + w.album, W - 10)}  {w.detail}"))
        _inner_div()
        audit_path = reporter.save_audit_csv(warnings)
        logger.info("Library audit: %d warnings → %s", len(warnings), audit_path)
        _inner(_dim("  Audit report ") + _white(os.path.basename(audit_path)) + _dim("  in:"))
        _inner(_dim("  ") + _dim(_short(os.path.dirname(audit_path), W - 4)))

    print(_bold_cyan("╚" + "═" * W + "╝"))
    print()
    input(f"  {_dim('Press Enter to return to menu…')}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def run_menu(source: str, library: str, report_folder: str,
             extension: str, log_file: str,
             source_cache_file: str, library_cache_file: str,
             min_tracks: int = 3,
             min_duration_sec: int = 60,
             short_track_ratio: float = 0.33) -> None:
    setup_logging(log_file)
    logger = logging.getLogger(__name__)

    logger.info("CrateCurator started  |  Source: %s  |  Destination: %s", source, library)

    _clear()
    _print_header(source, library)

    missing = []
    if not os.path.isdir(source):
        missing.append(f"  Source      : {source}")
    if not os.path.isdir(library):
        missing.append(f"  Destination : {library}")
    if missing:
        print()
        for msg in missing:
            print(f"  {_bold_red('[!]')}  Path not found  —  {_dim(msg.strip())}")
            logger.error("Path not found: %s", msg.strip())
        print(f"\n  {_dim('Use [3] Settings to update paths or check your drives.')}")
        source  = source  if os.path.isdir(source)  else ""
        library = library if os.path.isdir(library) else ""

    library_cache = MD5Cache(library_cache_file)
    source_cache  = MD5Cache(source_cache_file)
    reporter      = ReportService(report_folder)

    def _build_repos(src: str, lib: str):
        return (
            SourceRepository(src, extension, source_cache),
            LibraryRepository(lib, extension, library_cache),
        )

    source_repo, library_repo = _build_repos(source, library)

    while True:
        choice = _ask_mode(source, library)

        if choice is None:
            print(f"\n  {_dim('Goodbye.')}\n")
            logger.info("User exited.")
            break

        # ---- [1] Sync Music Library --------------------------------------
        if choice is _SYNC_LIBRARY:
            if not source or not library:
                print(f"\n  {_bold_red('[!]')}  Paths not configured — use [3] Settings.\n")
                _clear()
                _print_header(source, library)
                continue

            while True:
                _print_sync_library_header()
                action = _ask_sync_library_mode()

                if action is _BACK:
                    _clear()
                    _print_header(source, library)
                    break

                elif action is _SYNC_LIBRARY_EXT:
                    _run_external_library_flow(
                        source_repo=source_repo,
                        library_repo=library_repo,
                        source_cache=source_cache,
                        library_cache=library_cache,
                        reporter=reporter,
                        min_tracks=min_tracks,
                        min_duration_sec=min_duration_sec,
                        short_track_ratio=short_track_ratio,
                    )
                    _clear()
                    _print_header(source, library)
                    break

                elif action is _QOBUZ_MENU:
                    if not library:
                        print(f"\n  {_bold_red('[!]')}  Destination not configured.\n")
                        _clear()
                        _print_sync_library_header()
                        continue
                    while True:
                        _print_qobuz_header()
                        qaction = _ask_qobuz_mode()

                        if qaction is _BACK:
                            _clear()
                            _print_sync_library_header()
                            break

                        elif qaction is _QOBUZ_ALL_LIBRARY:
                            _run_qobuz_pipeline(library, report_folder)
                            _clear()
                            _print_sync_library_header()
                            break

                        elif qaction is _QOBUZ_FROM_FILE:
                            print()
                            fpath = input(
                                f"  {_dim('Path to artist list (.txt)  ›')} "
                            ).strip()
                            if not os.path.isfile(fpath):
                                print(f"  {_bold_red('[!]')}  File not found.\n")
                                input(f"  {_dim('Press Enter to continue…')}")
                                _clear()
                                _print_qobuz_header(highlight=2)
                                continue
                            with open(fpath, encoding="utf-8") as f:
                                artists = [l.strip() for l in f if l.strip()]
                            if not artists:
                                print(f"  {_bold_red('[!]')}  File is empty.\n")
                                input(f"  {_dim('Press Enter to continue…')}")
                                _clear()
                                _print_qobuz_header(highlight=2)
                                continue
                            _run_qobuz_pipeline(library, report_folder,
                                                artist_filter=artists)
                            _clear()
                            _print_sync_library_header()
                            break

                        elif qaction is _QOBUZ_FROM_ARTIST:
                            print()
                            artist = input(f"  {_dim('Artist name  ›')} ").strip()
                            if not artist:
                                _clear()
                                _print_qobuz_header(highlight=3)
                                continue
                            _run_qobuz_pipeline(library, report_folder,
                                                artist_filter=[artist])
                            _clear()
                            _print_sync_library_header()
                            break
                    continue   # volver al while de sync_library

            continue  # volver al while principal

        # ---- [2] Utils ---------------------------------------------------
        if choice is _UTILS:
            while True:
                _print_cleanup_header()
                action = _ask_cleanup_mode()

                if action is _BACK:
                    _clear()
                    _print_header(source, library)
                    break

                elif action is _CLEANUP_DEDUP:
                    _run_dedup_pipeline(library)
                elif action is _CLEANUP_BADNAMES:
                    _run_badnames_pipeline(library)
                elif action is _CLEANUP_DATEFIX:
                    _run_datefix_pipeline(library)
                elif action is _CLEANUP_ARTIST:
                    _run_artistfix_pipeline(library)
                elif action is _CLEANUP_AUDIT:
                    _run_library_audit_pipeline(
                        library_repo=library_repo,
                        reporter=reporter,
                        min_tracks=min_tracks,
                        min_duration_sec=min_duration_sec,
                        short_track_ratio=short_track_ratio,
                    )

                _clear()
                _print_cleanup_header()

            continue

        # ---- [3] Settings ------------------------------------------------
        if choice is _SETTINGS:
            while True:
                _print_settings_header()
                action = _ask_settings()

                if action is _BACK:
                    _clear()
                    _print_header(source, library)
                    break

                if action is _CHANGE_PATHS_S:
                    new_source, new_library = _ask_paths(source, library)
                    if new_source != source or new_library != library:
                        source, library = new_source, new_library
                        source_repo, library_repo = _build_repos(source, library)
                        source_repo.reset_seen_files()
                        logger.info("Paths updated — Source: %s | Destination: %s",
                                    source, library)
                    _clear()
                    _print_settings_header()

                elif action is _INVAL_SRC:
                    _invalidate_cache(source_cache_file, "Source", logger)
                    source_cache = MD5Cache(source_cache_file)
                    source_repo  = SourceRepository(source, extension, source_cache)
                    input(f"  {_dim('Press Enter to continue…')}")
                    _clear()
                    _print_settings_header()

                elif action is _INVAL_DST:
                    _invalidate_cache(library_cache_file, "Destination", logger)
                    library_cache = MD5Cache(library_cache_file)
                    library_repo  = LibraryRepository(library, extension, library_cache)
                    input(f"  {_dim('Press Enter to continue…')}")
                    _clear()
                    _print_settings_header()

            continue

