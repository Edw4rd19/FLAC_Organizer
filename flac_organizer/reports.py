"""
reports.py — Presentación y persistencia de resultados.

ReportService consume la lista de AlbumResult producida por SyncService
y es responsable de:
  - Imprimir el resumen en consola (con colores ANSI opcionales)
  - Guardar el archivo CSV con timestamp
  - No tiene conocimiento de archivos, metadatos ni lógica de negocio

Separar los reportes del servicio principal permite cambiar el formato
de salida (JSON, HTML, etc.) sin tocar la lógica de comparación.
"""

from __future__ import annotations

import csv
import logging
import os
from datetime import datetime
from typing import List

from .models import AlbumResult, SyncStatus

logger = logging.getLogger(__name__)


class ReportService:
    """Genera resúmenes en consola y CSV a partir de una lista de AlbumResult."""

    def __init__(self, report_folder: str) -> None:
        self._folder = report_folder

    # ------------------------------------------------------------------
    # Consola
    # ------------------------------------------------------------------

    def print_summary(self, results: List[AlbumResult]) -> None:
        """Prints a structured summary grouped by SyncStatus."""
        import re

        new     = [r for r in results if r.status == SyncStatus.NEW]
        alt     = [r for r in results if r.status == SyncStatus.ALT]
        skipped = [r for r in results if r.status == SyncStatus.SKIPPED]
        errors  = [r for r in results if r.status == SyncStatus.ERROR]
        total   = len(results)

        W     = 62
        rule  = "─" * W
        heavy = "═" * W

        def short(p: str, n: int = 46) -> str:
            return p if len(p) <= n else "…" + p[-(n - 1):]

        print(f"\n{heavy}")
        print(f"  SYNC REPORT")
        print(heavy)

        # NEW
        print(f"\n  [ NEW ]  {len(new)} album(s) added")
        if new:
            print(f"  {rule}")
            for r in new:
                suffix = f"  [{r.disk_suffix}]" if r.disk_suffix else ""
                print(f"  + {short(r.dest_path)}{suffix}")

        # ALT
        print(f"\n  [ ALT ]  {len(alt)} album(s) with differing tracks")
        if alt:
            print(f"  {rule}")
            for r in alt:
                suffix = f"  [{r.disk_suffix}]" if r.disk_suffix else ""
                print(f"  ~ {short(r.dest_path)}{suffix}")
                for t in r.alt_tracks:
                    reason = r.alt_reasons.get(t, "") if hasattr(r, "alt_reasons") else ""
                    reason_str = f"  ↳  {reason}" if reason else ""
                    print(f"      {t}{reason_str}")

        # SKIPPED
        print(f"\n  [ --- ]  {len(skipped)} album(s) skipped  (identical)")

        # ERRORS
        if errors:
            print(f"\n  [ ERR ]  {len(errors)} error(s)")
            print(f"  {rule}")
            for r in errors:
                print(f"  ! {short(r.source_path)}")
                if r.error_msg:
                    print(f"      ↳  {r.error_msg}")

        # Footer
        print(f"\n{rule}")
        new_s  = f"NEW {len(new)}"
        alt_s  = f"ALT {len(alt)}"
        skp_s  = f"SKIPPED {len(skipped)}"
        err_s  = f"ERRORS {len(errors)}"
        tot_s  = f"TOTAL {total}"
        stats  = f"  {tot_s}   {new_s}   {alt_s}   {skp_s}   {err_s}"
        print(stats)
        print(heavy + "\n")

    # ------------------------------------------------------------------
    # CSV
    # ------------------------------------------------------------------

    def save_csv(self, results: List[AlbumResult]) -> str:
        """
        Guarda un CSV con columnas: TYPE, ARTIST, ALBUM, QUALITY, DISK, DEST_PATH, TRACK, REASON, ERROR
        Devuelve la ruta del archivo generado.

        Columnas adicionales respecto al diseño original:
          ARTIST y ALBUM  → facilitan filtrar en Excel / LibreOffice
          QUALITY         → el quality_tag del álbum ej. [24bit-96.0kHz]
          REASON          → Por qué se marcó como ALT
          ERROR           → mensaje de error cuando TYPE=ERROR
        """
        os.makedirs(self._folder, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename  = os.path.join(self._folder, f"music_report_{timestamp}.csv")

        with open(filename, mode="w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh)
            writer.writerow(["TYPE", "ARTIST", "ALBUM", "QUALITY", "DISK", "DEST_PATH", "TRACK", "REASON", "ERROR"])

            for r in results:
                artist  = r.metadata.artist       if r.metadata else ""
                album   = r.metadata.album        if r.metadata else ""
                quality = r.metadata.quality_tag  if r.metadata else ""
                disk    = r.disk_suffix

                if r.status == SyncStatus.NEW:
                    writer.writerow(["NEW_ALBUM", artist, album, quality, disk, r.dest_path, "", "", ""])

                elif r.status == SyncStatus.ALT:
                    for track in r.alt_tracks:
                        reason = r.alt_reasons.get(track, "") if hasattr(r, 'alt_reasons') else ""
                        writer.writerow(["ALT_TRACK", artist, album, quality, disk, r.dest_path, track, reason, ""])

                elif r.status == SyncStatus.SKIPPED:
                    writer.writerow(["SKIPPED", artist, album, quality, disk, r.dest_path, "", "", ""])

                elif r.status == SyncStatus.ERROR:
                    writer.writerow(["ERROR", artist, album, quality, disk, r.source_path, "", "", r.error_msg or ""])

        logger.info("CSV report saved: %s", filename)
        return filename

