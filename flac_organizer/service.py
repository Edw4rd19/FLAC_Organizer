"""
service.py — Lógica de negocio pura.

SyncService orquesta el análisis y la acción sin tocar I/O directamente:
  1. Pide al SourceRepository los metadatos y hashes del álbum fuente
  2. Pide al LibraryRepository si el álbum existe y cuáles son sus hashes
  3. Decide el SyncStatus (NEW / ALT / SKIPPED) comparando los hashes
  4. Si copy_enabled=True, delega la copia al LibraryRepository
  5. Devuelve un AlbumResult — sin efectos secundarios en el reporte

Esta separación permite:
  - Testear la lógica de decisión con repositorios mockeados
  - Cambiar la estrategia de comparación sin tocar I/O ni reportes
"""

from __future__ import annotations

import logging
import os
from typing import List

from .models import AlbumResult, AudioMetadata, SyncStatus
from .repositories import AlbumEntry, LibraryRepository, SourceRepository

logger = logging.getLogger(__name__)


class SyncService:
    """
    Procesa álbumes aplicando la estrategia de sincronización:

      NEW     → El destino no existe → copiar álbum completo
      ALT     → El destino existe, pero hay pistas nuevas o distintas
                (comparación por MD5) → copiar solo esas pistas a ALT/
      SKIPPED → El destino existe y todos los hashes coinciden → no hacer nada
      ERROR   → Falló la lectura de metadata o un acceso a disco
    """

    def __init__(
        self,
        source_repo:  SourceRepository,
        library_repo: LibraryRepository,
    ) -> None:
        self._src = source_repo
        self._lib = library_repo

    # ------------------------------------------------------------------
    # Punto de entrada principal
    # ------------------------------------------------------------------

    def process_album(
        self,
        entry:        AlbumEntry,
        copy_enabled: bool = True,
        copy_alt:     bool = False,
    ) -> AlbumResult:
        """
        Analiza un álbum y, si copy_enabled=True, ejecuta la copia.
        copy_alt=True además copia las pistas distintas a ALT/.
        Siempre devuelve un AlbumResult, incluso en caso de error.
        """
        source_folder = entry.source_folder
        disk_suffix   = entry.disk_suffix

        logger.info("Processing: %s%s", source_folder,
                    f" [{disk_suffix}]" if disk_suffix else "")

        # ---- 1. Leer metadata ------------------------------------------
        metadata = self._src.read_metadata(source_folder)
        if metadata is None:
            return AlbumResult(
                source_path = source_folder,
                dest_path   = "",
                status      = SyncStatus.ERROR,
                error_msg   = "No FLAC files found or metadata unreadable",
            )

        dest_path = self._lib.build_dest_path(metadata, disk_suffix)
        logger.info("Destination: %s", dest_path)

        # ---- 2. ¿El álbum ya existe en Destination? --------------------
        if not self._lib.album_exists(dest_path):
            return self._handle_new(source_folder, dest_path, metadata,
                                    disk_suffix, copy_enabled)

        # ---- 3. El álbum existe → comparar hashes ----------------------
        return self._handle_existing(source_folder, dest_path, metadata,
                                     disk_suffix, copy_enabled, copy_alt)

    # ------------------------------------------------------------------
    # Handlers por caso
    # ------------------------------------------------------------------

    def _handle_new(
        self,
        source_folder: str,
        dest_path:     str,
        metadata:      AudioMetadata,
        disk_suffix:   str,
        copy_enabled:  bool,
    ) -> AlbumResult:
        """Álbum completamente nuevo en LIBRARY."""
        label = f"{metadata.folder_name}" + (f" / {disk_suffix}" if disk_suffix else "")
        logger.info("NEW album detected: %s", label)

        if copy_enabled:
            try:
                self._lib.copy_album(source_folder, dest_path)
            except Exception as exc:
                return AlbumResult(
                    source_path = source_folder,
                    dest_path   = dest_path,
                    status      = SyncStatus.ERROR,
                    metadata    = metadata,
                    disk_suffix = disk_suffix,
                    error_msg   = str(exc),
                )

        return AlbumResult(
            source_path = source_folder,
            dest_path   = dest_path,
            status      = SyncStatus.NEW,
            metadata    = metadata,
            disk_suffix = disk_suffix,
        )

    def _handle_existing(
        self,
        source_folder: str,
        dest_path:     str,
        metadata:      AudioMetadata,
        disk_suffix:   str,
        copy_enabled:  bool,
        copy_alt:      bool = False,
    ) -> AlbumResult:
        """
        El álbum existe. Compara hashes pista a pista.
        Si copy_alt=True copia las pistas distintas a ALT/.
        Los cachés hacen que get_track_hashes sea O(1) si los archivos no cambiaron.
        """
        source_hashes = self._src.get_track_hashes(source_folder)
        lib_hashes    = self._lib.get_track_hashes(dest_path)

        alt_names   = []
        alt_reasons = {}

        lib_hashes_lower = {k.lower(): k for k in lib_hashes.keys()}

        for name, md5 in source_hashes.items():
            if name not in lib_hashes:
                if name.lower() in lib_hashes_lower:
                    reason = f"Diferencia de capitalización ({lib_hashes_lower[name.lower()]})"
                else:
                    reason = "Pista nueva en este álbum"
                alt_names.append(name)
                alt_reasons[name] = reason
            elif lib_hashes[name] != md5:
                try:
                    src_size = os.path.getsize(os.path.join(source_folder, name))
                    lib_size = os.path.getsize(os.path.join(dest_path, name))
                    if src_size != lib_size:
                        reason = f"Diferencia de tamaño (Qobuz: {src_size} bytes vs Lib: {lib_size} bytes)"
                    else:
                        reason = "Diferencia hash (Metadatos/Carátula)"
                except OSError:
                    reason = "Diferencia en hash MD5"
                alt_names.append(name)
                alt_reasons[name] = reason

        if not alt_names:
            logger.info("SKIPPED (identical): %s", dest_path)
            return AlbumResult(
                source_path = source_folder,
                dest_path   = dest_path,
                status      = SyncStatus.SKIPPED,
                metadata    = metadata,
                disk_suffix = disk_suffix,
            )

        logger.info("%d ALT track(s) detected in: %s", len(alt_names), dest_path)

        if copy_enabled and copy_alt:
            src_files = [os.path.join(source_folder, n) for n in alt_names]
            try:
                self._lib.copy_to_alt(src_files, dest_path)
            except Exception as exc:
                return AlbumResult(
                    source_path = source_folder,
                    dest_path   = dest_path,
                    status      = SyncStatus.ERROR,
                    metadata    = metadata,
                    disk_suffix = disk_suffix,
                    error_msg   = f"ALT copy failed: {exc}",
                )

        return AlbumResult(
            source_path = source_folder,
            dest_path   = dest_path,
            status      = SyncStatus.ALT,
            metadata    = metadata,
            disk_suffix = disk_suffix,
            alt_tracks  = alt_names,
            alt_reasons = alt_reasons,
        )

    # ------------------------------------------------------------------
    # Procesamiento en lote
    # ------------------------------------------------------------------

    def process_all(
        self,
        entries:      List[AlbumEntry],
        copy_enabled: bool = True,
    ) -> List[AlbumResult]:
        """
        Procesa todos los álbumes en secuencia y devuelve la lista de
        AlbumResult. El progreso se loguea; la barra de tqdm se maneja
        desde main.py para no mezclar capas.
        """
        results: List[AlbumResult] = []
        for entry in entries:
            result = self.process_album(entry, copy_enabled=copy_enabled)
            results.append(result)
        return results

