# AGENTS.md — CrateCurator

## Descripción del proyecto
Herramienta Python para sincronizar una carpeta de descargas de música FLAC (**Source**)
con una colección principal (**Destination**). Compara álbumes por metadata y MD5, copia
álbumes nuevos, y envía pistas distintas a una subcarpeta `ALT/`. Genera log y CSV por
ejecución. Se opera mediante un menú interactivo en terminal con colores ANSI.

---

## Estructura del proyecto

```
├── main.py                  # Entry point puro: lee config y llama a console.run_menu()
├── config.py                # Config inmutable (dataclass frozen). Editar aquí las rutas.
├── legacy/
│   └── FLAC_Organizer.py    # Archivo legado (monolítico). NO modificar; referencia histórica.
├── qobuz/
│   ├── api.py               # Cliente HTTP Qobuz
│   ├── catalog.py           # Búsqueda y comparación contra catálogo
│   ├── checker.py           # Lógica de verificación de álbumes
│   ├── console.py           # Menú interactivo Qobuz
│   └── downloader.py        # Descarga de álbumes FLAC desde Qobuz
└── sync/
    ├── models.py            # DataClasses: AudioMetadata, AlbumResult, SyncStatus, AlbumWarning, WarningType
    ├── cache.py             # MD5Cache persistente en JSON (invalidado por mtime+size)
    ├── repositories.py      # SourceRepository + LibraryRepository + AlbumEntry (todo el I/O aquí)
    ├── service.py           # SyncService — lógica de negocio pura, sin I/O directo
    ├── auditor.py           # SourceAuditor — detecta álbumes incompletos y pistas corruptas
    ├── reports.py           # ReportService — sync_report CSV y source_audit CSV
    ├── dedup.py             # DedupService — detecta y elimina carpetas duplicadas en Library
    └── console.py           # Menú interactivo, colores ANSI, progreso tqdm, orquestación
```

---

## Cómo ejecutar

```powershell
python main.py
```

Se abre un menú interactivo en layout de 2 filas × 2 columnas:

```
╔════════════════════════════════════════════════════════════════════════╗
║                          CRATE  CURATOR                               ║
╠════════════════════════════════════════════════════════════════════════╣
║  [1]   Sync Music Library        [2]   Utils                         ║
║  [3]   Settings                  [0]   Exit                          ║
╚════════════════════════════════════════════════════════════════════════╝
```

- `[1]` **Sync Music Library** — submenú con External Library y Qobuz
- `[2]` **Utils** — Library Cleanup (dedup, bad names, date fix, artist fix)
- `[3]` **Settings** — rutas y gestión de caché
- `[0]` **Exit**

> El entorno virtual está en `venv/`. Activar con `.\venv\Scripts\Activate.ps1`.

---

## Arquitectura: reglas de oro

| Capa | Responsabilidad | NO debe hacer |
|---|---|---|
| `models.py` | Definir estructuras de datos | I/O, lógica de negocio |
| `cache.py` | Gestionar hashes MD5 en disco | Conocer formatos de audio |
| `repositories.py` | Todo acceso a archivos (`os`, `shutil`, `mutagen`) | Decidir qué hacer con los datos |
| `service.py` | Reglas de comparación NEW/ALT/SKIPPED | Llamar `os`, `shutil` directamente |
| `auditor.py` | Detectar álbumes incompletos y pistas corruptas en Source | Modificar archivos, UI |
| `dedup.py` | Detectar/eliminar duplicados por formato de fecha | Conocer formatos de audio, UI |
| `reports.py` | Formatear y guardar resultados (sync_report + source_audit) | Modificar archivos de la biblioteca |
| `console.py` | Menú, colores, progreso tqdm, orquestación del pipeline | Lógica de negocio, I/O de audio |
| `main.py` | Leer config e invocar `console.run_menu()` | Cualquier otra lógica |

---

## Convenciones críticas del dominio

### Nomenclatura de carpetas en Destination
```
{artist}/{year} - {album} [{bits}bit-{sample_rate}kHz]
# Ejemplo: Pink Floyd/1979 - The Wall [24bit-96.0kHz]
```
La propiedad `AudioMetadata.folder_name` construye esto automáticamente.

### AlbumEntry — tipo de entrada al pipeline
`AlbumEntry` es un `NamedTuple` definido en `repositories.py` (no en `models.py`).
Es la unidad que viaja de `SourceRepository.collect_album_paths()` → `SyncService.process_album()`.
```python
AlbumEntry(source_folder="D:/source/Pink Floyd/The Wall/CD1", disk_suffix="Disk 1")
```
`disk_suffix=""` para álbumes normales; `"Disk N"` para multi-CD.

### Detección de pistas ALT
Una pista se manda a `ALT/` si:
- Su nombre no existe en Destination (pista nueva/exclusiva)
- Su nombre existe pero el **MD5 difiere** (masterización/versión distinta)

La razón de la diferencia se guarda en `AlbumResult.alt_reasons` y se muestra en consola y CSV:
- `"New track"` — el nombre no existe en Destination
- `"Case mismatch (…)"` — mismo nombre en capitalización distinta
- `"Size mismatch (Source: X bytes vs Dest: Y bytes)"` — distinto peso
- `"Hash mismatch (metadata/artwork)"` — mismo tamaño pero MD5 diferente

`copy_to_alt()` **no sobreescribe** pistas ya presentes en `ALT/` (usa `shutil.copy2` sin forzar).

### Caché MD5 — dos archivos independientes
Se usan **dos instancias separadas** de `MD5Cache`, cada una con su propio JSON:

| Caché | Archivo | Estrategia de guardado |
|---|---|---|
| `source_cache` | `md5_cache_source.json` | `save_compact(active_files)` — purga entradas huérfanas de runs anteriores |
| `library_cache` | `md5_cache_library.json` | `save()` — persiste todo; Destination es estable |

`save_compact()` conserva los hashes si Source no cambió entre runs (p.ej. dry-run → sync),
pero limpia automáticamente los fantasmas cuando Source cambia.

La clave de cada entrada es `ruta_absoluta|tamaño_bytes|mtime` → se invalida sola si el archivo cambia.

El hashing es **paralelo** (`ThreadPoolExecutor`, constante `_HASH_WORKERS = 8` en `repositories.py`)
via la función privada `_parallel_hash()`, compartida por ambos repositorios.

### SourceRepository — seguimiento de archivos vistos
`SourceRepository` acumula en `_seen_files: set[str]` todos los FLACs listados durante el run.
Se usa para llamar a `source_cache.save_compact()` al finalizar.
Se resetea a `set()` entre runs consecutivos del menú (sin reiniciar el proceso).

### Config — campos vs propiedades
Campos obligatorios al construir `Config`:
```python
Config(source_new=..., library=..., report_folder=...)
```
Propiedades derivadas (`@property`, no se pasan al constructor):
- `config.md5_cache_file`    → `report_folder/md5_cache_library.json`
- `config.source_cache_file` → `report_folder/md5_cache_source.json`
- `config.log_file`          → `report_folder/music_sync.log`

### Colores ANSI en consola
Definidos en `console.py`. Se activan automáticamente en Windows 10+ mediante
`ctypes.SetConsoleMode`. En terminales sin soporte, `_c()` devuelve el texto plano sin códigos.

Paleta usada:
- Verde `[+] NEW` — álbum nuevo
- Amarillo `[~] ALT` — pistas distintas
- Rojo `[!] ERR` — errores
- Cyan — barra de progreso y header
- Dim — rutas secundarias, razones ALT, prompts

### Sanitización de rutas
`_sanitize(text)` en `repositories.py` elimina los caracteres `<>:"/\|?*` de los valores
de metadata antes de usarlos en rutas de Windows. Se aplica a `artist` y `album`.

### Metadata de artista
Orden de preferencia: `albumartist` → `artist` → `"Unknown Artist"`.
El `date` se trunca a 4 caracteres para obtener solo el año: `year = date[:4]`.
Fallback: tag `year` si `date` no existe.

### CSV de reporte
Columnas: `TYPE, ARTIST, ALBUM, QUALITY, DISK, DEST_PATH, TRACK, REASON, ERROR`
- `TYPE` → `NEW_ALBUM` | `ALT_TRACK` | `SKIPPED` | `ERROR`
- `QUALITY` → quality_tag del álbum, ej. `[24bit-96.0kHz]`
- `REASON` → razón textual de por qué una pista se marcó como ALT
- Las filas `ALT_TRACK` se repiten una por pista distinta.
- Nombre del archivo: `sync_report_{timestamp}.csv` en `REPORT_FOLDER`.
- El nombre del archivo y su carpeta se muestran directamente en los boxes
  `ANALYSIS COMPLETE` y `SYNC COMPLETE` — no existe pantalla de reporte separada.

### SourceAuditor — auditoría de calidad de Source

`SourceAuditor` (en `sync/auditor.py`) analiza los `AlbumEntry` de Source **antes de sincronizar**
para detectar descargas defectuosas. Produce `List[AlbumWarning]`.

**Tipos de advertencia (`WarningType` en `models.py`):**

| Tipo | Condición | Causa típica |
|---|---|---|
| `FEW_TRACKS` | Álbum con menos de `min_tracks` pistas | Descarga incompleta |
| `SHORT_TRACKS` | Más del `short_track_ratio` de pistas duran < `min_duration_sec` s | Token expirado al descargar |

**Parámetros configurables en `config.py`:**
```python
min_tracks        = 3      # mínimo de pistas para no generar FEW_TRACKS
min_duration_sec  = 60     # duración mínima de pista en segundos
short_track_ratio = 0.33   # fracción máxima de pistas cortas permitida (0–1)
```

**`AlbumWarning` (en `models.py`):**
```python
AlbumWarning(folder, artist, album, warning_type, detail, track_count, short_count)
```

**Flujo en el pipeline:**
1. `_run_analysis()` → devuelve `(results, entries)`
2. `SourceAuditor.audit(entries)` → `List[AlbumWarning]`
3. `reporter.save_audit_csv(warnings)` → `source_audit_{timestamp}.csv`
4. `ANALYSIS COMPLETE` muestra sección `[ WARN ]` con desglose por tipo
5. Si hay warnings, el nombre del `source_audit` CSV aparece también en el box

**Reporte de auditoría:**
- Nombre: `source_audit_{timestamp}.csv` en `REPORT_FOLDER`
- Columnas: `WARNING_TYPE, ARTIST, ALBUM, FOLDER, TRACK_COUNT, SHORT_COUNT, DETAIL`
- Solo se genera si hay al menos un warning

---

## Dependencias externas
```
mutagen    # lectura de metadata FLAC (bits_per_sample, sample_rate, tags)
tqdm       # barra de progreso en console.py
```

---

## Agregar una nueva fuente de datos o formato
1. Añadir extensión a `config.py` (campo `extension`)
2. Implementar nuevo método en `SourceRepository` o subclasificar
3. El `SyncService` no requiere cambios si el repositorio respeta la interfaz

### DedupService — detección de duplicados por formato de fecha

`DedupService` (en `sync/dedup.py`) detecta carpetas que representan el mismo álbum con dos
formatos de fecha distintos y propone eliminar las que usan fecha completa.

**Patrón detectado:**
```
2005-09-06 - A Bigger Bang [24bit-44.1kHz]   ← fecha completa  → SE ELIMINA
2005       - A Bigger Bang [24bit-44.1kHz]   ← solo año        → SE CONSERVA
```

**Algoritmo de comparación:** se genera un slug `(year, normalized_title)` por carpeta:
- Se elimina el quality tag `[Xbit-YkHz]`
- La fecha `YYYY-MM-DD` o `YYYY-MM` se reduce a `YYYY`
- El título se normaliza a minúsculas para comparar sin dependencia de capitalización

**Modelos propios (en `dedup.py`, no en `models.py`):**
- `DuplicatePair(artist, album_title, full_date_folder, year_only_folder)`
- `DedupResult(pairs_found, pairs_deleted, errors)`

**Flujo de uso desde `console.py`:**
1. `DedupService(library).find_duplicates()` → lista de `DuplicatePair` (solo lectura)
2. Mostrar al usuario los pares con `[✗]` (a eliminar) y `[✓]` (a conservar)
3. Pedir confirmación `[Y]` antes de borrar
4. `service.delete_full_date_folders(pairs)` → `DedupResult`

`delete_full_date_folders()` es **idempotente**: omite carpetas que ya no existen.
La operación **no se puede deshacer** — el menú advierte al usuario explícitamente.

## Consideraciones conocidas (del historial de errores reales)
- `albumartist` puede contener múltiples artistas separados por comas → son válidos como nombre de carpeta
- Algunos álbumes tienen subdirectorios `CD1/`, `Disc 1/` → `collect_album_paths()` los detecta como álbumes independientes
- Caracteres especiales Unicode en nombres de artista son frecuentes (ñ, é, ü, etc.) — el log usa `encoding="utf-8"` obligatoriamente
- La regex de multi-disco (`^(?:cd|disc|disk|disco)\s*(\d+)$`) acepta `CD1`, `Disc 1`, `Disk 2`, `disco 1`; verificable con `test_multi.py`
- Si `mutagen.File()` devuelve `None` o lanza excepción, el álbum se registra como `SyncStatus.ERROR` y el proceso continúa
- El caché MD5 se escribe atómicamente (`os.replace`) para evitar corrupción en interrupciones (Ctrl+C); ambos `cache.save()` están en un bloque `finally` en `console.py`
- El `StreamHandler` de logging fue eliminado intencionalmente — todo output a consola pasa por `tqdm.write()` para no romper la barra de progreso
- `DedupService.find_duplicates()` solo escanea el primer nivel de carpetas bajo cada artista — no es recursivo más allá de `Library/Artist/Album/`
- Al arrancar el análisis se imprime `External library —  N albums found` (sin multi-disc count); el menú principal no muestra Source/Destination, éstas aparecen en los boxes `ANALYSIS COMPLETE` y `SYNC COMPLETE`
- No existe pantalla de "Full Report" separada; el nombre y carpeta del CSV se muestran inline en los boxes de resultados
