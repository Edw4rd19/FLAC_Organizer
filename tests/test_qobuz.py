"""
tests/test_qobuz.py — Smoke tests de la integración Qobuz.

Verifica:
  1. PrivateAPI inicializa sin excepción
  2. find_artist_id devuelve int para "Daft Punk"
  3. fetch_discography devuelve al menos un álbum con estructura correcta
  4. compare_artist devuelve las tres listas esperadas

Ejecutar:
    python -m pytest tests/test_qobuz.py -v
    python tests/test_qobuz.py
"""
from __future__ import annotations

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from qobuz import PrivateAPI, find_artist_id, fetch_discography, compare_artist

TEST_ARTIST = "Daft Punk"


def test_api_initializes() -> None:
    api = PrivateAPI()
    assert api is not None
    print("  [OK] PrivateAPI initialized")


def test_find_artist() -> None:
    api = PrivateAPI()
    aid = find_artist_id(api, TEST_ARTIST)
    assert isinstance(aid, int), f"Expected int, got {type(aid)}"
    print(f"  [OK] {TEST_ARTIST} → id={aid}")


def test_fetch_discography() -> None:
    api    = PrivateAPI()
    aid    = find_artist_id(api, TEST_ARTIST)
    albums = fetch_discography(api, aid, min_tracks=4)
    assert len(albums) > 0, "Expected at least one album"
    required = {"id", "title", "year", "bits", "sample_rate", "quality_tag",
                "hires", "tracks_count"}
    for a in albums:
        assert not (required - a.keys()), f"Missing keys: {required - a.keys()}"
    print(f"  [OK] {len(albums)} album(s) fetched")


def test_compare_artist_structure() -> None:
    result = compare_artist(
        local_albums={},
        qobuz_albums=[{
            "id": "test", "title": "Discovery", "year": "2001",
            "bits": 24, "sample_rate": 96.0, "quality_tag": "[24bit-96.0kHz]",
            "hires": True, "hires_streamable": True, "tracks_count": 14,
        }],
        artist_name=TEST_ARTIST,
    )
    assert all(k in result for k in ("upgrades_available", "missing_in_local", "up_to_date"))
    assert result["missing_in_local"][0]["album"] == "Discovery"
    print("  [OK] compare_artist structure correct")


if __name__ == "__main__":
    tests = [test_api_initializes, test_find_artist,
             test_fetch_discography, test_compare_artist_structure]
    passed = failed = 0
    print(f"\nRunning {len(tests)} Qobuz smoke test(s)...\n")
    for t in tests:
        try:
            t(); passed += 1
        except Exception as exc:
            print(f"  [FAIL] {t.__name__}: {exc}"); failed += 1
    print(f"\n{'─' * 40}\n  {passed} passed  |  {failed} failed\n")
    sys.exit(0 if failed == 0 else 1)

