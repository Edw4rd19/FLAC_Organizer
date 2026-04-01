"""
qobuz/console.py — Menú interactivo de exploración y descarga Qobuz.

Responsabilidades
-----------------
- Mostrar el menú del checker de Qobuz
- Orquestar las 4 opciones: discografía, comparar, buscar, descargar
- Usar sync.ansi para colores consistentes con el resto de la app

Lo que NO hace
--------------
- Lógica de comparación o descarga  → qobuz/checker.py, qobuz/downloader.py
- Acceso a la API                   → qobuz/api.py
- Leer archivos de la biblioteca    → qobuz/catalog.py
"""
from __future__ import annotations

import logging
import os

from sync.ansi import (
    bold_green, bold_yellow, bold_red, bold_cyan, bold, white, dim,
    clear, vis_len, short, section,
    box_top, box_mid, box_bot, box_div, box_title, box_row, menu_option,
    BOX_W,
)
from .api      import PrivateAPI
from .checker  import find_artist_id, fetch_discography, compare_artist
from .catalog  import scan_library
from .downloader import download_album

logger = logging.getLogger(__name__)

LINE = "─" * BOX_W


# ---------------------------------------------------------------------------
# Menú del checker Qobuz
# ---------------------------------------------------------------------------

def print_menu(library: str, highlight: int = 0) -> None:
    clear()
    print()
    box_top()
    box_title("QOBUZ  ARTIST  CHECKER")
    box_mid()
    box_row(dim("  Library  :  ") + white(short(library, BOX_W - 14)))
    box_mid()
    menu_option("[1]", "Qobuz only",         "— show artist discography from Qobuz",  highlight == 1)
    menu_option("[2]", "Compare with local", "— compare Qobuz vs your library",        highlight == 2)
    menu_option("[3]", "Find artist name",   "— search Qobuz to verify exact name",    highlight == 3)
    menu_option("[4]", "Download album",     "— download album by ID to Source",       highlight == 4)
    menu_option("[0]", "Exit",               "",                                        False)
    box_bot()


def _ask(prompt: str) -> str:
    print()
    return input(f"  {dim(prompt + '  ›')} ").strip()


# ---------------------------------------------------------------------------
# Opción 1 — Solo discografía de Qobuz
# ---------------------------------------------------------------------------

def run_qobuz_only(api: PrivateAPI, artist_name: str, min_tracks: int = 4) -> None:
    print(f"\n  {dim(f'Searching Qobuz for: {artist_name}...')}")
    qobuz_id = find_artist_id(api, artist_name)
    if qobuz_id is None:
        print(f"  {bold_red('[ERR]')}  Artist not found on Qobuz.")
        return

    print(f"  {bold_green('[OK ]')}  id = {white(str(qobuz_id))}")
    print(f"  {dim('Fetching discography (full albums only)...')}")
    albums = fetch_discography(api, qobuz_id, min_tracks=min_tracks)
    if not albums:
        print(f"  {bold_yellow('[!  ]')}  No full albums returned — try lowering min_tracks.")
        return

    section(f"QOBUZ DISCOGRAPHY  —  {artist_name}  ({len(albums)} full albums)")
    for a in sorted(albums, key=lambda x: (not x["hires"], x["year"])):
        hires  = bold_green("✓ Hi-Res") if a["hires"] else dim("· CD    ")
        title  = a["title"][:42].ljust(42)
        tracks = dim(f"{a.get('tracks_count', '?'):>2}trk")
        print(f"  {dim(a['year'])}  {white(title)}  {bold_yellow(a['quality_tag'])}  {hires}  {tracks}")


# ---------------------------------------------------------------------------
# Opción 2 — Comparar con biblioteca local
# ---------------------------------------------------------------------------

def run_compare(api: PrivateAPI, artist_name: str,
                library_path: str, min_tracks: int = 4) -> None:
    print(f"\n  {dim(f'Searching Qobuz for: {artist_name}...')}")
    qobuz_id = find_artist_id(api, artist_name)
    if qobuz_id is None:
        print(f"  {bold_red('[ERR]')}  Artist not found on Qobuz.")
        return
    print(f"  {bold_green('[OK ]')}  id = {white(str(qobuz_id))}")

    print(f"  {dim('Fetching discography (full albums only)...')}")
    qobuz_albums = fetch_discography(api, qobuz_id, min_tracks=min_tracks)
    if not qobuz_albums:
        print(f"  {bold_yellow('[!  ]')}  No full albums returned from Qobuz.")
        return
    print(f"  {bold_green('[OK ]')}  {len(qobuz_albums)} full album(s) on Qobuz")

    print(f"  {dim('Scanning local library...')}")
    if not os.path.isdir(library_path):
        print(f"  {bold_red('[ERR]')}  Library not found: {library_path}")
        return

    catalog = scan_library(library_path)

    local_match = next(
        (n for n in catalog if n.strip().lower() == artist_name.strip().lower()),
        None,
    )

    if local_match is None:
        print(f"  {bold_yellow('[!  ]')}  Artist not in local library: {white(artist_name)}")
        suggestions = [n for n in catalog if artist_name.lower()[:4] in n.lower()]
        if suggestions:
            print(f"  {dim('Similar names found:')}")
            for s in suggestions[:5]:
                print(f"    {dim('·')}  {s}")
        return

    local_albums = catalog[local_match]
    print(f"  {bold_green('[OK ]')}  {len(local_albums)} album(s) in local library")

    result     = compare_artist(local_albums, qobuz_albums, artist_name)
    upgrades   = result["upgrades_available"]
    missing    = result["missing_in_local"]
    up_to_date = result["up_to_date"]

    section(f"UP TO DATE  ({len(up_to_date)})")
    if up_to_date:
        for a in sorted(up_to_date, key=lambda x: x["year"]):
            print(f"  {bold_green('✓')}  {dim(a['year'])}  {white(a['album'][:40].ljust(40))}  "
                  f"{bold_green(a['local_quality'])}")
    else:
        print(f"  {dim('  (none)')}")

    section(f"UPGRADES AVAILABLE  ({len(upgrades)})")
    if upgrades:
        for a in sorted(upgrades, key=lambda x: (not x["hires"], x["year"])):
            print(f"  {bold_yellow('⬆')}  {dim(a['year'])}  {white(a['album'][:40].ljust(40))}")
            print(f"       {dim('local')}  {bold_red(a['local_quality'])}   "
                  f"{dim('qobuz')}  {bold_green(a['qobuz_quality'])}")
    else:
        print(f"  {dim('  (none — already at best quality)')}")

    section(f"NOT IN LOCAL LIBRARY  ({len(missing)})")
    if missing:
        for a in sorted(missing, key=lambda x: (not x["hires"], x["year"])):
            hires = bold_green("Hi-Res") if a["hires"] else dim("CD")
            print(f"  {bold_red('○')}  {dim(a['year'])}  {white(a['album'][:40].ljust(40))}  "
                  f"{bold_yellow(a['qobuz_quality'])}  {hires}")
    else:
        print(f"  {dim('  (none — you have everything!)')}")

    print(f"\n  {bold_cyan(LINE)}")
    print(f"  {white('Summary')}  {bold_cyan(artist_name)}")
    print(f"  {bold_green(f'  ✓  {len(up_to_date):>3}  up-to-date')}")
    if upgrades:
        print(f"  {bold_yellow(f'  ⬆  {len(upgrades):>3}  upgrade(s) available on Qobuz')}")
    if missing:
        print(f"  {bold_red(f'  ○  {len(missing):>3}  album(s) not in local library')}")
    print(f"  {bold_cyan(LINE)}")


# ---------------------------------------------------------------------------
# Opción 3 — Buscar nombre exacto en Qobuz
# ---------------------------------------------------------------------------

def run_search(api: PrivateAPI, query: str) -> None:
    print(f"\n  {dim(f'Searching: {query}...')}")
    try:
        resp  = api.search_artists(query, limit=8)
        items = resp.get("artists", {}).get("items", [])
    except Exception as exc:
        print(f"  {bold_red('[ERR]')}  Search failed: {exc}")
        return

    if not items:
        print(f"  {bold_yellow('[!  ]')}  No results found.")
        return

    section(f"SEARCH RESULTS  ({len(items)} found)")
    for item in items:
        alb_count = item.get("albums_count", "?")
        name      = item.get("name", "")
        aid       = item.get("id", "")
        print(f"  {white(name[:40].ljust(40))}  {dim(f'id={aid}  albums={alb_count}')}")


# ---------------------------------------------------------------------------
# Opción 4 — Descargar álbum por ID
# ---------------------------------------------------------------------------

def run_download(api: PrivateAPI, source_path: str) -> None:
    print(f"\n  {dim('Source (download destination):  ')}{white(source_path)}")

    album_id = _ask("Qobuz album ID")
    if not album_id:
        print(f"  {bold_yellow('[!  ]')}  No album ID entered.")
        return

    print(f"\n  {dim(f'Fetching album info for id={album_id}...')}")
    try:
        meta    = api.get_album(album_id, limit=1)
        title   = meta.get("title", "?")
        artist  = (meta.get("artist") or {}).get("name", "?")
        tracks  = meta.get("tracks_count", "?")
        bits    = meta.get("maximum_bit_depth", "?")
        sr      = meta.get("maximum_sampling_rate", "?")
        hires   = meta.get("hires", False)
        hires_s = bold_green("✓ Hi-Res") if hires else dim("· CD")
        print(f"\n  {white(artist)}  —  {white(title)}")
        print(f"  {dim(f'{tracks} tracks  ·  {bits}bit/{sr}kHz  ·')}{hires_s}")
    except Exception as exc:
        print(f"  {bold_red('[ERR]')}  Could not fetch album: {exc}")
        return

    print()
    confirm = input(
        f"  {dim('Download to Source? [Y / Enter to cancel]  ›')} "
    ).strip().lower()
    if confirm != "y":
        print(f"  {dim('[—]  Cancelled.')}")
        return

    print(f"\n  {bold_green('Downloading...')}\n")
    result = download_album(api, album_id, source_path)

    print(f"\n  {bold_cyan(LINE)}")
    if result["failed"] == 0:
        print(f"  {bold_green('✓')}  {result['downloaded']} tracks downloaded successfully")
    else:
        print(f"  {bold_green('✓')}  {result['downloaded']} downloaded   "
              f"{bold_red('✗')}  {result['failed']} failed")
    print(f"  {dim('Folder →')}  {white(result['folder'])}")
    if result["errors"]:
        print(f"  {bold_red('Errors:')}")
        for e in result["errors"]:
            print(f"    {dim('·')}  {e}")
    print(f"  {bold_cyan(LINE)}")
    print(f"\n  {dim('Run main.py → Sync to Destination to add it to your library.')}")


# ---------------------------------------------------------------------------
# Loop del menú — llamado desde main.py o run_menu()
# ---------------------------------------------------------------------------

def run_menu(library: str, source: str) -> None:
    """
    Inicializa la API y ejecuta el loop interactivo del checker Qobuz.
    Recibe library (Destination) y source (carpeta de descarga).
    """
    import logging
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s  %(message)s")

    print_menu(library)
    print(f"\n  {dim('Initializing Qobuz API...')}", end="", flush=True)
    try:
        api = PrivateAPI()
        print(f"\r  {bold_green('[OK ]')}  Qobuz API ready              ")
    except Exception as exc:
        print(f"\r  {bold_red('[ERR]')}  Cannot initialize API: {exc}")
        print(f"  {dim('Set QOBUZ_PRIVATE_APP_ID and QOBUZ_PRIVATE_APP_SECRET')}")
        return

    while True:
        print_menu(library)
        print()
        choice = input(f"  {white('›')} ").strip()

        if choice == "0":
            print(f"\n  {dim('Goodbye.')}\n")
            break

        if choice not in ("1", "2", "3", "4"):
            print(f"  {bold_red('[!]')}  Invalid option.")
            input(f"  {dim('Press Enter to continue...')}")
            continue

        n = int(choice)
        clear()
        print_menu(library, highlight=n)

        if choice == "3":
            query = _ask("Search query (artist name)")
            if query:
                run_search(api, query)

        elif choice == "4":
            run_download(api, source)

        else:
            artist = _ask("Artist name")
            if not artist:
                continue
            print()
            raw_mt = input(
                f"  {dim('Min tracks to consider a full album  [Enter = 4]  ›')} "
            ).strip()
            min_tracks = int(raw_mt) if raw_mt.isdigit() else 4

            if choice == "1":
                run_qobuz_only(api, artist, min_tracks=min_tracks)
            elif choice == "2":
                run_compare(api, artist, library, min_tracks=min_tracks)

        print()
        input(f"  {dim('Press Enter to return to menu...')}")

