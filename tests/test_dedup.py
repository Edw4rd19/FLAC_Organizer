"""
test_dedup.py — Tests unitarios para sync/dedup.py

Cubre:
  - _album_slug()   → parseo correcto de nombre de carpeta
  - _is_full_date() → detección de fecha completa vs solo año
  - find_duplicates() con un árbol de carpetas temporal en memoria (tmp_path)

Ejecutar:
  python -m pytest tests/test_dedup.py -v
  o directamente:
  python tests/test_dedup.py
"""

import os
import sys
import tempfile
import unittest

# Asegurar que el paquete raíz esté en sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sync.dedup import (
    _album_slug, _is_full_date, _classify_bad_name,
    _build_year_only_name, _fix_artist_name,
    DedupService, ArtistFixService,
)


class TestAlbumSlug(unittest.TestCase):

    def test_full_date_with_quality(self):
        name = "2005-09-06 - A Bigger Bang [24bit-44.1kHz]"
        slug = _album_slug(name)
        self.assertEqual(slug, ("2005", "a bigger bang", "[24bit-44.1khz]"))

    def test_year_only_with_quality(self):
        name = "2005 - A Bigger Bang [24bit-44.1kHz]"
        slug = _album_slug(name)
        self.assertEqual(slug, ("2005", "a bigger bang", "[24bit-44.1khz]"))

    def test_partial_date_yyyymm(self):
        name = "2005-09 - A Bigger Bang [24bit-44.1kHz]"
        slug = _album_slug(name)
        self.assertEqual(slug, ("2005", "a bigger bang", "[24bit-44.1khz]"))

    def test_same_slug_same_quality(self):
        n1 = "2005-09-06 - A Bigger Bang [24bit-44.1kHz]"
        n2 = "2005 - A Bigger Bang [24bit-44.1kHz]"
        self.assertEqual(_album_slug(n1), _album_slug(n2))

    def test_different_quality_yields_different_slug(self):
        """Muse case: misma fecha y título pero distinta calidad → NO duplicado."""
        n1 = "2022-08-26 - Will Of The People [16bit-44.1kHz]"
        n2 = "2022 - Will Of The People [24bit-96.0kHz]"
        self.assertNotEqual(_album_slug(n1), _album_slug(n2))

    def test_no_quality_tag(self):
        name = "2020 - Some Album"
        slug = _album_slug(name)
        self.assertEqual(slug, ("2020", "some album", ""))

    def test_no_date_returns_none(self):
        name = "Some Random Folder Without Date"
        self.assertIsNone(_album_slug(name))

    def test_case_insensitive_title(self):
        n1 = "2010 - Dark Side Of The Moon [24bit-44.1kHz]"
        n2 = "2010-05-01 - DARK SIDE OF THE MOON [24bit-44.1kHz]"
        self.assertEqual(_album_slug(n1), _album_slug(n2))


class TestIsFullDate(unittest.TestCase):

    def test_full_date_yyyymmdd(self):
        self.assertTrue(_is_full_date("2005-09-06 - A Bigger Bang [24bit-44.1kHz]"))

    def test_partial_date_yyyymm(self):
        self.assertTrue(_is_full_date("2005-09 - A Bigger Bang [24bit-44.1kHz]"))

    def test_year_only(self):
        self.assertFalse(_is_full_date("2005 - A Bigger Bang [24bit-44.1kHz]"))

    def test_no_date(self):
        self.assertFalse(_is_full_date("Just Some Folder"))


class TestFindDuplicates(unittest.TestCase):

    def _make_tree(self, base: str, structure: dict) -> None:
        """Crea un árbol de carpetas vacías según el dict {artista: [carpeta, ...]}."""
        for artist, albums in structure.items():
            artist_path = os.path.join(base, artist)
            os.makedirs(artist_path, exist_ok=True)
            for album in albums:
                os.makedirs(os.path.join(artist_path, album), exist_ok=True)

    def test_no_duplicate_if_different_quality(self):
        """Caso real Muse: mismo álbum, distinta calidad → NO debe detectarse como duplicado."""
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "Muse": [
                    "2022-08-26 - Will Of The People [16bit-44.1kHz]",
                    "2022 - Will Of The People [24bit-96.0kHz]",
                ]
            })
            service = DedupService(tmp)
            self.assertEqual(service.find_duplicates(), [])

    def test_detects_duplicate_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "The Rolling Stones": [
                    "2005-09-06 - A Bigger Bang [24bit-44.1kHz]",
                    "2005 - A Bigger Bang [24bit-44.1kHz]",
                ]
            })
            service = DedupService(tmp)
            pairs = service.find_duplicates()
            self.assertEqual(len(pairs), 1)
            pair = pairs[0]
            self.assertEqual(pair.artist, "The Rolling Stones")
            self.assertIn("2005-09-06", os.path.basename(pair.full_date_folder))
            self.assertNotIn("-09-06", os.path.basename(pair.year_only_folder))

    def test_no_duplicate_if_only_full_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "Artist A": [
                    "2010-03-15 - Some Album [16bit-44.1kHz]",
                ]
            })
            service = DedupService(tmp)
            self.assertEqual(service.find_duplicates(), [])

    def test_no_duplicate_if_only_year_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "Artist B": [
                    "2010 - Some Album [16bit-44.1kHz]",
                ]
            })
            service = DedupService(tmp)
            self.assertEqual(service.find_duplicates(), [])

    def test_multiple_artists_multiple_pairs(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "Artist C": [
                    "2018-07-20 - Album One [24bit-48.0kHz]",
                    "2018 - Album One [24bit-48.0kHz]",
                ],
                "Artist D": [
                    "2015-01-01 - Album Two [16bit-44.1kHz]",
                    "2015 - Album Two [16bit-44.1kHz]",
                ],
                "Artist E": [
                    "2021 - Only Year [24bit-96.0kHz]",   # no duplicado
                ],
            })
            service = DedupService(tmp)
            pairs = service.find_duplicates()
            self.assertEqual(len(pairs), 2)
            artists = {p.artist for p in pairs}
            self.assertIn("Artist C", artists)
            self.assertIn("Artist D", artists)

    def test_delete_is_idempotent(self):
        """Llamar a delete_full_date_folders dos veces no lanza excepción."""
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "Band": [
                    "2000-06-01 - Record [24bit-44.1kHz]",
                    "2000 - Record [24bit-44.1kHz]",
                ]
            })
            service = DedupService(tmp)
            pairs = service.find_duplicates()
            result1 = service.delete_full_date_folders(pairs)
            result2 = service.delete_full_date_folders(pairs)  # carpeta ya no existe
            self.assertEqual(result1.pairs_deleted, 1)
            self.assertEqual(result2.pairs_deleted, 0)   # idempotente
            self.assertEqual(result2.errors, [])

    def test_year_only_folder_preserved_after_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "Band": [
                    "1994-11-02 - Elegant [24bit-44.1kHz]",
                    "1994 - Elegant [24bit-44.1kHz]",
                ]
            })
            service = DedupService(tmp)
            pairs = service.find_duplicates()
            service.delete_full_date_folders(pairs)
            # La carpeta year-only debe seguir existiendo
            year_only = pairs[0].year_only_folder
            self.assertTrue(os.path.isdir(year_only))
            # La carpeta full-date debe haber desaparecido
            full_date = pairs[0].full_date_folder
            self.assertFalse(os.path.isdir(full_date))


class TestClassifyBadName(unittest.TestCase):

    # ---- Nombres válidos -----------------------------------------------
    def test_valid_year_only(self):
        self.assertIsNone(_classify_bad_name("2005 - A Bigger Bang [24bit-44.1kHz]"))

    def test_valid_16bit(self):
        self.assertIsNone(_classify_bad_name("2022 - Will Of The People [16bit-44.1kHz]"))

    def test_valid_192khz(self):
        self.assertIsNone(_classify_bad_name("1991 - Hey Stoopid [24bit-192.0kHz]"))

    # ---- Sufijos inesperados -------------------------------------------
    def test_suffix_copia(self):
        reason = _classify_bad_name("2005 - A Bigger Bang [24bit-44.1kHz] (copia)")
        self.assertIsNotNone(reason)
        self.assertIn("(copia)", reason)

    def test_suffix_underscore(self):
        reason = _classify_bad_name("2005 - A Bigger Bang [24bit-44.1kHz]_backup")
        self.assertIsNotNone(reason)
        self.assertIn("_backup", reason)

    def test_suffix_space_extra(self):
        # Un espacio extra al final es inofensivo en Windows pero técnicamente inválido
        reason = _classify_bad_name("2005 - A Bigger Bang [24bit-44.1kHz]  ")
        # espacios al final → _QUALITY_RE ya los consume con \s* — debe ser válido
        self.assertIsNone(reason)

    def test_suffix_number(self):
        reason = _classify_bad_name("2005 - A Bigger Bang [24bit-44.1kHz] 2")
        self.assertIsNotNone(reason)

    # ---- Sin quality tag -----------------------------------------------
    def test_missing_quality_tag(self):
        reason = _classify_bad_name("2005 - A Bigger Bang")
        self.assertIsNotNone(reason)
        self.assertIn("quality tag", reason.lower())

    def test_missing_quality_tag_with_brackets(self):
        reason = _classify_bad_name("2005 - A Bigger Bang [Deluxe Edition]")
        self.assertIsNotNone(reason)

    # ---- Sin año -------------------------------------------------------
    def test_missing_year(self):
        reason = _classify_bad_name("A Bigger Bang [24bit-44.1kHz]")
        self.assertIsNotNone(reason)
        self.assertIn("year", reason.lower())


class TestFindBadNames(unittest.TestCase):

    def _make_tree(self, base: str, structure: dict) -> None:
        for artist, albums in structure.items():
            artist_path = os.path.join(base, artist)
            os.makedirs(artist_path, exist_ok=True)
            for album in albums:
                os.makedirs(os.path.join(artist_path, album), exist_ok=True)

    def test_all_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "Muse": ["2022 - Will Of The People [24bit-96.0kHz]"],
                "Adele": ["2021 - 30 [24bit-44.1kHz]"],
            })
            service = DedupService(tmp)
            bad, total = service.find_bad_names()
            self.assertEqual(bad, [])
            self.assertEqual(total, 2)

    def test_detects_suffix(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "Muse": [
                    "2022 - Will Of The People [24bit-96.0kHz]",          # válido
                    "2022 - Will Of The People [24bit-96.0kHz] (copia)",  # inválido
                ],
            })
            service = DedupService(tmp)
            bad, total = service.find_bad_names()
            self.assertEqual(len(bad), 1)
            self.assertIn("(copia)", bad[0].reason)
            self.assertEqual(total, 2)

    def test_skips_alt_subfolder(self):
        """Las subcarpetas ALT/ no deben contarse como álbumes malformados."""
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "Artist": [
                    "2020 - Album [16bit-44.1kHz]",
                    "2020 - Album [16bit-44.1kHz]/ALT",   # no se escanea en profundidad
                ],
            })
            # Crear manualmente la subcarpeta ALT dentro del álbum
            alt_path = os.path.join(tmp, "Artist", "2020 - Album [16bit-44.1kHz]", "ALT")
            os.makedirs(alt_path, exist_ok=True)
            service = DedupService(tmp)
            bad, total = service.find_bad_names()
            self.assertEqual(bad, [])

    def test_missing_quality_tag_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "Artist": ["2018 - No Quality Tag Here"],
            })
            service = DedupService(tmp)
            bad, total = service.find_bad_names()
            self.assertEqual(len(bad), 1)
            self.assertIn("quality tag", bad[0].reason.lower())


# ---------------------------------------------------------------------------
# _build_year_only_name
# ---------------------------------------------------------------------------

class TestBuildYearOnlyName(unittest.TestCase):

    def test_full_date_yyyymmdd(self):
        result = _build_year_only_name("2013-10-21 - PRISM (Deluxe) [16bit-44.1kHz]")
        self.assertEqual(result, "2013 - PRISM (Deluxe) [16bit-44.1kHz]")

    def test_full_date_yyyymm(self):
        result = _build_year_only_name("2013-10 - PRISM (Deluxe) [16bit-44.1kHz]")
        self.assertEqual(result, "2013 - PRISM (Deluxe) [16bit-44.1kHz]")

    def test_preserves_title_case(self):
        """El título se conserva con su capitalización original."""
        result = _build_year_only_name("2005-09-06 - A Bigger Bang [24bit-44.1kHz]")
        self.assertEqual(result, "2005 - A Bigger Bang [24bit-44.1kHz]")

    def test_preserves_quality_tag(self):
        result = _build_year_only_name("1991-11-13 - Hey Stoopid [24bit-192.0kHz]")
        self.assertEqual(result, "1991 - Hey Stoopid [24bit-192.0kHz]")

    def test_no_quality_tag(self):
        result = _build_year_only_name("2005-09-06 - A Bigger Bang")
        self.assertEqual(result, "2005 - A Bigger Bang")

    def test_year_only_returns_none(self):
        """Un nombre ya correcto no debe tocarse."""
        self.assertIsNone(_build_year_only_name("2005 - A Bigger Bang [24bit-44.1kHz]"))

    def test_no_date_returns_none(self):
        self.assertIsNone(_build_year_only_name("Just A Folder"))

    def test_katy_perry_real_case(self):
        """Caso real reportado por el usuario."""
        result = _build_year_only_name("2013-10-21 - PRISM (Deluxe) [16bit-44.1kHz]")
        self.assertEqual(result, "2013 - PRISM (Deluxe) [16bit-44.1kHz]")


# ---------------------------------------------------------------------------
# DedupService — find_date_format_issues + rename_to_year_only
# ---------------------------------------------------------------------------

class TestDateFix(unittest.TestCase):

    def _make_tree(self, base: str, structure: dict) -> None:
        for artist, albums in structure.items():
            artist_path = os.path.join(base, artist)
            os.makedirs(artist_path, exist_ok=True)
            for album in albums:
                os.makedirs(os.path.join(artist_path, album), exist_ok=True)

    def test_find_full_date_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "Katy Perry": [
                    "2013-10-21 - PRISM (Deluxe) [16bit-44.1kHz]",  # debe detectarse
                    "2010 - Teenage Dream [16bit-44.1kHz]",           # correcto, ignorar
                ],
            })
            service = DedupService(tmp)
            issues = service.find_date_format_issues()
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0].artist, "Katy Perry")
            self.assertEqual(issues[0].new_name, "2013 - PRISM (Deluxe) [16bit-44.1kHz]")

    def test_no_issues_when_all_year_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "Adele": ["2021 - 30 [24bit-44.1kHz]", "2015 - 25 [16bit-44.1kHz]"],
            })
            service = DedupService(tmp)
            self.assertEqual(service.find_date_format_issues(), [])

    def test_rename_executes_correctly(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "Katy Perry": ["2013-10-21 - PRISM (Deluxe) [16bit-44.1kHz]"],
            })
            service = DedupService(tmp)
            issues  = service.find_date_format_issues()
            result  = service.rename_to_year_only(issues)

            self.assertEqual(result.renamed, 1)
            self.assertEqual(result.skipped, 0)
            self.assertEqual(result.errors, [])

            new_path = os.path.join(tmp, "Katy Perry", "2013 - PRISM (Deluxe) [16bit-44.1kHz]")
            old_path = os.path.join(tmp, "Katy Perry", "2013-10-21 - PRISM (Deluxe) [16bit-44.1kHz]")
            self.assertTrue(os.path.isdir(new_path))
            self.assertFalse(os.path.isdir(old_path))

    def test_rename_skips_when_dest_exists(self):
        """Si ya existe la carpeta destino no sobreescribe."""
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "Muse": [
                    "2009-09-14 - The Resistance [24bit-44.1kHz]",
                    "2009 - The Resistance [24bit-44.1kHz]",   # ya existe
                ],
            })
            service = DedupService(tmp)
            issues  = service.find_date_format_issues()
            result  = service.rename_to_year_only(issues)

            self.assertEqual(result.renamed, 0)
            self.assertEqual(result.skipped, 1)
            self.assertEqual(result.errors, [])
            # La carpeta full-date sigue existiendo (no se borró)
            old_path = os.path.join(tmp, "Muse", "2009-09-14 - The Resistance [24bit-44.1kHz]")
            self.assertTrue(os.path.isdir(old_path))

    def test_rename_is_idempotent(self):
        """Llamar dos veces no lanza error."""
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "Artist": ["2020-05-01 - Album [24bit-48.0kHz]"],
            })
            service = DedupService(tmp)
            issues  = service.find_date_format_issues()
            service.rename_to_year_only(issues)
            # Segunda llamada: la carpeta origen ya no existe
            result2 = service.rename_to_year_only(issues)
            self.assertEqual(result2.renamed,  0)
            self.assertEqual(result2.errors,   [])

    def test_multiple_artists(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, {
                "Katy Perry": ["2013-10-21 - PRISM (Deluxe) [16bit-44.1kHz]"],
                "Muse":       ["2012-10-01 - The 2nd Law [24bit-44.1kHz]"],
                "Adele":      ["2021 - 30 [24bit-44.1kHz]"],  # correcto, no tocar
            })
            service = DedupService(tmp)
            issues  = service.find_date_format_issues()
            self.assertEqual(len(issues), 2)
            result  = service.rename_to_year_only(issues)
            self.assertEqual(result.renamed, 2)


# ---------------------------------------------------------------------------
# _fix_artist_name
# ---------------------------------------------------------------------------

class TestFixArtistName(unittest.TestCase):

    # ---- Nombres que deben corregirse ----------------------------------
    def test_real_case_eurythmics(self):
        """Caso real reportado por el usuario."""
        result = _fix_artist_name("Eurythmics', 'Annie Lennox', 'Dave Stewart")
        self.assertEqual(result, "Eurythmics, Annie Lennox, Dave Stewart")

    def test_with_brackets(self):
        result = _fix_artist_name("['Eurythmics', 'Annie Lennox']")
        self.assertEqual(result, "Eurythmics, Annie Lennox")

    def test_two_artists(self):
        result = _fix_artist_name("Jay-Z', 'Kanye West")
        self.assertEqual(result, "Jay-Z, Kanye West")

    def test_double_quotes(self):
        result = _fix_artist_name('Artist A", "Artist B", "Artist C')
        self.assertEqual(result, "Artist A, Artist B, Artist C")

    def test_with_leading_bracket_and_quote(self):
        result = _fix_artist_name("['Artist A', 'Artist B', 'Artist C']")
        self.assertEqual(result, "Artist A, Artist B, Artist C")

    # ---- Nombres que NO deben modificarse ------------------------------
    def test_single_artist_clean(self):
        self.assertIsNone(_fix_artist_name("Pink Floyd"))

    def test_comma_separated_already_clean(self):
        """Comas normales sin comillas no deben detectarse como lista Python."""
        self.assertIsNone(_fix_artist_name("Crosby, Stills, Nash & Young"))

    def test_artist_with_apostrophe(self):
        """Apóstrofos en nombres normales no deben detectarse."""
        self.assertIsNone(_fix_artist_name("Guns N' Roses"))

    def test_empty_string(self):
        self.assertIsNone(_fix_artist_name(""))


# ---------------------------------------------------------------------------
# ArtistFixService
# ---------------------------------------------------------------------------

class TestArtistFixService(unittest.TestCase):

    def _make_tree(self, base: str, artists: list) -> None:
        for artist in artists:
            os.makedirs(os.path.join(base, artist), exist_ok=True)

    def test_finds_malformed_artists(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, [
                "Eurythmics', 'Annie Lennox', 'Dave Stewart",
                "Pink Floyd",
                "Jay-Z', 'Kanye West",
            ])
            service = ArtistFixService(tmp)
            issues  = service.find_artist_name_issues()
            self.assertEqual(len(issues), 2)
            new_names = {e.new_name for e in issues}
            self.assertIn("Eurythmics, Annie Lennox, Dave Stewart", new_names)
            self.assertIn("Jay-Z, Kanye West", new_names)

    def test_no_issues_when_all_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, ["Pink Floyd", "Adele", "Muse"])
            service = ArtistFixService(tmp)
            self.assertEqual(service.find_artist_name_issues(), [])

    def test_rename_executes_correctly(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, ["Eurythmics', 'Annie Lennox', 'Dave Stewart"])
            service = ArtistFixService(tmp)
            issues  = service.find_artist_name_issues()
            result  = service.rename_artist_folders(issues)

            self.assertEqual(result.renamed, 1)
            self.assertEqual(result.skipped, 0)
            self.assertEqual(result.errors,  [])

            old = os.path.join(tmp, "Eurythmics', 'Annie Lennox', 'Dave Stewart")
            new = os.path.join(tmp, "Eurythmics, Annie Lennox, Dave Stewart")
            self.assertFalse(os.path.isdir(old))
            self.assertTrue(os.path.isdir(new))

    def test_skips_when_dest_exists(self):
        """Si ya existe una carpeta con el nombre limpio no sobreescribe."""
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, [
                "Eurythmics', 'Annie Lennox', 'Dave Stewart",
                "Eurythmics, Annie Lennox, Dave Stewart",   # ya existe
            ])
            service = ArtistFixService(tmp)
            issues  = service.find_artist_name_issues()
            result  = service.rename_artist_folders(issues)

            self.assertEqual(result.renamed,  0)
            self.assertEqual(result.skipped,  1)
            # La carpeta malformada sigue existiendo
            old = os.path.join(tmp, "Eurythmics', 'Annie Lennox', 'Dave Stewart")
            self.assertTrue(os.path.isdir(old))

    def test_rename_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_tree(tmp, ["Jay-Z', 'Kanye West"])
            service = ArtistFixService(tmp)
            issues  = service.find_artist_name_issues()
            service.rename_artist_folders(issues)
            result2 = service.rename_artist_folders(issues)  # origen ya no existe
            self.assertEqual(result2.renamed, 0)
            self.assertEqual(result2.errors,  [])


if __name__ == "__main__":
    unittest.main(verbosity=2)

