"""
repositories.py — Acceso a disco encapsulado.

Contiene dos repositorios:
  - SourceRepository : lee SOURCE_NEW (metadatos, hashes, listado de álbumes)
  - LibraryRepository: lee/escribe LIBRARY (existencia, hashes, copias)

Regla de oro: ninguna otra capa llama a os, shutil, mutagen ni hashlib
directamente. Todo acceso a archivos pasa por aquí.

Paralelismo
-----------
get_track_hashes() usa ThreadPoolExecutor para calcular MD5 de todas las
pistas de un álbum en paralelo. Con discos de 10-20 pistas el speedup
es notable en la primera ejecución; en las siguientes el caché lo hace
instantáneo.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, NamedTuple, Optional

import mutagen

from .cache import MD5Cache
from .models import AudioMetadata


# ---------------------------------------------------------------------------
# Tipos auxiliares
# ---------------------------------------------------------------------------

class AlbumEntry(NamedTuple):
    """
    Representa una carpeta fuente a procesar.

    source_folder : ruta absoluta con los FLACs
    disk_suffix   : "" para álbumes normales, "Disk 1" / "Disk 2" para multi-CD
                    Se añade al final de la carpeta destino:
                    Pink Floyd/1979 - The Wall [24bit-96.0kHz]/Disk 1
    """
    source_folder: str
    disk_suffix:   str  # "" | "Disk 1" | "Disk 2" | ...

logger = logging.getLogger(__name__)

# Hilos para hashing paralelo: I/O-bound, más hilos = más throughput
_HASH_WORKERS = 8


# ---------------------------------------------------------------------------
# Helpers internos
# ---------------------------------------------------------------------------

def _sanitize(text: str) -> str:
    """Elimina caracteres inválidos en rutas de Windows."""
    for ch in r'<>:"/\|?*':
        text = text.replace(ch, "")
    return text.strip()


def _safe_tag(audio: mutagen.FileType, tag: str) -> str:
    """Extrae un tag de mutagen de forma segura; devuelve '' si no existe."""
    try:
        value = audio[tag]
        # mutagen devuelve listas; tomamos el primer elemento
        return str(value[0]) if value else ""
    except (KeyError, IndexError, TypeError):
        return ""


def _is_audio_file(filename: str, ext: str) -> bool:
    """
    Devuelve True si el archivo tiene la extensión correcta y NO es un
    archivo de metadatos de macOS (._*  — Apple Double format).
    """
    return filename.lower().endswith(ext) and not filename.startswith("._")


# ---------------------------------------------------------------------------
# SourceRepository
# ---------------------------------------------------------------------------

class SourceRepository:
    """
    Lee la biblioteca temporal SOURCE_NEW.

    Responsabilidades
    -----------------
    - Descubrir todos los álbumes (carpetas con .flac) de forma recursiva
    - Extraer AudioMetadata del primer archivo FLAC de un álbum
    - Calcular el mapa de hashes de las pistas fuente (en paralelo)

    Nota: usa su propio MD5Cache (source_cache) que se descarta al terminar
    cada run, ya que SOURCE_NEW siempre trae discos distintos entre ejecuciones.
    """

    def __init__(self, source_path: str, extension: str, cache: MD5Cache) -> None:
        self._source    = source_path
        self._ext       = extension.lower()
        self._cache     = cache
        self._seen_files: set[str] = set()   # acumula todos los FLACs procesados (sin duplicados)

    # ------------------------------------------------------------------

    def collect_album_paths(self) -> List[AlbumEntry]:
        """
        Recorre SOURCE_NEW y devuelve AlbumEntry por cada carpeta con FLACs.

        Detección de multi-disco
        ------------------------
        Si varias subcarpetas comparten el mismo padre Y sus nombres coinciden
        con patrones de disco (CD1, CD2, Disc 1, Disk 2, etc.) se marcan con
        disk_suffix = "Disk 1", "Disk 2"...

        Ejemplo SOURCE:
            Pink Floyd/The Wall/CD1/  →  AlbumEntry(..., disk_suffix="Disk 1")
            Pink Floyd/The Wall/CD2/  →  AlbumEntry(..., disk_suffix="Disk 2")

        Resultado en LIBRARY:
            Pink Floyd/1979 - The Wall [24bit-96.0kHz]/Disk 1/
            Pink Floyd/1979 - The Wall [24bit-96.0kHz]/Disk 2/
        """
        # Recopilar todas las carpetas con FLACs
        flac_folders: List[str] = []
        for root, _dirs, files in os.walk(self._source):
            if any(_is_audio_file(f, self._ext) for f in files):
                flac_folders.append(root)

        logger.info("Found %d album folders in source: %s", len(flac_folders), self._source)

        # Agrupar por carpeta padre para detectar multi-disco
        parent_to_children: dict[str, List[str]] = {}
        for folder in flac_folders:
            parent = os.path.dirname(folder)
            parent_to_children.setdefault(parent, []).append(folder)

        entries: List[AlbumEntry] = []
        _disc_pattern = re.compile(
            r'^(?:cd|disc|disk|disco)\s*(\d+)$', re.IGNORECASE
        )

        for parent, children in parent_to_children.items():
            if len(children) == 1:
                # Álbum normal: una sola carpeta con FLACs
                entries.append(AlbumEntry(source_folder=children[0], disk_suffix=""))
                continue

            # Múltiples subcarpetas: verificar si sus nombres son de disco
            disk_map: dict[str, int] = {}
            for child in children:
                basename = os.path.basename(child)
                m = _disc_pattern.match(basename)
                if m:
                    disk_map[child] = int(m.group(1))

            if len(disk_map) == len(children):
                # Todos los hijos tienen nombre de disco → multi-CD confirmado
                for child in sorted(children, key=lambda c: disk_map.get(c, 0)):
                    disk_num = disk_map[child]
                    entries.append(AlbumEntry(
                        source_folder=child,
                        disk_suffix=f"Disk {disk_num}",
                    ))
                    logger.debug("Multi-disc detected: %s → Disk %d", child, disk_num)
            else:
                # Nombres no coinciden con patrón de disco → tratarlos independientes
                for child in children:
                    entries.append(AlbumEntry(source_folder=child, disk_suffix=""))

        return entries

    def list_flac_files(self, folder: str) -> List[str]:
        """Lista las rutas absolutas de todos los FLAC de una carpeta."""
        try:
            files = [
                os.path.join(folder, f)
                for f in os.listdir(folder)
                if _is_audio_file(f, self._ext)
            ]
            self._seen_files.update(files)   # registrar para save_compact (sin duplicados)
            return files
        except OSError as exc:
            logger.error("Cannot list folder %s: %s", folder, exc)
            return []

    def get_all_seen_files(self) -> list[str]:
        """
        Devuelve todos los archivos FLAC que fueron listados durante este run.
        Se usa para llamar a source_cache.save_compact() al finalizar.
        """
        return list(self._seen_files)

    def reset_seen_files(self) -> None:
        """Limpia el set de archivos vistos. Llamar entre runs consecutivos."""
        self._seen_files = set()

    def read_metadata(self, folder: str) -> Optional[AudioMetadata]:
        """
        Lee AudioMetadata del primer FLAC encontrado en la carpeta.
        Devuelve None si no hay FLACs o si mutagen no puede leerlos.

        Estrategia de fallback para el artista:
          albumartist → artist → "Unknown Artist"
        El year acepta tanto 'date' (ISO 8601) como 'year'.
        """
        files = self.list_flac_files(folder)
        if not files:
            return None

        # Ordenar para reproducibilidad: siempre el mismo archivo de referencia
        files.sort()
        file_path = files[0]

        try:
            audio = mutagen.File(file_path)
            if audio is None:
                raise ValueError("mutagen returned None")
        except Exception as exc:
            logger.error("Cannot read metadata from %s: %s", file_path, exc)
            return None

        artist = (
            _safe_tag(audio, "albumartist")
            or _safe_tag(audio, "artist")
            or "Unknown Artist"
        )
        album  = _safe_tag(audio, "album")  or "Unknown Album"
        year   = _safe_tag(audio, "date")   or _safe_tag(audio, "year") or "0000"

        # Tomar solo el año (los dates ISO son "1979-09-21")
        year = year[:4]

        try:
            bits        = audio.info.bits_per_sample
            sample_rate = round(audio.info.sample_rate / 1000, 1)
        except AttributeError:
            bits        = "?"
            sample_rate = "?"

        return AudioMetadata(
            artist      = _sanitize(artist),
            album       = _sanitize(album),
            year        = year,
            bits        = bits,
            sample_rate = sample_rate,
        )

    def get_track_hashes(self, folder: str) -> dict[str, str]:
        """
        Calcula {nombre_archivo: md5} para todos los FLACs de la carpeta.
        Los hashes se calculan en paralelo usando ThreadPoolExecutor.
        """
        files = self.list_flac_files(folder)
        return _parallel_hash(files, self._cache)

    def all_cached(self, folder: str) -> bool:
        """
        Devuelve True si todos los FLACs de la carpeta ya tienen hash en caché.
        No lee ningún archivo de audio — solo consulta el índice del caché.
        """
        files = [
            os.path.join(folder, f)
            for f in os.listdir(folder)
            if _is_audio_file(f, self._ext)
        ] if os.path.isdir(folder) else []
        return bool(files) and all(self._cache.is_cached(f) for f in files)


# ---------------------------------------------------------------------------
# LibraryRepository
# ---------------------------------------------------------------------------

class LibraryRepository:
    """
    Lee y escribe en LIBRARY.

    Responsabilidades
    -----------------
    - Construir la ruta destino a partir de AudioMetadata
    - Verificar si el álbum ya existe
    - Calcular el mapa de hashes de las pistas existentes (en paralelo + caché)
    - Copiar álbumes nuevos (copytree) y pistas ALT (copy2)
    """

    def __init__(self, library_path: str, extension: str, cache: MD5Cache) -> None:
        self._library = library_path
        self._ext     = extension.lower()
        self._cache   = cache

    # ------------------------------------------------------------------

    def build_dest_path(self, metadata: AudioMetadata, disk_suffix: str = "") -> str:
        """
        Construye la ruta absoluta de destino del álbum en LIBRARY.

        Álbum normal:   LIBRARY/Artist/Year - Album [Xbit-YkHz]
        Multi-disco:    LIBRARY/Artist/Year - Album [Xbit-YkHz]/Disk N
        """
        base = os.path.join(self._library, metadata.artist, metadata.folder_name)
        if disk_suffix:
            return os.path.join(base, disk_suffix)
        return base

    def album_exists(self, dest_path: str) -> bool:
        return os.path.isdir(dest_path)

    def collect_album_paths(self) -> List[AlbumEntry]:
        """
        Recorre LIBRARY/Artist/Album/ y devuelve un AlbumEntry por cada
        carpeta que contenga FLACs. Estructura esperada:
            Library/Artist/Year - Album [Xbit-YkHz]/track.flac
        Las subcarpetas ALT/ y Disk N/ se excluyen del conteo (no son álbumes).
        """
        entries: List[AlbumEntry] = []
        if not os.path.isdir(self._library):
            return entries

        _disk_pattern = re.compile(r'^disk\s*\d+$', re.IGNORECASE)
        _skip = {"alt"}

        for artist in os.scandir(self._library):
            if not artist.is_dir():
                continue
            for album in os.scandir(artist.path):
                if not album.is_dir():
                    continue
                # Carpeta de álbum directa con FLACs
                flacs = [
                    f for f in os.listdir(album.path)
                    if _is_audio_file(f, self._ext)
                ]
                if flacs:
                    entries.append(AlbumEntry(source_folder=album.path, disk_suffix=""))
                    continue
                # Posible multi-disco: buscar subcarpetas Disk N/
                for sub in os.scandir(album.path):
                    if not sub.is_dir():
                        continue
                    name_lower = sub.name.lower()
                    if name_lower in _skip:
                        continue
                    if _disk_pattern.match(sub.name):
                        sub_flacs = [
                            f for f in os.listdir(sub.path)
                            if _is_audio_file(f, self._ext)
                        ]
                        if sub_flacs:
                            entries.append(AlbumEntry(
                                source_folder=sub.path,
                                disk_suffix=sub.name,
                            ))

        return entries

    def list_flac_files(self, folder: str) -> List[str]:
        """Lista FLACs de una carpeta de LIBRARY (excluye subcarpeta ALT/)."""
        try:
            return [
                os.path.join(folder, f)
                for f in os.listdir(folder)
                if _is_audio_file(f, self._ext)
            ]
        except OSError as exc:
            logger.error("Cannot list library folder %s: %s", folder, exc)
            return []

    def get_track_hashes(self, dest_path: str) -> dict[str, str]:
        """
        Calcula {nombre_archivo: md5} para todos los FLACs del álbum en LIBRARY.
        Aprovecha el caché: en runs subsecuentes es casi instantáneo.
        """
        files = self.list_flac_files(dest_path)
        return _parallel_hash(files, self._cache)

    def all_cached(self, dest_path: str) -> bool:
        """
        Devuelve True si todos los FLACs del álbum ya tienen hash en caché.
        No lee ningún archivo de audio — solo consulta el índice del caché.
        """
        files = [
            os.path.join(dest_path, f)
            for f in os.listdir(dest_path)
            if _is_audio_file(f, self._ext)
        ] if os.path.isdir(dest_path) else []
        return bool(files) and all(self._cache.is_cached(f) for f in files)

    def copy_album(self, source_folder: str, dest_path: str) -> None:
        """
        Copia el álbum completo de SOURCE a LIBRARY.
        Usa copytree con dirs_exist_ok=False (destino debe ser nuevo).
        """
        try:
            os.makedirs(os.path.dirname(dest_path), exist_ok=True)
            shutil.copytree(source_folder, dest_path)
            logger.info("Album copied: %s → %s", source_folder, dest_path)
        except Exception as exc:
            logger.error("Failed to copy album %s: %s", source_folder, exc)
            raise

    def copy_to_alt(self, source_files: List[str], dest_path: str) -> None:
        """
        Copia las pistas 'extra o distintas' a la subcarpeta ALT/ del álbum.
        Si ALT/ ya existe y la pista ya está allí, no sobreescribe.
        """
        alt_folder = os.path.join(dest_path, "ALT")
        try:
            os.makedirs(alt_folder, exist_ok=True)
        except OSError as exc:
            logger.error("Cannot create ALT folder %s: %s", alt_folder, exc)
            raise

        for src in source_files:
            name   = os.path.basename(src)
            target = os.path.join(alt_folder, name)
            if os.path.exists(target):
                logger.debug("ALT skip (already exists): %s", name)
                continue
            try:
                shutil.copy2(src, target)
                logger.info("Copied to ALT: %s", name)
            except Exception as exc:
                logger.error("Failed to copy %s to ALT: %s", name, exc)


# ---------------------------------------------------------------------------
# Helper de hashing paralelo (compartido por ambos repos)
# ---------------------------------------------------------------------------

def _parallel_hash(files: List[str], cache: MD5Cache) -> dict[str, str]:
    """
    Calcula {nombre: md5} para una lista de archivos usando un pool de hilos.
    La mayor parte del tiempo se gasta en I/O → ThreadPoolExecutor es ideal.
    En runs subsecuentes el MD5Cache hace que cada llamada sea O(1).
    """
    if not files:
        return {}

    result: dict[str, str] = {}

    with ThreadPoolExecutor(max_workers=_HASH_WORKERS) as executor:
        future_to_file = {
            executor.submit(cache.get_hash, f): f
            for f in files
        }
        for future in as_completed(future_to_file):
            f = future_to_file[future]
            name = os.path.basename(f)
            try:
                result[name] = future.result()
            except Exception as exc:
                logger.error("Hash failed for %s: %s", f, exc)
                result[name] = ""   # hash vacío → siempre se tratará como distinto

    return result

