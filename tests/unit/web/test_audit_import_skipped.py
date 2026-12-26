"""Audit M6 : un fichier écarté du lot est expliqué, sans rafraîchissement infini."""

from test_import_change import _validated
from test_import_item import _cand


def test_fichier_ecarte_affiche_son_motif(make_client):
    entry = _validated("v1", "Serie.S01E01.mkv", _cand("9", "Série", 2020))
    client, _, _ = make_client([entry])
    client.app.state.transfer_batch_skipped = {"v1": "sa série n'existe pas sur TVDB"}
    html = client.get("/import/overview").text
    assert "every 1s" not in html
    assert "Écartés du rangement" in html
    assert "existe pas sur TVDB" in html
    assert "/import/item/v1/change" in html


def test_lot_perime_se_rafraichit_encore(make_client):
    entry = _validated("v1", "Serie.S01E01.mkv", _cand("9", "Série", 2020))
    client, _, _ = make_client([entry])
    client.app.state.transfer_batch_stale = True
    assert "every 1s" in client.get("/import/overview").text
