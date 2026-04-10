"""
dedup.py — Detección y eliminación de carpetas de álbumes duplicadas en Library.

Problema 1 — Duplicados por formato de fecha
---------------------------------------------
Cuando un script previo organiza la biblioteca puede generar dos variantes del
mismo álbum con distintos formatos de fecha pero IDÉNTICA calidad:

  2005-09-06 - A Bigger Bang [24bit-44.1kHz]   ← fecha completa  (a eliminar)
  2005       - A Bigger Bang [24bit-44.1kHz]   ← solo año        (a conservar)

Para ser considerado duplicado, el par debe coincidir en:
  1. Año (YYYY)
  2. Título normalizado (minúsculas, sin quality tag)
  3. Quality tag exacto ([24bit-44.1kHz])   ← sin esto NO es duplicado

Ejemplo de NO duplicado (distinta calidad):
  2022-08-26 - Will Of The People [16bit-44.1kHz]
  2022       - Will Of The People [24bit-96.0kHz]   ← slug distinto → se ignora

Problema 2 — Nombres malformados
----------------------------------
Carpetas que no siguen exactamente la nomenclatura esperada:
  {YYYY} - {Title} [{bits}bit-{sample_rate}kHz]

Ejemplos de malformados:
  2005 - A Bigger Bang [24bit-44.1kHz] (copia)   ← sufijo inesperado
  2005 - A Bigger Bang [24bit-44.1kHz]_backup     ← caracteres tras el tag
  2005 - A Bigger Bang                            ← sin quality tag
  A Bigger Bang [24bit-44.1kHz]                   ← sin fecha

Problema 3 — Fecha completa corregible (rename)
-------------------------------------------------
Carpetas con fecha completa YYYY-MM-DD (o YYYY-MM) sin par year-only en la
biblioteca. El año y el título se conocen, por lo que el nombre correcto se
puede calcular automáticamente y la carpeta se puede renombrar en su lugar:

  2013-10-21 - PRISM (Deluxe) [16bit-44.1kHz]
      → 2013 - PRISM (Deluxe) [16bit-44.1kHz]

`find_date_format_issues()` devuelve estos casos.
`rename_to_year_only()` ejecuta el rename tras confirmación del usuario.
Si ya existe una carpeta con el nombre destino se omite (sin sobreescribir).

Problema 4 — Nombres de carpeta de artista malformados (lista Python serializada)
----------------------------------------------------------------------------------
Un script deprecado guardaba múltiples artistas como representación de lista Python
en lugar de una cadena separada por comas:

  "Eurythmics', 'Annie Lennox', 'Dave Stewart"   ← malformado (legacy)
      → "Eurythmics, Annie Lennox, Dave Stewart"  ← correcto

El patrón se detecta buscando `', '` dentro del nombre de la carpeta de artista
(primer nivel de la biblioteca, no de álbum).

`ArtistFixService.find_artist_name_issues()` detecta estos casos.
`ArtistFixService.rename_artist_folders()` ejecuta el rename tras confirmación.
Si el destino ya existe se omite (sin sobreescribir).

Reglas de oro (arquitectura)
-----------------------------
- DedupService / ArtistFixService no hacen I/O de archivos de audio → solo os.listdir / os.rename
- No importan nada de repositories.py ni service.py
- console.py es el único punto de entrada para llamar a estos servicios
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from dataclasses import dataclass, field
from typing import List

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Regex
# ---------------------------------------------------------------------------

# Fecha completa:  YYYY-MM-DD  o  YYYY-MM
_FULL_DATE_RE  = re.compile(r"^(\d{4})-\d{2}(?:-\d{2})?\s*-\s*(.+)$")
# Solo año:        YYYY
_YEAR_ONLY_RE  = re.compile(r"^(\d{4})\s*-\s*(.+)$")
# Quality tag:    [24bit-96.0kHz]  o  [16bit-44.1kHz]
_QUALITY_RE    = re.compile(r"\s*\[\d+bit-[\d.]+kHz]\s*$")

# Nombre de álbum VÁLIDO completo: "YYYY - Title [Xbit-Y.YkHz]"
# El título puede contener cualquier carácter excepto los prohibidos en Windows.
# La línea debe terminar EXACTAMENTE tras el quality tag — sin nada más.
_VALID_NAME_RE = re.compile(
    r"^\d{4}\s+-\s+.+\s+\[\d+bit-[\d.]+kHz\]$"
)


# ---------------------------------------------------------------------------
# Modelos
# ---------------------------------------------------------------------------

@dataclass
class DuplicatePair:
    """
    Par de carpetas detectadas como el mismo álbum con distintos formatos de fecha.

    full_date_folder : carpeta con fecha completa  → se propone eliminar
    year_only_folder : carpeta con solo año        → se propone conservar
    artist           : nombre del artista (nombre de la carpeta padre)
    album_title      : título del álbum (sin fecha ni quality tag)
    """
    artist:           str
    album_title:      str
    full_date_folder: str   # ruta absoluta
    year_only_folder: str   # ruta absoluta


@dataclass
class DedupResult:
    """Resumen del proceso de limpieza."""
    pairs_found:   int            = 0
    pairs_deleted: int            = 0
    errors:        List[str]      = field(default_factory=list)


@dataclass
class BadNameEntry:
    """
    Carpeta de álbum cuyo nombre no sigue la nomenclatura esperada.

    folder      : ruta absoluta de la carpeta problemática
    artist      : nombre del artista (carpeta padre)
    reason      : descripción del problema detectado
    is_fixable  : True si el nombre tiene fecha completa y puede renombrarse
                  automáticamente a formato solo-año
    """
    folder:     str
    artist:     str
    reason:     str
    is_fixable: bool = False


@dataclass
class BadNameResult:
    """Resumen del escaneo de nombres malformados."""
    total_scanned: int            = 0
    bad_found:     int            = 0
    errors:        List[str]      = field(default_factory=list)


@dataclass
class DateFixEntry:
    """
    Carpeta de álbum con fecha completa (YYYY-MM-DD o YYYY-MM) que puede
    renombrarse automáticamente a formato solo-año.

    folder_path  : ruta absoluta actual  (contiene fecha completa)
    new_name     : nombre de carpeta propuesto  (solo año)
    artist       : nombre del artista (carpeta padre)
    """
    folder_path: str   # ruta absoluta actual
    new_name:    str   # solo el nombre de carpeta destino, sin ruta
    artist:      str


@dataclass
class DateFixResult:
    """Resumen de la operación de corrección de fechas."""
    total_found:  int       = 0
    renamed:      int       = 0
    skipped:      int       = 0   # destino ya existía
    errors:       List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _extract_quality(folder_name: str) -> str:
    """
    Extrae el quality tag normalizado del nombre de carpeta.
    Devuelve la cadena en minúsculas, ej. '[24bit-96.0khz]'.
    Devuelve '' si no hay quality tag.
    """
    m = _QUALITY_RE.search(folder_name)
    return m.group(0).strip().lower() if m else ""


def _album_slug(folder_name: str) -> "tuple[str, str, str] | None":
    """
    Extrae (year, normalized_title, quality) del nombre de una carpeta de álbum.

    El quality tag se incluye en el slug para que versiones de distinta calidad
    NO se consideren duplicados:

      '2005-09-06 - A Bigger Bang [24bit-44.1kHz]'  → ('2005', 'a bigger bang', '[24bit-44.1khz]')
      '2005       - A Bigger Bang [24bit-44.1kHz]'  → ('2005', 'a bigger bang', '[24bit-44.1khz]')
      '2005       - A Bigger Bang [16bit-44.1kHz]'  → ('2005', 'a bigger bang', '[16bit-44.1khz]')
                                                       ↑ slug distinto → NO es duplicado

    Devuelve None si el nombre no sigue ningún patrón conocido.
    """
    quality = _extract_quality(folder_name)

    # Quitar quality tag para parsear la fecha limpiamente
    name = _QUALITY_RE.sub("", folder_name).strip()

    m = _FULL_DATE_RE.match(name) or _YEAR_ONLY_RE.match(name)
    if not m:
        return None

    year  = m.group(1)
    title = m.group(2).strip().lower()
    return year, title, quality


def _is_full_date(folder_name: str) -> bool:
    """True si el nombre comienza con YYYY-MM-DD o YYYY-MM."""
    name = _QUALITY_RE.sub("", folder_name).strip()
    return bool(_FULL_DATE_RE.match(name))


def _build_year_only_name(folder_name: str) -> "str | None":
    """
    A partir de un nombre con fecha completa devuelve el equivalente solo-año.

    '2013-10-21 - PRISM (Deluxe) [16bit-44.1kHz]'
        → '2013 - PRISM (Deluxe) [16bit-44.1kHz]'

    Devuelve None si el nombre no tiene fecha completa (no hay nada que corregir).
    """
    # Preservar el quality tag tal cual (incluye espacios originales y capitalización)
    quality_m = _QUALITY_RE.search(folder_name)
    quality   = quality_m.group(0).strip() if quality_m else ""

    name_no_q = _QUALITY_RE.sub("", folder_name).strip()
    m = _FULL_DATE_RE.match(name_no_q)
    if not m:
        return None   # ya es solo-año o no reconocido

    year  = m.group(1)          # "2013"
    title = m.group(2).strip()  # "PRISM (Deluxe)"  — se conserva capitalización original

    if quality:
        return f"{year} - {title} {quality}"
    return f"{year} - {title}"


# ---------------------------------------------------------------------------
# DedupService
# ---------------------------------------------------------------------------

class DedupService:
    """
    Servicio de detección y eliminación de álbumes duplicados en Library.

    Uso típico
    ----------
    service = DedupService(library_path)
    pairs   = service.find_duplicates()      # detectar sin tocar nada
    result  = service.delete_full_date_folders(pairs)   # borrar tras confirmar
    """

    def __init__(self, library_path: str) -> None:
        self._library = library_path

    # ------------------------------------------------------------------
    # Detección
    # ------------------------------------------------------------------

    def find_duplicates(self) -> List[DuplicatePair]:
        """
        Escanea Library buscando pares de carpetas que representen el mismo álbum
        en distintos formatos de fecha.

        Estrategia
        ----------
        Por cada artista (carpeta de primer nivel):
          1. Listar todas las subcarpetas de álbum.
          2. Para cada una calcular su slug (year, normalized_title).
          3. Agrupar por slug.
          4. En grupos de ≥2 buscar exactamente una carpeta "full-date" y una "year-only".
             Si las hay, registrar como DuplicatePair.

        Nota: si hubiera más de dos variantes (ej. YYYY-MM-DD, YYYY-MM, YYYY)
        solo se empareja la full-date con la year-only más antigua.
        """
        if not os.path.isdir(self._library):
            logger.error("Library path not found: %s", self._library)
            return []

        pairs: List[DuplicatePair] = []

        try:
            artist_dirs = [
                d for d in os.listdir(self._library)
                if os.path.isdir(os.path.join(self._library, d))
            ]
        except OSError as exc:
            logger.error("Cannot list library: %s", exc)
            return []

        for artist in sorted(artist_dirs):
            artist_path = os.path.join(self._library, artist)
            try:
                album_dirs = [
                    d for d in os.listdir(artist_path)
                    if os.path.isdir(os.path.join(artist_path, d))
                ]
            except OSError as exc:
                logger.warning("Cannot list artist folder %s: %s", artist_path, exc)
                continue

            # Agrupar por slug
            slug_map: dict[tuple, list[str]] = {}
            for album_dir in album_dirs:
                slug = _album_slug(album_dir)
                if slug is None:
                    continue
                slug_map.setdefault(slug, []).append(album_dir)

            # Buscar grupos con duplicados
            for (year, title, quality), candidates in slug_map.items():
                if len(candidates) < 2:
                    continue

                full_date_dirs = [d for d in candidates if _is_full_date(d)]
                year_only_dirs = [d for d in candidates if not _is_full_date(d)]

                if not full_date_dirs or not year_only_dirs:
                    continue   # no es el patrón que buscamos

                # Si hay varios de cada tipo tomamos el primero (orden alfabético)
                for fd in sorted(full_date_dirs):
                    for yd in sorted(year_only_dirs):
                        pairs.append(DuplicatePair(
                            artist           = artist,
                            album_title      = title,
                            full_date_folder = os.path.join(artist_path, fd),
                            year_only_folder = os.path.join(artist_path, yd),
                        ))
                        logger.info(
                            "Duplicate detected: '%s' ↔ '%s'",
                            fd, yd,
                        )

        logger.info("DedupService found %d duplicate pair(s)", len(pairs))
        return pairs

    # ------------------------------------------------------------------
    # Eliminación
    # ------------------------------------------------------------------

    def delete_full_date_folders(self, pairs: List[DuplicatePair]) -> DedupResult:
        """
        Elimina las carpetas con fecha completa de cada par.
        Solo borra carpetas que aún existen — es idempotente.

        Devuelve DedupResult con el conteo de éxitos y errores.
        """
        result = DedupResult(pairs_found=len(pairs))

        for pair in pairs:
            folder = pair.full_date_folder
            if not os.path.isdir(folder):
                logger.warning("Skipping (already gone): %s", folder)
                continue
            try:
                shutil.rmtree(folder)
                result.pairs_deleted += 1
                logger.info("Deleted: %s", folder)
            except Exception as exc:
                msg = f"{os.path.basename(folder)}: {exc}"
                result.errors.append(msg)
                logger.error("Failed to delete %s: %s", folder, exc)

        return result

    # ------------------------------------------------------------------
    # Detección y corrección de formato de fecha
    # ------------------------------------------------------------------

    def find_date_format_issues(self) -> List[DateFixEntry]:
        """
        Escanea Library y devuelve todas las carpetas de álbum cuyo nombre
        comienza con fecha completa (YYYY-MM-DD o YYYY-MM) y pueden corregirse
        a formato solo-año.

        Incluye tanto las que tienen par year-only como las solitarias.
        La corrección propuesta se calcula con _build_year_only_name().

        No modifica nada en disco.
        """
        if not os.path.isdir(self._library):
            logger.error("Library path not found: %s", self._library)
            return []

        issues: List[DateFixEntry] = []

        try:
            artist_dirs = [
                d for d in os.listdir(self._library)
                if os.path.isdir(os.path.join(self._library, d))
            ]
        except OSError as exc:
            logger.error("Cannot list library: %s", exc)
            return []

        for artist in sorted(artist_dirs):
            artist_path = os.path.join(self._library, artist)
            try:
                album_dirs = [
                    d for d in os.listdir(artist_path)
                    if os.path.isdir(os.path.join(artist_path, d))
                ]
            except OSError as exc:
                logger.warning("Cannot list artist folder %s: %s", artist_path, exc)
                continue

            for album_dir in album_dirs:
                if not _is_full_date(album_dir):
                    continue
                new_name = _build_year_only_name(album_dir)
                if new_name is None:
                    continue
                issues.append(DateFixEntry(
                    folder_path = os.path.join(artist_path, album_dir),
                    new_name    = new_name,
                    artist      = artist,
                ))
                logger.debug("Date fix candidate: '%s' → '%s'", album_dir, new_name)

        logger.info("find_date_format_issues: %d candidate(s)", len(issues))
        return issues

    def rename_to_year_only(self, issues: List[DateFixEntry]) -> DateFixResult:
        """
        Renombra las carpetas de `issues` al formato solo-año.

        Reglas de seguridad
        -------------------
        - Si el destino ya existe → se omite (skipped) sin error, sin sobreescribir
        - Si la carpeta origen ya no existe → se omite silenciosamente (idempotente)
        - Usa os.rename (atómico dentro del mismo volumen)

        Devuelve DateFixResult con conteos.
        """
        result = DateFixResult(total_found=len(issues))

        for entry in issues:
            src = entry.folder_path
            dst = os.path.join(os.path.dirname(src), entry.new_name)

            if not os.path.isdir(src):
                logger.warning("Skipping (already gone): %s", src)
                continue

            if os.path.exists(dst):
                logger.warning(
                    "Skipping rename — destination already exists: %s", dst
                )
                result.skipped += 1
                continue

            try:
                os.rename(src, dst)
                result.renamed += 1
                logger.info("Renamed: '%s' → '%s'", os.path.basename(src), entry.new_name)
            except Exception as exc:
                msg = f"{os.path.basename(src)}: {exc}"
                result.errors.append(msg)
                logger.error("Failed to rename %s: %s", src, exc)

        return result

    # ------------------------------------------------------------------
    # Detección de nombres malformados
    # ------------------------------------------------------------------

    def find_bad_names(self) -> "tuple[List[BadNameEntry], int]":
        """
        Escanea todas las carpetas de álbum en Library y devuelve las que
        no siguen la nomenclatura esperada: 'YYYY - Title [Xbit-Y.YkHz]'.

        Retorna (bad_entries, total_scanned).

        Casos detectados
        ----------------
        - Texto inesperado después del quality tag  → sufijo basura
        - Quality tag ausente                        → falta el tag de calidad
        - Sin año en el prefijo                      → falta la fecha

        Carpetas ignoradas (no son álbumes)
        ------------------------------------
        - ALT/   — subcarpeta de pistas alternativas
        - Disk N / CD N — subcarpetas de discos dentro de un álbum
        """
        if not os.path.isdir(self._library):
            logger.error("Library path not found: %s", self._library)
            return [], 0

        bad:           List[BadNameEntry] = []
        total_scanned: int                = 0

        _skip_re = re.compile(
            r"^(?:ALT|alt|(?:cd|disc|disk|disco)\s*\d+)$", re.IGNORECASE
        )

        try:
            artist_dirs = [
                d for d in os.listdir(self._library)
                if os.path.isdir(os.path.join(self._library, d))
            ]
        except OSError as exc:
            logger.error("Cannot list library: %s", exc)
            return [], 0

        for artist in sorted(artist_dirs):
            artist_path = os.path.join(self._library, artist)
            try:
                album_dirs = [
                    d for d in os.listdir(artist_path)
                    if os.path.isdir(os.path.join(artist_path, d))
                    and not _skip_re.match(d)
                ]
            except OSError as exc:
                logger.warning("Cannot list artist folder %s: %s", artist_path, exc)
                continue

            for album_dir in album_dirs:
                total_scanned += 1
                reason = _classify_bad_name(album_dir)
                if reason is not None:
                    fixable = reason.startswith("Full date format")
                    bad.append(BadNameEntry(
                        folder     = os.path.join(artist_path, album_dir),
                        artist     = artist,
                        reason     = reason,
                        is_fixable = fixable,
                    ))
                    logger.info("Bad name detected: '%s' — %s", album_dir, reason)

        logger.info(
            "find_bad_names: %d scanned, %d malformed", total_scanned, len(bad)
        )
        return bad, total_scanned


# ---------------------------------------------------------------------------
# Helper para clasificar nombres malformados
# ---------------------------------------------------------------------------

def _classify_bad_name(folder_name: str) -> "str | None":
    """
    Analiza el nombre de una carpeta de álbum y devuelve una descripción del
    problema si no sigue la nomenclatura esperada, o None si es correcto.

    Nomenclatura válida exacta:
        YYYY - Title [Xbit-Y.YkHz]

    Devuelve None si el nombre es correcto.

    Casos especiales
    ----------------
    - Fecha completa (YYYY-MM-DD o YYYY-MM) → "Full date format (auto-fixable)"
      Estas carpetas son corregibles automáticamente con rename_to_year_only().
    """
    quality_match = re.search(r"\[\d+bit-[\d.]+kHz\]", folder_name)

    if quality_match:
        after = folder_name[quality_match.end():]
        if after.strip():
            return f"Unexpected characters after quality tag: '{after.strip()}'"

        # Quality tag en posición correcta — verificar el prefijo
        name_no_q = folder_name[:quality_match.start()].strip()

        # Caso 1: fecha completa YYYY-MM-DD o YYYY-MM  (auto-fixable)
        if re.match(r"^\d{4}-\d{2}", name_no_q):
            return "Full date format (auto-fixable: YYYY-MM-DD → YYYY)"

        # Caso 2: año correcto YYYY → nombre válido
        if re.match(r"^\d{4}\s+-\s+", name_no_q):
            return None   # nombre perfectamente válido

        # Caso 3: tiene quality tag pero sin año reconocible
        return "Missing year prefix (expected YYYY - Title [...])"

    # Sin quality tag
    if re.match(r"^\d{4}-\d{2}", folder_name):
        # Fecha completa pero sin quality tag — es un problema diferente
        return "Full date format and missing quality tag"
    if re.match(r"^\d{4}\s*-\s*", folder_name):
        return "Missing quality tag ([Xbit-Y.YkHz])"
    return "Missing year and quality tag"


# ---------------------------------------------------------------------------
# Modelos — corrección de nombres de artista
# ---------------------------------------------------------------------------

@dataclass
class ArtistNameEntry:
    """
    Carpeta de artista cuyo nombre contiene una lista Python serializada.

    folder_path  : ruta absoluta de la carpeta actual  (nombre malformado)
    new_name     : nombre de carpeta propuesto          (cadena limpia)
    """
    folder_path: str   # ruta absoluta actual
    new_name:    str   # solo el nombre de carpeta destino, sin ruta


@dataclass
class ArtistNameResult:
    """Resumen de la operación de corrección de nombres de artista."""
    total_found:  int       = 0
    renamed:      int       = 0
    skipped:      int       = 0   # destino ya existía
    errors:       List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Helpers — corrección de nombres de artista
# ---------------------------------------------------------------------------

# Detecta el patrón  X', 'Y  o  X", "Y  (separadores de lista Python)
_PY_LIST_SEP_RE = re.compile(r"""['"]\s*,\s*['"]""")


def _fix_artist_name(folder_name: str) -> "str | None":
    """
    Detecta si un nombre de carpeta de artista es una lista Python serializada
    y devuelve el nombre corregido, o None si el nombre ya es correcto.

    Ejemplos:
      "Eurythmics', 'Annie Lennox', 'Dave Stewart"
          → "Eurythmics, Annie Lennox, Dave Stewart"

      "['Eurythmics', 'Annie Lennox']"
          → "Eurythmics, Annie Lennox"

    El patrón que buscamos es la presencia de  ', '  o  ", "  dentro
    del nombre, que delata una repr() de lista de Python.
    """
    if not _PY_LIST_SEP_RE.search(folder_name):
        return None   # nombre limpio, no hay nada que corregir

    # Dividir por el separador de lista Python y limpiar cada fragmento
    parts = _PY_LIST_SEP_RE.split(folder_name)
    clean_parts = []
    for p in parts:
        # Quitar comillas iniciales/finales, corchetes y espacios residuales
        p = p.strip().strip("'\"[]").strip()
        if p:
            clean_parts.append(p)

    if not clean_parts:
        return None

    return ", ".join(clean_parts)


# ---------------------------------------------------------------------------
# ArtistFixService
# ---------------------------------------------------------------------------

class ArtistFixService:
    """
    Servicio de detección y corrección de carpetas de artista con nombres
    malformados (lista Python serializada).

    Uso típico
    ----------
    service = ArtistFixService(library_path)
    issues  = service.find_artist_name_issues()    # solo lectura
    result  = service.rename_artist_folders(issues) # tras confirmación
    """

    def __init__(self, library_path: str) -> None:
        self._library = library_path

    def find_artist_name_issues(self) -> List[ArtistNameEntry]:
        """
        Escanea el primer nivel de Library buscando carpetas de artista
        con nombres que contengan separadores de lista Python (' , ').

        No modifica nada en disco.
        """
        if not os.path.isdir(self._library):
            logger.error("Library path not found: %s", self._library)
            return []

        issues: List[ArtistNameEntry] = []

        try:
            artist_dirs = [
                d for d in os.listdir(self._library)
                if os.path.isdir(os.path.join(self._library, d))
            ]
        except OSError as exc:
            logger.error("Cannot list library: %s", exc)
            return []

        for artist_dir in sorted(artist_dirs):
            new_name = _fix_artist_name(artist_dir)
            if new_name is None:
                continue
            issues.append(ArtistNameEntry(
                folder_path = os.path.join(self._library, artist_dir),
                new_name    = new_name,
            ))
            logger.info("Artist name issue: '%s' → '%s'", artist_dir, new_name)

        logger.info("find_artist_name_issues: %d issue(s) found", len(issues))
        return issues

    def rename_artist_folders(self, issues: List[ArtistNameEntry]) -> ArtistNameResult:
        """
        Renombra las carpetas de artista malformadas al nombre limpio.

        Reglas de seguridad
        -------------------
        - Si el destino ya existe → se omite (skipped), sin sobreescribir
        - Si el origen ya no existe → se omite silenciosamente (idempotente)
        - Usa os.rename (atómico dentro del mismo volumen)
        """
        result = ArtistNameResult(total_found=len(issues))

        for entry in issues:
            src = entry.folder_path
            dst = os.path.join(os.path.dirname(src), entry.new_name)

            if not os.path.isdir(src):
                logger.warning("Skipping (already gone): %s", src)
                continue

            if os.path.exists(dst):
                logger.warning("Skipping — destination already exists: %s", dst)
                result.skipped += 1
                continue

            try:
                os.rename(src, dst)
                result.renamed += 1
                logger.info("Renamed artist: '%s' → '%s'",
                            os.path.basename(src), entry.new_name)
            except Exception as exc:
                msg = f"{os.path.basename(src)}: {exc}"
                result.errors.append(msg)
                logger.error("Failed to rename artist folder %s: %s", src, exc)

        return result
