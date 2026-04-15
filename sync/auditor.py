"""
auditor.py — Auditoría de calidad de carpetas de audio antes de sincronizar.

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
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, List, Optional, Protocol, runtime_checkable

import mutagen

from .models import AlbumWarning, AudioMetadata, WarningType
from .repositories import AlbumEntry

logger = logging.getLogger(__name__)

_AUDIT_WORKERS = 8   # hilos para leer duraciones en paralelo


# ---------------------------------------------------------------------------
# Protocol — desacopla el auditor del tipo concreto de repositorio
# ---------------------------------------------------------------------------

@runtime_checkable
class _HasListFlac(Protocol):
    """Cualquier repo que exponga list_flac_files() es compatible con el auditor."""
    def list_flac_files(self, folder: str) -> List[str]: ...


class SourceAuditor:
    """
    Analiza AlbumEntry en busca de señales de descarga defectuosa.
    Acepta SourceRepository o LibraryRepository — cualquiera que implemente
    list_flac_files().

    Optimizaciones de rendimiento
    -----------------------------
    - audit_album() acepta `metadata` opcional: si se pasa, evita releer
      el primer FLAC del álbum (ya leído por SyncService en el mismo loop).
    - _count_short_tracks() lee duraciones en paralelo con ThreadPoolExecutor.
    - Early exit: deja de leer en cuanto supera el short_track_ratio.

    Parámetros
    ----------
    repo             : SourceRepository o LibraryRepository
    min_tracks       : mínimo de pistas para FEW_TRACKS (default 3)
    min_duration_sec : duración mínima de pista en segundos (default 60)
    short_track_ratio: fracción máxima de pistas cortas permitida (default 0.33)
    """

    def __init__(
        self,
        repo:              _HasListFlac,
        min_tracks:        int   = 3,
        min_duration_sec:  int   = 60,
        short_track_ratio: float = 0.33,
    ) -> None:
        self._repo              = repo
        self._min_tracks        = min_tracks
        self._min_duration_sec  = min_duration_sec
        self._short_track_ratio = short_track_ratio

    # ------------------------------------------------------------------
    # API pública
    # ------------------------------------------------------------------

    def audit(
        self,
        entries:     List[AlbumEntry],
        on_progress: Optional[Callable[[], None]] = None,
    ) -> List[AlbumWarning]:
        """
        Recorre todos los AlbumEntry y devuelve una lista de AlbumWarning.
        Un mismo álbum puede generar hasta dos warnings (FEW_TRACKS + SHORT_TRACKS).

        on_progress: callable opcional invocado tras procesar cada álbum.
        """
        warnings: List[AlbumWarning] = []
        for entry in entries:
            warnings.extend(self.audit_album(entry))
            if on_progress:
                on_progress()
        return warnings

    def audit_album(
        self,
        entry:    AlbumEntry,
        metadata: Optional[AudioMetadata] = None,
    ) -> List[AlbumWarning]:
        """
        Audita un único AlbumEntry.

        metadata: si se pasa (p.ej. desde AlbumResult.metadata en el loop
                  fusionado de console.py) se evita releer el primer FLAC
                  del álbum para obtener artist/album.
        """
        return self._audit_album(entry, metadata)

    # ------------------------------------------------------------------
    # Internos
    # ------------------------------------------------------------------

    def _audit_album(
        self,
        entry:    AlbumEntry,
        metadata: Optional[AudioMetadata] = None,
    ) -> List[AlbumWarning]:
        folder = entry.source_folder
        files  = self._repo.list_flac_files(folder)
        if not files:
            return []

        # Usar metadata ya disponible o leer solo si es necesario
        if metadata is not None:
            artist, album = metadata.artist, metadata.album
        else:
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

        # --- SHORT_TRACKS (paralelo + early exit) ---------------------
        short_count = self._count_short_tracks_parallel(files, track_count)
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

    def _count_short_tracks_parallel(self, files: List[str], track_count: int) -> int:
        """
        Cuenta pistas cortas usando ThreadPoolExecutor (I/O bound).
        Early exit: cancela las tareas pendientes en cuanto el número de
        pistas cortas ya encontradas supera el ratio — no hace falta leer
        el álbum completo si ya sabemos el veredicto.
        """
        threshold = int(track_count * self._short_track_ratio) + 1
        short     = 0

        def _read_duration(path: str) -> bool:
            """Devuelve True si la pista es más corta que min_duration_sec."""
            try:
                audio = mutagen.File(path)
                if audio is None:
                    return False
                duration = getattr(audio.info, "length", None)
                return duration is not None and float(duration) < self._min_duration_sec
            except Exception as exc:
                logger.debug("Cannot read duration for %s: %s", path, exc)
                return False

        with ThreadPoolExecutor(max_workers=_AUDIT_WORKERS) as executor:
            futures = {executor.submit(_read_duration, f): f for f in files}
            try:
                for future in as_completed(futures):
                    if future.result():
                        short += 1
                        if short >= threshold:
                            # Ya superamos el ratio — cancelar el resto
                            for pending in futures:
                                pending.cancel()
                            break
            except Exception as exc:
                logger.debug("Parallel duration read error: %s", exc)

        return short

    def _read_names(self, folder: str, files: List[str]) -> tuple[str, str]:
        """
        Fallback: lee artist/album desde metadata del primer FLAC.
        Solo se llama cuando no se recibe metadata del loop fusionado.
        """
        try:
            audio = mutagen.File(sorted(files)[0])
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
