"""
catalog.py — Escáner de la biblioteca local.
=============================================
Recorre la carpeta Destination y construye un JSON con la estructura:

{
  "Daft Punk": {
    "2001 - Discovery [24bit-96.0kHz]": {
      "year":        "2001",
      "album":       "Discovery",
      "bits":        24,
      "sample_rate": 96.0,
      "quality_tag": "[24bit-96.0kHz]",
      "path":        "F:/Musica/Discografias/Daft Punk/2001 - Discovery [24bit-96.0kHz]"
    }
  }
}

Uso independiente (CLI):
    python -m flac_organizer.APIs.catalog --library "F:/Musica/Discografias"
                                          --output  "library_catalog.json"
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
from typing import Optional

import mutagen

logger = logging.getLogger(__name__)

_QUALITY_RE = re.compile(r"\[(\d+)bit-([\d.]+)kHz]")
_FLAC_EXT   = ".flac"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _read_folder_metadata(folder: str) -> Optional[dict]:
    """
    Lee el primer FLAC real de *folder* con mutagen.
    Ignora archivos ._* (Apple Double / macOS metadata).
    Devuelve None si no hay FLACs o mutagen falla.
    """
    try:
        files = sorted(
            f for f in os.listdir(folder)
            if f.lower().endswith(_FLAC_EXT) and not f.startswith("._")
        )
    except OSError:
        return None

    if not files:
        return None

    path = os.path.join(folder, files[0])
    try:
        audio = mutagen.File(path)
        if audio is None:
            return None
    except Exception as exc:
        logger.warning("Cannot read %s: %s", path, exc)
        return None

    def _tag(key: str) -> str:
        try:
            v = audio[key]
            return str(v[0]) if v else ""
        except (KeyError, IndexError, TypeError):
            return ""

    artist = _tag("albumartist") or _tag("artist") or "Unknown Artist"
    album  = _tag("album")  or "Unknown Album"
    year   = (_tag("date") or _tag("year") or "0000")[:4]

    try:
        bits        = int(audio.info.bits_per_sample)
        sample_rate = round(float(audio.info.sample_rate) / 1000, 1)
    except AttributeError:
        bits        = 0
        sample_rate = 0.0

    return {
        "artist":      artist,
        "album":       album,
        "year":        year,
        "bits":        bits,
        "sample_rate": sample_rate,
        "quality_tag": f"[{bits}bit-{sample_rate}kHz]",
        "path":        folder,
    }


def _folder_name(entry: dict) -> str:
    return f"{entry['year']} - {entry['album']} {entry['quality_tag']}"


# ---------------------------------------------------------------------------
# Función principal de escaneo
# ---------------------------------------------------------------------------

def scan_library(library_path: str) -> dict:
    """
    Recorre *library_path* buscando álbumes FLAC y devuelve el catálogo.

    Estructura esperada:
        library_path/Artist/Year - Album [Xbit-YkHz]/01 - Track.flac

    También soporta multi-disco:
        library_path/Artist/Year - Album [Xbit-YkHz]/Disk 1/01 - Track.flac
    """
    catalog: dict[str, dict] = {}
    total   = 0

    for artist_name in sorted(os.listdir(library_path)):
        artist_path = os.path.join(library_path, artist_name)
        if not os.path.isdir(artist_path):
            continue

        for album_folder in sorted(os.listdir(artist_path)):
            album_path = os.path.join(artist_path, album_folder)
            if not os.path.isdir(album_path):
                continue

            meta = _read_folder_metadata(album_path)

            if meta is None:
                # Puede ser multi-disco: buscar subcarpetas Disk N
                for sub in sorted(os.listdir(album_path)):
                    sub_path = os.path.join(album_path, sub)
                    if os.path.isdir(sub_path):
                        meta = _read_folder_metadata(sub_path)
                        if meta:
                            meta["path"] = album_path
                            break

            if meta is None:
                logger.debug("No FLACs in %s — skipping", album_path)
                continue

            # Preferir bits/sample_rate del nombre de carpeta (más fiable)
            m = _QUALITY_RE.search(album_folder)
            if m:
                meta["bits"]        = int(m.group(1))
                meta["sample_rate"] = float(m.group(2))
                meta["quality_tag"] = f"[{meta['bits']}bit-{meta['sample_rate']}kHz]"

            key = _folder_name(meta)
            catalog.setdefault(artist_name, {})[key] = meta
            total += 1

    logger.info("Library scan complete: %d albums across %d artists",
                total, len(catalog))
    return catalog


def save_catalog(catalog: dict, output_path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(catalog, f, ensure_ascii=False, indent=2)
    logger.info("Catalog saved → %s  (%d artists)", output_path, len(catalog))


def load_catalog(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(message)s")
    p = argparse.ArgumentParser(description="Scan local FLAC library → JSON catalog")
    p.add_argument("--library", required=True, help="Path to Destination folder")
    p.add_argument("--output",  default="library_catalog.json")
    args = p.parse_args()

    cat = scan_library(args.library)
    save_catalog(cat, args.output)
    print(f"Done — {sum(len(v) for v in cat.values())} albums, "
          f"{len(cat)} artists  →  {args.output}")

