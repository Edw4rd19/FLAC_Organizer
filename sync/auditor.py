"""
auditor.py — Auditoría de calidad de la carpeta Source antes de sincronizar.

Detecta dos tipos de problemas comunes en descargas de música:

  FEW_TRACKS   — Álbum con menos pistas que el umbral configurado.
                 Indica una descarga incompleta (solo se bajaron algunas
                 canciones del disco).

  SHORT_TRACKS — Más del ratio configurado de pistas duran menos de
                 min_duration_sec segundos. Indica que el token de descarga
                 había expirado y las pistas son fragmentos inútiles de
                 menos de un minuto.

Reglas de la arquitectura
-------------------------
- Solo lectura: nunca modifica archivos
- No tiene conocimiento del menú ni de colores ANSI
- Depende de SourceRepository para listar archivos (respeta la capa de I/O)
- Produce List[AlbumWarning] consumido por console.py y reports.py
"""

from __future__ import annotations

import logging
import os
from typing import List

import mutagen

from .models import AlbumWarning, WarningType
from .repositories import AlbumEntry, SourceRepository

logger = logging.getLogger(__name__)


class SourceAuditor:
    """
    Analiza cada AlbumEntry del Source en busca de señales de descarga defectuosa.

    Parámetros
    ----------
    source_repo      : repositorio ya construido (reutiliza su ext y listado)
    min_tracks       : mínimo de pistas para no generar FEW_TRACKS (default 3)
    min_duration_sec : duración mínima de pista en segundos (default 60)
    short_track_ratio: fracción máxima de pistas cortas permitida (default 0.33)
    """

    def __init__(
        self,
        source_repo:       SourceRepository,
        min_tracks:        int   = 3,
        min_duration_sec:  int   = 60,
        short_track_ratio: float = 0.33,
    ) -> None:
        self._repo             = source_repo
        self._min_tracks       = min_tracks
        self._min_duration_sec = min_duration_sec
        self._short_track_ratio = short_track_ratio

    # ------------------------------------------------------------------
    # API pública
    # ------------------------------------------------------------------

    def audit(self, entries: List[AlbumEntry]) -> List[AlbumWarning]:
        """
        Recorre todos los AlbumEntry y devuelve una lista de AlbumWarning.
        Un mismo álbum puede generar hasta dos warnings (FEW_TRACKS + SHORT_TRACKS).
        El orden de salida es: primero FEW_TRACKS, luego SHORT_TRACKS.
        """
        warnings: List[AlbumWarning] = []
        for entry in entries:
            warnings.extend(self._audit_album(entry))
        return warnings

    # ------------------------------------------------------------------
    # Internos
    # ------------------------------------------------------------------

    def _audit_album(self, entry: AlbumEntry) -> List[AlbumWarning]:
        folder = entry.source_folder
        files  = self._repo.list_flac_files(folder)
        if not files:
            return []

        artist, album = self._read_names(folder, files)
        result: List[AlbumWarning] = []

        # --- FEW_TRACKS -----------------------------------------------
        track_count = len(files)
        if track_count < self._min_tracks:
            result.append(AlbumWarning(
                folder       = folder,
                artist       = artist,
                album        = album,
                warning_type = WarningType.FEW_TRACKS,
                detail       = f"{track_count} track{'s' if track_count != 1 else ''} (min: {self._min_tracks})",
                track_count  = track_count,
                short_count  = 0,
            ))

        # --- SHORT_TRACKS ---------------------------------------------
        short_count = self._count_short_tracks(files)
        if track_count > 0:
            ratio = short_count / track_count
            if ratio > self._short_track_ratio:
                pct = int(ratio * 100)
                result.append(AlbumWarning(
                    folder       = folder,
                    artist       = artist,
                    album        = album,
                    warning_type = WarningType.SHORT_TRACKS,
                    detail       = (
                        f"{short_count}/{track_count} tracks "
                        f"< {self._min_duration_sec}s  ({pct}%)"
                    ),
                    track_count  = track_count,
                    short_count  = short_count,
                ))

        return result

    def _count_short_tracks(self, files: List[str]) -> int:
        """Cuenta cuántas pistas duran menos de min_duration_sec segundos."""
        short = 0
        for path in files:
            try:
                audio = mutagen.File(path)
                if audio is None:
                    continue
                duration = getattr(audio.info, "length", None)
                if duration is not None and duration < self._min_duration_sec:
                    short += 1
            except Exception as exc:
                logger.debug("Cannot read duration for %s: %s", path, exc)
        return short

    def _read_names(self, folder: str, files: List[str]) -> tuple[str, str]:
        """
        Intenta leer artist/album de la metadata.
        Fallback: nombre de carpeta para el álbum, carpeta padre para el artista.
        """
        try:
            files_sorted = sorted(files)
            audio = mutagen.File(files_sorted[0])
            if audio is not None:
                def _tag(t: str) -> str:
                    v = audio.get(t)
                    return str(v[0]).strip() if v else ""
                artist = _tag("albumartist") or _tag("artist") or os.path.basename(os.path.dirname(folder))
                album  = _tag("album") or os.path.basename(folder)
                return artist, album
        except Exception:
            pass
        return os.path.basename(os.path.dirname(folder)), os.path.basename(folder)


