"""
config.py — Configuración centralizada del proyecto.

Toda constante configurable vive aquí como dataclass tipada.
Ningún otro módulo define rutas ni extensiones hardcodeadas.

Para cambiar entre entornos (dev/prod) basta con editar este archivo
o, en el futuro, cargarlo desde un .env o argumentos CLI.
"""

from __future__ import annotations

from dataclasses import dataclass
import os


@dataclass(frozen=True)
class Config:
    """
    Configuración inmutable del proceso de sincronización.

    source_new      : Carpeta de origen con discos nuevos (SOURCE_NEW)
    library         : Biblioteca principal (LIBRARY)
    report_folder   : Carpeta de salida para logs y CSV
    extension       : Extensión de audio a procesar (incluye el punto)
    md5_cache_file  : Ruta del JSON de caché de hashes MD5
    log_file        : Ruta del archivo de log
    hash_workers    : Hilos paralelos para cálculo de MD5
    """
    source_new:        str
    library:           str
    report_folder:     str
    extension:         str   = ".flac"
    hash_workers:      int   = 8
    # --- Source auditor ---------------------------------------------------
    min_tracks:        int   = 3     # álbumes con menos pistas generan WARNING FEW_TRACKS
    min_duration_sec:  int   = 60    # pistas más cortas que esto se cuentan como "cortas"
    short_track_ratio: float = 0.33  # si más del 33 % son cortas → WARNING SHORT_TRACKS

    @property
    def md5_cache_file(self) -> str:
        """Caché persistente de hashes de LIBRARY (se conserva entre runs)."""
        return os.path.join(self.report_folder, "md5_cache_library.json")

    @property
    def source_cache_file(self) -> str:
        """Caché temporal de hashes de SOURCE_NEW (se descarta al terminar)."""
        return os.path.join(self.report_folder, "md5_cache_source.json")

    @property
    def log_file(self) -> str:
        return os.path.join(self.report_folder, "music_sync.log")


# ---------------------------------------------------------------------------
# Instancia por defecto — editar aquí para tu entorno
# ---------------------------------------------------------------------------

DEFAULT_CONFIG = Config(
    source_new    = r"D:\Musica\Qobuz",
    library       = r"F:\Musica\Discografias",
    report_folder = r"F:\Musica\Reports",
)

