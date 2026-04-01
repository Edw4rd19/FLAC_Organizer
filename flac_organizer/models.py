"""
models.py — DataClasses que representan las entidades del dominio.

Centralizar los datos en estructuras explícitas elimina el uso de tuplas
anónimas y dicts globales que antes viajaban entre funciones sin contrato
claro.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto
from typing import List, Optional


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class SyncStatus(Enum):
    """Resultado posible del análisis de un álbum."""
    NEW     = auto()   # El álbum no existe en LIBRARY → se copia completo
    ALT     = auto()   # El álbum existe pero tiene pistas distintas → van a ALT/
    SKIPPED = auto()   # El álbum existe y es idéntico → se omite
    ERROR   = auto()   # Falló la lectura de metadata o el acceso a archivos


# ---------------------------------------------------------------------------
# AudioMetadata
# ---------------------------------------------------------------------------

@dataclass
class AudioMetadata:
    """
    Metadatos relevantes extraídos del primer archivo FLAC de un álbum.

    Convenciones de tu biblioteca:
      - artist:       albumartist preferido sobre artist
      - bits:         bits_per_sample  (int) o "?" si no se pudo leer
      - sample_rate:  en kHz con un decimal, e.g. 44.1, 96.0
    """
    artist:      str
    album:       str
    year:        str
    bits:        int | str
    sample_rate: float | str  # kHz, ej. 44.1 o 96.0

    # ------------------------------------------------------------------
    # Propiedades derivadas que antes estaban dispersas en build_destination
    # ------------------------------------------------------------------

    @property
    def quality_tag(self) -> str:
        """Sufijo de calidad: '[24bit-96.0kHz]'"""
        return f"[{self.bits}bit-{self.sample_rate}kHz]"

    @property
    def folder_name(self) -> str:
        """Nombre de carpeta del álbum: '1979 - The Wall [24bit-96.0kHz]'"""
        return f"{self.year} - {self.album} {self.quality_tag}"


# ---------------------------------------------------------------------------
# AlbumResult
# ---------------------------------------------------------------------------

@dataclass
class AlbumResult:
    """
    Resultado inmutable del análisis de un álbum.

    El SyncService produce un AlbumResult por cada álbum procesado.
    El ReportService los consume para generar logs, consola y CSV.
    No hay estado global: cada resultado viaja como objeto propio.
    """
    source_path:  str
    dest_path:    str
    status:       SyncStatus
    metadata:     Optional[AudioMetadata] = None
    disk_suffix:  str                     = ""          # "Disk 1" / "" para normales
    alt_tracks:   List[str]               = field(default_factory=list)
    alt_reasons:  dict[str, str]          = field(default_factory=dict)
    error_msg:    Optional[str]           = None

