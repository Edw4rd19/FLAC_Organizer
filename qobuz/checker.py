"""
qobuz_checker.py — Comparador catálogo local vs. Qobuz.
=========================================================
Flujo:
  1. Carga (o genera) el catálogo JSON de la biblioteca local.
  2. Para cada artista, busca su ID en Qobuz.
  3. Descarga la discografía completa (solo álbumes, sin singles/EPs).
  4. Compara álbum por álbum: ¿existe? ¿hay mejor calidad?
  5. Genera JSON de resultados y resumen en consola.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
from typing import Any, Optional

from .catalog import load_catalog, save_catalog, scan_library
from .api import PrivateAPI

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers de calidad
# ---------------------------------------------------------------------------

def _quality_score(bits: int, sample_rate: float) -> float:
    return bits * sample_rate

def _fmt_quality(bits: int, sample_rate: float) -> str:
    return f"[{bits}bit-{sample_rate}kHz]"

def _parse_qobuz_quality(album: dict) -> tuple[int, float]:
    bits = int(album.get("maximum_bit_depth") or 0)
    sr   = float(album.get("maximum_sampling_rate") or 0)
    return bits, sr


# ---------------------------------------------------------------------------
# Búsqueda de artista
# ---------------------------------------------------------------------------

def find_artist_id(api: PrivateAPI, artist_name: str) -> Optional[int]:
    """
    Busca el artista en Qobuz. Prioriza coincidencia exacta (case-insensitive);
    si no hay, devuelve el primer resultado.
    """
    try:
        resp  = api.search_artists(artist_name, limit=5)
        items = resp.get("artists", {}).get("items", [])
    except Exception as exc:
        logger.error("Qobuz artist search failed for '%s': %s", artist_name, exc)
        return None

    if not items:
        logger.warning("No Qobuz results for artist: %s", artist_name)
        return None

    for item in items:
        if item.get("name", "").strip().lower() == artist_name.strip().lower():
            logger.info("Exact match: %s → id=%s", artist_name, item["id"])
            return item["id"]

    best = items[0]
    logger.info("Fuzzy match: '%s' → '%s' (id=%s)",
                artist_name, best.get("name"), best["id"])
    return best["id"]


# ---------------------------------------------------------------------------
# Filtro de tipo de release
# ---------------------------------------------------------------------------

_SINGLE_TYPES         = {"epsingle", "single", "ep", "ep_single"}
_SINGLE_PRODUCT_TYPES = {"single", "ep"}


def _is_full_album(raw: dict, min_tracks: int = 4) -> bool:
    """
    Devuelve True si el release es un álbum completo.

    Prioridad:
      1. release_type  — "epSingle"/"single"/"ep" → False
                         "album"/"live"/"compilation" → True
      2. product_type  — "single"/"ep" → False
      3. tracks_count  — < min_tracks → False
    """
    release_type = (raw.get("release_type") or "").lower().replace("-", "_")
    product_type = (raw.get("product_type") or "").lower().replace("-", "_")
    tracks_count = int(raw.get("tracks_count") or 0)

    if release_type in _SINGLE_TYPES:
        return False
    if release_type in ("album", "live", "compilation"):
        return True
    if product_type in _SINGLE_PRODUCT_TYPES:
        return False
    if tracks_count > 0 and tracks_count < min_tracks:
        return False
    return True


# ---------------------------------------------------------------------------
# Discografía completa desde Qobuz (paginada, solo álbumes)
# ---------------------------------------------------------------------------

def fetch_discography(
    api:        PrivateAPI,
    artist_id:  int,
    page_size:  int = 100,
    min_tracks: int = 4,
) -> list[dict]:
    """
    Descarga los álbumes completos del artista paginando automáticamente.
    Usa get_artist(extras='albums') — no requiere autenticación.
    Filtra singles y EPs con _is_full_album().
    """
    albums:   list[dict] = []
    filtered: int        = 0
    offset = 0

    while True:
        try:
            resp = api.get_artist(
                artist_id,
                extras="albums",
                limit=page_size,
                offset=offset,
            )
        except Exception as exc:
            logger.error("get_artist failed (id=%s offset=%d): %s",
                         artist_id, offset, exc)
            break

        raw_list = (resp.get("albums") or {}).get("items", [])
        if not raw_list:
            break

        for a in raw_list:
            if not _is_full_album(a, min_tracks=min_tracks):
                filtered += 1
                logger.debug("Filtered '%s' (release_type=%s tracks=%s)",
                             a.get("title"), a.get("release_type"),
                             a.get("tracks_count"))
                continue

            bits, sr = _parse_qobuz_quality(a)
            release  = a.get("release_date_original") or ""
            year     = release[:4] if release else "0000"
            albums.append({
                "id":               a.get("id"),
                "title":            a.get("title", ""),
                "year":             year,
                "bits":             bits,
                "sample_rate":      sr,
                "quality_tag":      _fmt_quality(bits, sr),
                "hires":            bool(a.get("hires")),
                "hires_streamable": bool(a.get("hires_streamable")),
                "release_date":     release,
                "release_type":     a.get("release_type", ""),
                "tracks_count":     int(a.get("tracks_count") or 0),
            })

        total  = (resp.get("albums") or {}).get("total", 0)
        offset += len(raw_list)
        if offset >= total:
            break

    logger.info(
        "Fetched %d full albums for artist id=%s  (%d singles/EPs filtered)",
        len(albums), artist_id, filtered,
    )
    return albums


# ---------------------------------------------------------------------------
# Comparación álbum a álbum
# ---------------------------------------------------------------------------

_CLEAN_RE = re.compile(r"\s*\[.*?]|\s*\(.*?\)")

def _normalize(title: str) -> str:
    return _CLEAN_RE.sub("", title).strip().lower()


def compare_artist(
    local_albums: dict,
    qobuz_albums: list[dict],
    artist_name:  str,
) -> dict:
    """
    Compara álbumes locales contra la discografía de Qobuz.
    Devuelve: upgrades_available, missing_in_local, up_to_date.
    """
    upgrades:   list[dict] = []
    missing:    list[dict] = []
    up_to_date: list[dict] = []

    local_index: dict[str, Any] = {}
    for _key, entry in local_albums.items():
        norm  = _normalize(entry["album"])
        score = _quality_score(int(entry["bits"]), float(entry["sample_rate"]))
        if norm not in local_index or score > _quality_score(
            int(local_index[norm]["bits"]), float(local_index[norm]["sample_rate"])
        ):
            local_index[norm] = entry

    for qa in qobuz_albums:
        norm        = _normalize(qa["title"])
        local: Any  = local_index.get(norm)

        if local is None:
            missing.append({
                "album":            qa["title"],
                "year":             qa["year"],
                "qobuz_quality":    qa["quality_tag"],
                "qobuz_id":         qa["id"],
                "hires":            qa["hires"],
                "hires_streamable": qa["hires_streamable"],
            })
        else:
            local_bits: int   = int(local["bits"])
            local_sr:   float = float(local["sample_rate"])
            local_score = _quality_score(local_bits, local_sr)
            qobuz_score = _quality_score(qa["bits"], qa["sample_rate"])
            if qobuz_score > local_score:
                upgrades.append({
                    "album":            qa["title"],
                    "year":             qa["year"],
                    "local_quality":    _fmt_quality(local_bits, local_sr),
                    "local_path":       local["path"],
                    "qobuz_quality":    qa["quality_tag"],
                    "qobuz_id":         qa["id"],
                    "hires":            qa["hires"],
                    "hires_streamable": qa["hires_streamable"],
                })
            else:
                up_to_date.append({
                    "album":         qa["title"],
                    "year":          qa["year"],
                    "local_quality": _fmt_quality(local_bits, local_sr),
                    "local_path":    local["path"],
                })

    return {
        "artist":             artist_name,
        "upgrades_available": upgrades,
        "missing_in_local":   missing,
        "up_to_date":         up_to_date,
    }


# ---------------------------------------------------------------------------
# Punto de entrada principal
# ---------------------------------------------------------------------------

def run_check(
    library_path:  str,
    catalog_path:  str,
    output_path:   str,
    artist_filter: Optional[str] = None,
    min_tracks:    int           = 4,
    app_id:        Optional[str] = None,
    app_secret:    Optional[str] = None,
    auth_token:    Optional[str] = None,
) -> dict:
    if os.path.exists(catalog_path):
        catalog = load_catalog(catalog_path)
    else:
        catalog = scan_library(library_path)
        save_catalog(catalog, catalog_path)

    api_kwargs: dict = {}
    if app_id:     api_kwargs["app_id"]     = app_id
    if app_secret: api_kwargs["app_secret"] = app_secret
    if auth_token: api_kwargs["auth_token"] = auth_token
    api = PrivateAPI(**api_kwargs)

    artists = (
        {artist_filter: catalog[artist_filter]}
        if artist_filter and artist_filter in catalog
        else catalog
    )

    report: dict[str, dict] = {}

    for artist_name, local_albums in artists.items():
        print(f"\n  Checking: {artist_name}  ({len(local_albums)} local albums)")
        qobuz_id = find_artist_id(api, artist_name)
        if qobuz_id is None:
            report[artist_name] = {
                "artist": artist_name, "error": "Not found on Qobuz",
                "upgrades_available": [], "missing_in_local": [], "up_to_date": [],
            }
            continue

        qobuz_albums = fetch_discography(api, qobuz_id, min_tracks=min_tracks)
        result       = compare_artist(local_albums, qobuz_albums, artist_name)
        report[artist_name] = result

        u  = len(result["upgrades_available"])
        m  = len(result["missing_in_local"])
        ok = len(result["up_to_date"])
        print(f"    ↳  {ok} up-to-date  |  {u} upgrade(s)  |  {m} missing")

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\n  Report saved → {output_path}")
    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(message)s")
    p = argparse.ArgumentParser()
    p.add_argument("--library",    required=True)
    p.add_argument("--catalog",    default="library_catalog.json")
    p.add_argument("--output",     default="qobuz_report.json")
    p.add_argument("--artist",     default=None)
    p.add_argument("--min-tracks", type=int, default=4)
    p.add_argument("--app-id",     default=None)
    p.add_argument("--app-secret", default=None)
    p.add_argument("--auth-token", default=None)
    args = p.parse_args()

    run_check(
        library_path  = args.library,
        catalog_path  = args.catalog,
        output_path   = args.output,
        artist_filter = args.artist,
        min_tracks    = args.min_tracks,
        app_id        = args.app_id,
        app_secret    = args.app_secret,
        auth_token    = args.auth_token or os.environ.get("QOBUZ_AUTH_TOKEN"),
    )

