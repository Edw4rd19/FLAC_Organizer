"""
main.py — Entry point del FLAC Organizer.
1
Responsabilidades
-----------------
  1. Leer la configuración (config.py)
  2. Delegar todo lo demás a console.run_menu()

Para cambiar rutas             → edita config.py
Para cambiar menú / display    → edita flac_organizer/console.py
Para cambiar lógica de negocio → edita flac_organizer/service.py

Uso
---
  python main.py
"""

from config import DEFAULT_CONFIG
from flac_organizer.console import run_menu

if __name__ == "__main__":
    run_menu(
        source             = DEFAULT_CONFIG.source_new,
        library            = DEFAULT_CONFIG.library,
        report_folder      = DEFAULT_CONFIG.report_folder,
        extension          = DEFAULT_CONFIG.extension,
        log_file           = DEFAULT_CONFIG.log_file,
        source_cache_file  = DEFAULT_CONFIG.source_cache_file,
        library_cache_file = DEFAULT_CONFIG.md5_cache_file,
    )
