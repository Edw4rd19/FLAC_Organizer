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

from .models import AlbumResult, AlbumWarning, SyncStatus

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
                    reason = r.alt_reasons.get(t, "")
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
        Guarda sync_report_{timestamp}.csv con el resultado de la sincronización.
        Columnas: TYPE, ARTIST, ALBUM, QUALITY, DISK, DEST_PATH, TRACK, REASON, ERROR
        Devuelve la ruta del archivo generado.
        """
        os.makedirs(self._folder, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename  = os.path.join(self._folder, f"sync_report_{timestamp}.csv")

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
                        reason = r.alt_reasons.get(track, "")
                        writer.writerow(["ALT_TRACK", artist, album, quality, disk, r.dest_path, track, reason, ""])

                elif r.status == SyncStatus.SKIPPED:
                    writer.writerow(["SKIPPED", artist, album, quality, disk, r.dest_path, "", "", ""])

                elif r.status == SyncStatus.ERROR:
                    writer.writerow(["ERROR", artist, album, quality, disk, r.source_path, "", "", r.error_msg or ""])

        logger.info("Sync report saved: %s", filename)
        return filename

    def save_audit_csv(self, warnings: List[AlbumWarning]) -> str:
        """
        Guarda source_audit_{timestamp}.csv con las advertencias de la auditoría.
        Columnas: WARNING_TYPE, ARTIST, ALBUM, FOLDER, TRACK_COUNT, SHORT_COUNT, DETAIL
        Devuelve la ruta del archivo generado.
        """
        os.makedirs(self._folder, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename  = os.path.join(self._folder, f"source_audit_{timestamp}.csv")

        with open(filename, mode="w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh)
            writer.writerow(["WARNING_TYPE", "ARTIST", "ALBUM", "FOLDER", "TRACK_COUNT", "SHORT_COUNT", "DETAIL"])
            for w in warnings:
                writer.writerow([
                    w.warning_type.value,
                    w.artist,
                    w.album,
                    w.folder,
                    w.track_count,
                    w.short_count,
                    w.detail,
                ])

        logger.info("Audit report saved: %s", filename)
        return filename

