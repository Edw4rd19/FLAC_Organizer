"""
cache.py — Caché persistente de hashes MD5.

Problema que resuelve
---------------------
Con 3 000+ discos, recalcular el MD5 de cada archivo en cada ejecución
es costosísimo en I/O. Esta clase guarda los hashes en un archivo JSON
indexados por (ruta_absoluta, tamaño_bytes, fecha_modificación).
Si el archivo no ha cambiado, devuelve el hash almacenado sin leerlo.

Formato del JSON
----------------
{
  "C:\\...\\track.flac|12345678|1711900000.0": "d41d8cd98f00b204e9800998ecf8427e",
  ...
}
La clave combina ruta + tamaño + mtime para invalidar automáticamente
cuando el archivo es reemplazado o modificado.

Estrategia de persistencia por caché
-------------------------------------
  library_cache → save()         : persiste todo; LIBRARY es estable.
  source_cache  → save_compact() : purga entradas cuyos archivos ya no
                                   existen en SOURCE_NEW antes de guardar.
                                   Así si la próxima ejecución trae los
                                   mismos discos el caché sigue siendo útil,
                                   pero los fantasmas de runs anteriores
                                   no se acumulan indefinidamente.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from threading import Lock

logger = logging.getLogger(__name__)


class MD5Cache:
    """
    Caché thread-safe de hashes MD5 con persistencia en JSON.

    Uso típico
    ----------
        cache = MD5Cache("F:/Musica/Reports/md5_cache.json")
        hash_value = cache.get_hash("F:/Musica/.../track.flac")
        cache.save()   # llamar al final del proceso
    """

    CHUNK_SIZE = 65_536  # 64 KB — óptimo para archivos FLAC grandes

    def __init__(self, cache_path: str) -> None:
        self._path  = cache_path
        self._lock  = Lock()
        self._dirty = False                     # True si hay cambios sin guardar
        self._data: dict[str, str] = {}
        self._load()

    # ------------------------------------------------------------------
    # API pública
    # ------------------------------------------------------------------

    def is_cached(self, file_path: str) -> bool:
        """
        Devuelve True si el archivo ya tiene un hash válido en caché
        (misma ruta, tamaño y mtime). No lee el disco ni calcula nada.
        """
        try:
            key = self._make_key(file_path)
        except OSError:
            return False
        with self._lock:
            return key in self._data

    def get_hash(self, file_path: str) -> str:
        """
        Devuelve el MD5 del archivo.
        Usa el valor cacheado si el archivo no cambió; recalcula si cambió.
        """
        key = self._make_key(file_path)
        with self._lock:
            if key in self._data:
                return self._data[key]

        # Fuera del lock para no bloquear otros hilos mientras se lee el disco
        md5 = self._calculate(file_path)

        with self._lock:
            self._data[key] = md5
            self._dirty = True

        return md5

    def save(self) -> None:
        """Persiste el caché en disco sólo si hubo cambios."""
        with self._lock:
            if not self._dirty:
                return
            tmp = self._path + ".tmp"
            try:
                os.makedirs(os.path.dirname(self._path), exist_ok=True)
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self._data, f, separators=(",", ":"))
                os.replace(tmp, self._path)   # atómico en Windows y Linux
                self._dirty = False
                logger.debug("MD5 cache saved: %s (%d entries)", self._path, len(self._data))
            except OSError as exc:
                logger.warning("Could not save MD5 cache: %s", exc)

    def save_compact(self, active_files: list[str]) -> None:
        """
        Igual que save(), pero primero elimina entradas huérfanas.

        Una entrada es huérfana si la ruta que contiene su clave ya no
        aparece en active_files. Esto ocurre cuando SOURCE_NEW cambia
        entre ejecuciones: los archivos viejos desaparecen, pero sus
        hashes siguen en el JSON hasta que este método los limpia.

        Si SOURCE_NEW no cambió (mismo contenido, segunda ejecución para
        activar --copy o revisar el reporte) las entradas se conservan
        y el run siguiente es igual de rápido.

        active_files: lista de rutas absolutas que existen en este run
                      (resultado de SourceRepository.list_flac_files en
                      todas las carpetas procesadas).
        """
        # Construir set de rutas activas para lookup O(1)
        active_paths = {os.path.abspath(f) for f in active_files}

        with self._lock:
            orphans = [
                k for k in self._data
                # La clave tiene formato "ruta|size|mtime"; extraemos la ruta
                if k.split("|")[0] not in active_paths
            ]
            if orphans:
                for k in orphans:
                    del self._data[k]
                self._dirty = True
                logger.debug("Purged %d orphan entries from source cache", len(orphans))

        self.save()

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)

    # ------------------------------------------------------------------
    # Internos
    # ------------------------------------------------------------------

    def _load(self) -> None:
        if not os.path.exists(self._path):
            logger.debug("No existing MD5 cache found at %s", self._path)
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                self._data = json.load(f)
            logger.info("MD5 cache loaded: %d entries from %s", len(self._data), self._path)
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("MD5 cache corrupt or unreadable (%s), starting fresh.", exc)
            self._data = {}

    @staticmethod
    def _make_key(file_path: str) -> str:
        """
        Clave de caché: ruta|tamaño|mtime
        Cualquier cambio en el archivo invalida la entrada automáticamente.
        """
        stat = os.stat(file_path)
        return f"{os.path.abspath(file_path)}|{stat.st_size}|{stat.st_mtime}"

    @classmethod
    def _calculate(cls, file_path: str) -> str:
        """Calcula el MD5 leyendo el archivo en chunks para archivos FLAC grandes."""
        h = hashlib.md5()
        with open(file_path, "rb") as f:
            while chunk := f.read(cls.CHUNK_SIZE):
                h.update(chunk)
        return h.hexdigest()

