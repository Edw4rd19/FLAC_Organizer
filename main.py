"""
main.py — Entry point de CrateCurator.

Responsabilidades
-----------------
  1. Leer la configuración (config.py)
  2. Delegar todo lo demás a sync.console.run_menu()

Para cambiar rutas             → edita config.py
Para cambiar menú / display    → edita sync/console.py
Para cambiar lógica de negocio → edita sync/service.py

Uso
---
  python main.py
"""

from config import DEFAULT_CONFIG
from sync.console import run_menu

if __name__ == "__main__":
    run_menu(
        source             = DEFAULT_CONFIG.source_new,
        library            = DEFAULT_CONFIG.library,
        report_folder      = DEFAULT_CONFIG.report_folder,
        extension          = DEFAULT_CONFIG.extension,
        log_file           = DEFAULT_CONFIG.log_file,
        source_cache_file  = DEFAULT_CONFIG.source_cache_file,
        library_cache_file = DEFAULT_CONFIG.md5_cache_file,
        min_tracks         = DEFAULT_CONFIG.min_tracks,
        min_duration_sec   = DEFAULT_CONFIG.min_duration_sec,
        short_track_ratio  = DEFAULT_CONFIG.short_track_ratio,
    )
