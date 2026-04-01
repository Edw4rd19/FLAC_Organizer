"""
downloader.py — Batch downloader de álbumes desde Qobuz.
=========================================================
Descarga álbumes completos en la máxima calidad disponible y los deposita
en la carpeta SOURCE (source_new) del proyecto, lista para que el
FLAC Organizer los sincronice con la biblioteca principal.

Flujo por álbum:
  1. get_album(album_id)              → metadata del álbum + lista de tracks
  2. get_track_file_url(track_id, 27) → URL firmada (expira en ~5 min)
  3. requests.get(url)                → stream de bytes del FLAC
  4. escribir archivo .flac a disco
  5. mutagen → escribir tags estándar (artist, album, date, tracknumber…)

Uso como módulo:
    from flac_organizer.APIs.downloader import download_album
    download_album(api, album_id="0060254735180", dest="D:/Musica/Qobuz")

Uso como CLI:
    python -m flac_organizer.APIs.downloader --album-id 0060254735180
    python -m flac_organizer.APIs.downloader --queue   qobuz_report.json
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from typing import Callable, Optional

import mutagen.flac

from .api import PrivateAPI

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constantes
# ---------------------------------------------------------------------------

# format_id → máxima calidad disponible (24bit/192kHz)
FORMAT_ID = 27

# Pausa entre pistas para no saturar la API (segundos)
TRACK_DELAY = 0.5

# Reintentos ante errores de red
MAX_RETRIES = 3
RETRY_DELAY = 5


# ---------------------------------------------------------------------------
# Helpers internos
# ---------------------------------------------------------------------------

def _sanitize(text: str) -> str:
    """Elimina caracteres inválidos en rutas de Windows."""
    for ch in r'<>:"/\|?*':
        text = text.replace(ch, "")
    return text.strip()


def _zero_pad(n: int, total: int) -> str:
    """Devuelve n con ceros a la izquierda según el total de pistas."""
    width = len(str(total))
    return str(n).zfill(width)


def _fmt_quality(bits: int, sr: float) -> str:
    return f"[{bits}bit-{sr}kHz]"


def _album_folder_name(meta: dict) -> str:
    """
    Construye el nombre de carpeta siguiendo la convención del proyecto:
        Year - Album [Xbit-Y.0kHz]
    """
    year    = (meta.get("release_date_original") or "0000")[:4]
    title   = _sanitize(meta.get("title") or "Unknown Album")
    bits    = int(meta.get("maximum_bit_depth") or 16)
    sr_hz   = float(meta.get("maximum_sampling_rate") or 44100)
    # Qobuz devuelve sampling_rate en kHz en algunos endpoints y en Hz en otros
    sr_khz  = sr_hz if sr_hz < 1000 else round(sr_hz / 1000, 1)
    quality = _fmt_quality(bits, sr_khz)
    return f"{year} - {title} {quality}"


def _artist_name(meta: dict) -> str:
    """Extrae el nombre del artista principal del objeto álbum."""
    return _sanitize(
        meta.get("artist", {}).get("name")
        or "Unknown Artist"
    )


# ---------------------------------------------------------------------------
# Escritura de tags FLAC con mutagen
# ---------------------------------------------------------------------------

def _write_tags(
    filepath:     str,
    track_meta:   dict,
    album_meta:   dict,
    track_number: int,
    total_tracks: int,
    disc_number:  int  = 1,
    total_discs:  int  = 1,
) -> None:
    """
    Escribe los tags Vorbis Comment estándar en el archivo FLAC.
    No sobreescribe nada que no sea necesario — usa mutagen.flac.FLAC.
    """
    try:
        audio = mutagen.flac.FLAC(filepath)
    except Exception as exc:
        logger.warning("Could not open %s for tagging: %s", filepath, exc)
        return

    year  = (album_meta.get("release_date_original") or "0000")[:4]
    artist_obj   = album_meta.get("artist", {})
    album_artist = artist_obj.get("name") or ""

    # Performer de la pista (puede diferir del album artist en compilaciones)
    track_artist = (
        track_meta.get("performer", {}).get("name")
        or album_artist
    )

    tags = {
        "title":        track_meta.get("title") or "",
        "artist":       track_artist,
        "albumartist":  album_artist,
        "album":        album_meta.get("title") or "",
        "date":         year,
        "tracknumber":  f"{track_number}/{total_tracks}",
        "discnumber":   f"{disc_number}/{total_discs}",
        "genre":        (album_meta.get("genre") or {}).get("name") or "",
        "label":        (album_meta.get("label") or {}).get("name") or "",
        "copyright":    album_meta.get("copyright") or "",
        "comment":      f"Downloaded via Qobuz API — qobuz_id:{track_meta.get('id')}",
    }

    # Composer (opcional, no siempre presente)
    composer = (track_meta.get("composer") or {}).get("name")
    if composer:
        tags["composer"] = composer

    # ISRC
    isrc = track_meta.get("isrc")
    if isrc:
        tags["isrc"] = isrc

    for key, val in tags.items():
        if val:
            audio[key] = str(val)

    try:
        audio.save()
    except Exception as exc:
        logger.warning("Could not save tags for %s: %s", filepath, exc)


# ---------------------------------------------------------------------------
# Descarga de una pista
# ---------------------------------------------------------------------------

def _download_track(
    api:          PrivateAPI,
    track:        dict,
    dest_folder:  str,
    track_number: int,
    total_tracks: int,
    album_meta:   dict,
    disc_number:  int = 1,
    total_discs:  int = 1,
) -> Optional[str]:
    """
    Descarga una pista individual y escribe sus tags.
    Devuelve la ruta del archivo descargado, o None si falló.
    """
    track_id = track["id"]
    title    = _sanitize(track.get("title") or f"Track {track_number}")
    pad      = _zero_pad(track_number, total_tracks)
    filename = f"{pad} - {title}.flac"
    filepath = os.path.join(dest_folder, filename)

    # Si ya existe, saltar
    if os.path.exists(filepath):
        logger.info("Already exists, skipping: %s", filename)
        return filepath

    if not track.get("streamable", True):
        logger.warning("Track not streamable: %s", filename)
        return None

    # Obtener URL firmada (con reintentos)
    url_data = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            url_data = api.get_track_file_url(track_id, format_id=FORMAT_ID)
            break
        except Exception as exc:
            logger.warning("Attempt %d/%d — get_track_file_url failed: %s",
                           attempt, MAX_RETRIES, exc)
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_DELAY)

    if url_data is None:
        logger.error("Could not get URL for track %s", track_id)
        return None

    stream_url = url_data.get("url")
    if not stream_url:
        logger.error("Empty URL for track %s", track_id)
        return None

    # Descargar con reintentos
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = api.session.get(stream_url, stream=True, timeout=60)
            resp.raise_for_status()

            os.makedirs(dest_folder, exist_ok=True)
            with open(filepath, "wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        f.write(chunk)
            break
        except Exception as exc:
            logger.warning("Attempt %d/%d — download failed: %s",
                           attempt, MAX_RETRIES, exc)
            if os.path.exists(filepath):
                os.remove(filepath)   # archivo incompleto
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_DELAY)
            else:
                logger.error("Failed to download: %s", filename)
                return None

    # Escribir tags
    _write_tags(
        filepath     = filepath,
        track_meta   = track,
        album_meta   = album_meta,
        track_number = track_number,
        total_tracks = total_tracks,
        disc_number  = disc_number,
        total_discs  = total_discs,
    )

    logger.info("Downloaded: %s", filename)
    return filepath


# ---------------------------------------------------------------------------
# Descarga de un álbum completo
# ---------------------------------------------------------------------------

def download_album(
    api:          PrivateAPI,
    album_id:     str,
    dest_root:    str,
    format_id:    int = FORMAT_ID,
) -> dict:
    """
    Descarga un álbum completo en la máxima calidad disponible.
    Los archivos se depositan en:
        dest_root / Artist / Year - Album [Xbit-YkHz] /

    Devuelve un dict con el resultado:
        {
          "album_id":    str,
          "title":       str,
          "folder":      str,
          "downloaded":  int,
          "skipped":     int,
          "failed":      int,
          "errors":      list[str],
        }
    """
    result = {
        "album_id":   album_id,
        "title":      "",
        "folder":     "",
        "downloaded": 0,
        "skipped":    0,
        "failed":     0,
        "errors":     [],
    }

    # ---- 1. Metadata del álbum --------------------------------------------
    try:
        album_meta = api.get_album(album_id, limit=500)
    except Exception as exc:
        msg = f"Cannot fetch album {album_id}: {exc}"
        logger.error(msg)
        result["errors"].append(msg)
        return result

    result["title"] = album_meta.get("title", "")
    artist          = _artist_name(album_meta)
    folder_name     = _album_folder_name(album_meta)
    album_folder    = os.path.join(dest_root, artist, folder_name)
    result["folder"] = album_folder

    tracks     = album_meta.get("tracks", {}).get("items", [])
    total      = len(tracks)
    media_count = int(album_meta.get("media_count") or 1)

    logger.info("Downloading album: %s / %s  (%d tracks, %d disc(s))",
                artist, folder_name, total, media_count)

    # ---- 2. Descargar pista a pista ----------------------------------------
    # Agrupar por disco para multi-CD
    discs: dict[int, list[dict]] = {}
    for t in tracks:
        dn = int(t.get("media_number") or 1)
        discs.setdefault(dn, []).append(t)

    for disc_num in sorted(discs.keys()):
        disc_tracks = discs[disc_num]

        # Subcarpeta Disk N solo si hay más de un disco
        if media_count > 1:
            dest_folder = os.path.join(album_folder, "Disk " + str(disc_num))
        else:
            dest_folder = album_folder

        for idx, track in enumerate(disc_tracks, start=1):
            track_num = int(track.get("track_number") or idx)
            path = _download_track(
                api          = api,
                track        = track,
                dest_folder  = dest_folder,
                track_number = track_num,
                total_tracks = len(disc_tracks),
                album_meta   = album_meta,
                disc_number  = disc_num,
                total_discs  = media_count,
            )
            if path is None:
                result["failed"] += 1
                result["errors"].append(
                    f"Failed: {track.get('title', 'Track ' + str(track_num))}"
                )
            else:
                fsize: int = os.path.getsize(path)
                if fsize == 0:
                    result["failed"] += 1
                else:
                    result["downloaded"] += 1

            time.sleep(TRACK_DELAY)

    return result


# ---------------------------------------------------------------------------
# Batch downloader — procesa una lista de qobuz_ids
# ---------------------------------------------------------------------------

def download_batch(
    api:         PrivateAPI,
    album_ids:   list[str],
    dest_root:   str,
    on_progress: Optional[Callable] = None,
) -> list[dict]:
    """
    Descarga una lista de álbumes en secuencia.
    Llama a on_progress(current, total, result) después de cada álbum.
    Devuelve la lista de resultados.
    """
    results = []
    total   = len(album_ids)

    for i, album_id in enumerate(album_ids, start=1):
        logger.info("[%d/%d] Starting album id=%s", i, total, album_id)
        result = download_album(api, album_id, dest_root)
        results.append(result)

        if on_progress:
            on_progress(i, total, result)

    return results


# ---------------------------------------------------------------------------
# Cargar cola desde qobuz_report.json
# ---------------------------------------------------------------------------

def load_queue_from_report(
    report_path: str,
    only_missing:   bool = True,
    only_upgrades:  bool = False,
    only_hires:     bool = False,
) -> list[str]:
    """
    Lee un qobuz_report.json generado por qobuz_checker.py y devuelve
    la lista de qobuz_ids a descargar.

    Parámetros
    ----------
    only_missing  : incluir álbumes no presentes en la biblioteca local
    only_upgrades : incluir álbumes con mejor calidad disponible en Qobuz
    only_hires    : filtrar solo releases Hi-Res (hires=True)
    """
    with open(report_path, encoding="utf-8") as f:
        report = json.load(f)

    ids = []
    for artist_data in report.values():
        if only_missing or (not only_upgrades):
            for item in artist_data.get("missing_in_local", []):
                if only_hires and not item.get("hires"):
                    continue
                qid = item.get("qobuz_id")
                if qid and str(qid) not in ids:
                    ids.append(str(qid))

        if only_upgrades or (not only_missing):
            for item in artist_data.get("upgrades_available", []):
                if only_hires and not item.get("hires"):
                    continue
                qid = item.get("qobuz_id")
                if qid and str(qid) not in ids:
                    ids.append(str(qid))

    return ids


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    logging.basicConfig(
        level  = logging.INFO,
        format = "%(levelname)s  %(message)s",
    )

    p = argparse.ArgumentParser(
        description="Qobuz batch downloader — downloads albums to Source folder"
    )
    p.add_argument("--dest", default=None,
                   help="Destination folder (default: source_new from config.py)")

    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--album-id",
                     help="Single Qobuz album ID to download")
    src.add_argument("--queue",
                     help="Path to qobuz_report.json — downloads missing/upgrade albums")
    src.add_argument("--ids",
                     help="Comma-separated list of Qobuz album IDs")

    p.add_argument("--only-hires",    action="store_true",
                   help="Only download Hi-Res albums from the queue")
    p.add_argument("--only-upgrades", action="store_true",
                   help="Only download upgrade albums from the queue (not missing)")
    p.add_argument("--app-id",     default=None)
    p.add_argument("--app-secret", default=None)
    p.add_argument("--auth-token", default=None)
    p.add_argument("--email",      default=None)
    p.add_argument("--password",   default=None)
    args = p.parse_args()

    # Destino
    if args.dest:
        dest_root = args.dest
    else:
        sys.path.insert(0, os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))))
        from config import DEFAULT_CONFIG
        dest_root = DEFAULT_CONFIG.source_new
    print(f"  Destination: {dest_root}")

    # API
    api_kwargs: dict = {}
    if args.app_id:     api_kwargs["app_id"]     = args.app_id
    if args.app_secret: api_kwargs["app_secret"] = args.app_secret
    if args.auth_token or os.environ.get("QOBUZ_AUTH_TOKEN"):
        api_kwargs["auth_token"] = args.auth_token or os.environ["QOBUZ_AUTH_TOKEN"]
    if args.email and args.password:
        api_kwargs["flow"]     = "password"
        api_kwargs["email"]    = args.email
        api_kwargs["password"] = args.password

    print("  Initializing Qobuz API...")
    try:
        api = PrivateAPI(**api_kwargs)
        print("  API ready\n")
    except Exception as exc:
        print(f"  ERROR: {exc}")
        sys.exit(1)

    # Cola de álbumes
    if args.album_id:
        album_ids = [args.album_id]
    elif args.ids:
        album_ids = [x.strip() for x in args.ids.split(",") if x.strip()]
    else:
        album_ids = load_queue_from_report(
            report_path    = args.queue,
            only_missing   = not args.only_upgrades,
            only_upgrades  = args.only_upgrades,
            only_hires     = args.only_hires,
        )

    if not album_ids:
        print("  No albums to download.")
        sys.exit(0)

    print(f"  Queue: {len(album_ids)} album(s) to download\n")

    # Ejecutar
    def _progress(current: int, total: int, result: dict) -> None:
        ok  = result["downloaded"]
        sk  = result["skipped"]
        err = result["failed"]
        print(f"  [{current}/{total}]  {result['title']}")
        print(f"           ✓ {ok} downloaded   ○ {sk} skipped   ! {err} failed")
        if result["errors"]:
            for e in result["errors"]:
                print(f"           → {e}")
        print()

    results = download_batch(api, album_ids, dest_root, on_progress=_progress)

    total_dl  = sum(r["downloaded"] for r in results)
    total_err = sum(r["failed"]     for r in results)
    print(f"\n  Done — {total_dl} tracks downloaded, {total_err} failed.")
    print(f"  Files saved to: {dest_root}")
    print(f"\n  Run main.py to sync downloaded albums to your library.\n")





