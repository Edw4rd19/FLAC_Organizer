"""
test_qobuz_artist.py
====================
Script de prueba interactivo para validar la integración con la API de Qobuz.
Muestra un menú con 3 modos de operación para consultar la discografía de un artista.
"""

from __future__ import annotations

import logging
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from flac_organizer.APIs.qobuz import PrivateAPI
from flac_organizer.APIs.qobuz_checker import (
    find_artist_id,
    fetch_discography,
    compare_artist,
)
from flac_organizer.APIs.catalog import scan_library
from config import DEFAULT_CONFIG

# ---------------------------------------------------------------------------
# Colores ANSI
# ---------------------------------------------------------------------------
G  = "\033[1;32m"
Y  = "\033[1;33m"
R  = "\033[1;31m"
C  = "\033[1;36m"
W  = "\033[97m"
D  = "\033[2m"
RS = "\033[0m"

def _enable_ansi() -> bool:
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleMode(
                ctypes.windll.kernel32.GetStdHandle(-11), 7
            )
            return True
        except Exception:
            return False
    return True

_ANSI = _enable_ansi()
def c(code: str, t: str) -> str:
    return f"{code}{t}{RS}" if _ANSI else t

# ---------------------------------------------------------------------------
# Helpers de display
# ---------------------------------------------------------------------------
W_BOX = 68
LINE  = "─" * W_BOX

def _clear() -> None:
    os.system("cls" if sys.platform == "win32" else "clear")

def _header(title: str) -> None:
    print(f"\n{c(C, '╔' + '═' * W_BOX + '╗')}")
    pad_l = (W_BOX - len(title)) // 2
    pad_r =  W_BOX - len(title) - pad_l
    print(c(C, "║") + " " * pad_l + c(C, title) + " " * pad_r + c(C, "║"))
    print(f"{c(C, '╠' + '═' * W_BOX + '╣')}")

def _footer() -> None:
    print(f"{c(C, '╚' + '═' * W_BOX + '╝')}")

def _row(key: str, label: str, desc: str, highlight: bool = False) -> None:
    kfn   = _bold_green if highlight else _white
    lfn   = _bold_green if highlight else _white
    k     = kfn(key.ljust(3))
    lbl   = lfn(label.ljust(26))
    dsc   = c(D, desc)
    # pad to fit W_BOX
    inner = f"  {k}   {lbl}  {dsc}"
    vis   = len(inner.replace(G,"").replace(Y,"").replace(R,"")
                     .replace(C,"").replace(W,"").replace(D,"")
                     .replace(RS,"").replace("\033[97m","").replace("\033[1;32m","")
                     .replace("\033[1;36m","").replace("\033[2m",""))
    pad   = max(0, W_BOX - vis)
    print(c(C, "║") + inner + " " * pad + c(C, "║"))

def _bold_green(t: str) -> str: return c(G, t)
def _white(t: str)      -> str: return c(W, t)

def _section(title: str) -> None:
    print(f"\n  {c(C, title)}")
    print(f"  {c(D, LINE)}")

def _vis_len(s: str) -> int:
    import re
    return len(re.sub(r"\033\[[0-9;]*m", "", s))

def _inner(content: str) -> None:
    pad = max(0, W_BOX - _vis_len(content))
    print(c(C, "║") + content + " " * pad + c(C, "║"))

# ---------------------------------------------------------------------------
# Menú principal
# ---------------------------------------------------------------------------

def _print_menu(highlight: int = 0) -> None:
    _clear()
    title = "QOBUZ  ARTIST  CHECKER"
    print(f"\n{c(C, '╔' + '═' * W_BOX + '╗')}")
    pad_l = (W_BOX - len(title)) // 2
    pad_r =  W_BOX - len(title) - pad_l
    print(c(C, "║") + " " * pad_l + c(C, title) + " " * pad_r + c(C, "║"))
    print(f"{c(C, '╠' + '═' * W_BOX + '╣')}")

    src = DEFAULT_CONFIG.library or c(R, "(not set)")
    _inner(c(D, "  Library  :  ") + c(W, src[:W_BOX - 14]))
    print(f"{c(C, '╠' + '═' * W_BOX + '╣')}")

    options = [
        (1, "[1]", "Qobuz only",         "— show artist discography from Qobuz"),
        (2, "[2]", "Compare with local", "— compare Qobuz vs your library"),
        (3, "[3]", "Find artist name",   "— search Qobuz to verify exact name"),
    ]
    for n, key, label, desc in options:
        hi = (n == highlight)
        kc = G if hi else W
        lc = G if hi else W
        k  = c(kc, key.ljust(3))
        lb = c(lc, label.ljust(26))
        ds = c(D, desc)
        inner = f"  {k}   {lb}  {ds}"
        pad   = max(0, W_BOX - _vis_len(inner))
        print(c(C, "║") + inner + " " * pad + c(C, "║"))

    # Exit row
    ex_inner = f"  {c(D, '[0]')}   {c(D, 'Exit'.ljust(26))}"
    pad = max(0, W_BOX - _vis_len(ex_inner))
    print(c(C, "║") + ex_inner + " " * pad + c(C, "║"))
    print(f"{c(C, '╚' + '═' * W_BOX + '╝')}")


def _ask_artist(prompt: str = "  Artist name") -> str:
    print()
    return input(f"  {c(D, prompt + '  ›')} ").strip()


# ---------------------------------------------------------------------------
# Opción 1 — Solo discografía de Qobuz
# ---------------------------------------------------------------------------

def _run_qobuz_only(api: PrivateAPI, artist_name: str) -> None:
    print(f"\n  {c(D, f'Searching Qobuz for: {artist_name}...')}")
    qobuz_id = find_artist_id(api, artist_name)
    if qobuz_id is None:
        print(f"  {c(R, '[ERR]')}  Artist not found on Qobuz.")
        return

    print(f"  {c(G, '[OK ]')}  id = {c(W, str(qobuz_id))}")
    print(f"  {c(D, 'Fetching discography...')}")
    albums = fetch_discography(api, qobuz_id)
    if not albums:
        print(f"  {c(Y, '[!  ]')}  No albums returned.")
        return

    _section(f"QOBUZ DISCOGRAPHY  —  {artist_name}  ({len(albums)} albums)")
    for a in sorted(albums, key=lambda x: x["year"]):
        hires = c(G, "✓ Hi-Res") if a["hires"] else c(D, "· CD    ")
        title = a["title"][:44].ljust(44)
        print(f"  {c(D, a['year'])}  {c(W, title)}  {c(Y, a['quality_tag'])}  {hires}")


# ---------------------------------------------------------------------------
# Opción 2 — Comparar con biblioteca local
# ---------------------------------------------------------------------------

def _run_compare(api: PrivateAPI, artist_name: str) -> None:
    print(f"\n  {c(D, f'Searching Qobuz for: {artist_name}...')}")
    qobuz_id = find_artist_id(api, artist_name)
    if qobuz_id is None:
        print(f"  {c(R, '[ERR]')}  Artist not found on Qobuz.")
        return
    print(f"  {c(G, '[OK ]')}  id = {c(W, str(qobuz_id))}")

    print(f"  {c(D, 'Fetching discography...')}")
    qobuz_albums = fetch_discography(api, qobuz_id)
    if not qobuz_albums:
        print(f"  {c(Y, '[!  ]')}  No albums returned from Qobuz.")
        return
    print(f"  {c(G, '[OK ]')}  {len(qobuz_albums)} albums on Qobuz")

    print(f"  {c(D, f'Scanning local library...')}")
    if not os.path.isdir(DEFAULT_CONFIG.library):
        print(f"  {c(R, '[ERR]')}  Library not found: {DEFAULT_CONFIG.library}")
        return

    catalog = scan_library(DEFAULT_CONFIG.library)

    local_match = None
    for name in catalog:
        if name.strip().lower() == artist_name.strip().lower():
            local_match = name
            break

    if local_match is None:
        print(f"  {c(Y, '[!  ]')}  Artist not in local library: {c(W, artist_name)}")
        suggestions = [n for n in catalog if artist_name.lower()[:4] in n.lower()]
        if suggestions:
            print(f"  {c(D, 'Similar names found:')}")
            for s in suggestions[:5]:
                print(f"    {c(D, '·')}  {s}")
        return

    local_albums = catalog[local_match]
    print(f"  {c(G, '[OK ]')}  {len(local_albums)} album(s) in local library")

    result    = compare_artist(local_albums, qobuz_albums, artist_name)
    upgrades  = result["upgrades_available"]
    missing   = result["missing_in_local"]
    up_to_date = result["up_to_date"]

    _section(f"UP TO DATE  ({len(up_to_date)})")
    if up_to_date:
        for a in sorted(up_to_date, key=lambda x: x["year"]):
            print(f"  {c(G, '✓')}  {c(D, a['year'])}  {c(W, a['album'][:40].ljust(40))}  "
                  f"{c(G, a['local_quality'])}")
    else:
        print(f"  {c(D, '  (none)')}")

    _section(f"UPGRADES AVAILABLE  ({len(upgrades)})")
    if upgrades:
        for a in sorted(upgrades, key=lambda x: x["year"]):
            print(f"  {c(Y, '⬆')}  {c(D, a['year'])}  {c(W, a['album'][:40].ljust(40))}")
            print(f"       {c(D, 'local')}  {c(R, a['local_quality'])}   "
                  f"{c(D, 'qobuz')}  {c(G, a['qobuz_quality'])}")
    else:
        print(f"  {c(D, '  (none — already at best quality)')}")

    _section(f"NOT IN LOCAL LIBRARY  ({len(missing)})")
    if missing:
        for a in sorted(missing, key=lambda x: x["year"]):
            hires = c(G, "Hi-Res") if a["hires"] else c(D, "CD")
            print(f"  {c(R, '○')}  {c(D, a['year'])}  {c(W, a['album'][:40].ljust(40))}  "
                  f"{c(Y, a['qobuz_quality'])}  {hires}")
    else:
        print(f"  {c(D, '  (none — you have everything!)')}")

    # Resumen
    print(f"\n  {c(C, LINE)}")
    print(f"  {c(W, 'Summary')}  {c(C, artist_name)}")
    print(f"  {c(G,  f'  ✓  {len(up_to_date):>3}  up-to-date')}")
    if upgrades:
        print(f"  {c(Y, f'  ⬆  {len(upgrades):>3}  upgrade(s) available on Qobuz')}")
    if missing:
        print(f"  {c(R,  f'  ○  {len(missing):>3}  album(s) not in local library')}")
    print(f"  {c(C, LINE)}")


# ---------------------------------------------------------------------------
# Opción 3 — Buscar nombre exacto en Qobuz
# ---------------------------------------------------------------------------

def _run_search(api: PrivateAPI, query: str) -> None:
    print(f"\n  {c(D, f'Searching: {query}...')}")
    try:
        resp  = api.search_artists(query, limit=8)
        items = resp.get("artists", {}).get("items", [])
    except Exception as exc:
        print(f"  {c(R, '[ERR]')}  Search failed: {exc}")
        return

    if not items:
        print(f"  {c(Y, '[!  ]')}  No results found.")
        return

    _section(f"SEARCH RESULTS  ({len(items)} found)")
    for item in items:
        alb_count = item.get("albums_count", "?")
        name      = item.get("name", "")
        aid       = item.get("id", "")
        print(f"  {c(W, name[:40].ljust(40))}  {c(D, f'id={aid}  albums={alb_count}')}")


# ---------------------------------------------------------------------------
# Entry point — menú interactivo
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s  %(message)s")

    # Inicializar API una sola vez
    _print_menu()
    print(f"\n  {c(D, 'Initializing Qobuz API...')}", end="", flush=True)
    try:
        api = PrivateAPI()
        print(f"\r  {c(G, '[OK ]')}  Qobuz API ready              ")
    except Exception as exc:
        print(f"\r  {c(R, '[ERR]')}  Cannot initialize API: {exc}")
        print(f"  {c(D, 'Set QOBUZ_PRIVATE_APP_ID and QOBUZ_PRIVATE_APP_SECRET')}")
        sys.exit(1)

    while True:
        _print_menu()
        print()
        choice = input(f"  {c(W, '›')} ").strip()

        if choice == "0":
            print(f"\n  {c(D, 'Goodbye.')}\n")
            break

        if choice not in ("1", "2", "3"):
            print(f"  {c(R, '[!]')}  Invalid option.")
            input(f"  {c(D, 'Press Enter to continue...')}")
            continue

        n = int(choice)
        _clear()
        _print_menu(highlight=n)

        if choice == "3":
            query = _ask_artist("Search query (artist name)")
            if not query:
                continue
            _run_search(api, query)
        else:
            artist = _ask_artist("Artist name")
            if not artist:
                continue
            if choice == "1":
                _run_qobuz_only(api, artist)
            elif choice == "2":
                _run_compare(api, artist)

        print()
        input(f"  {c(D, 'Press Enter to return to menu...')}")
