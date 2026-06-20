# Note : la logique JS (sandboxFilter, sandboxToggleAll, récap suppression) n'est
# pas couverte par pytest (pas de jsdom/Playwright dans le projet) — vérification
# manuelle dans le navigateur. Ces tests couvrent uniquement le rendu Jinja.
from src.web.deps import templates


def _render(items, is_local=True):
    tmpl = templates.env.get_template("maintenance/_sandbox_section.html")
    return tmpl.render(
        sandbox_items=items,
        sandbox_count=len(items),
        sandbox_total_size="1.0 Go",
        is_local=is_local,
    )


def test_section_shows_category_badge_and_kept_indicator():
    items = [
        {
            "path": "/sb/rejets_doublons/Films/Heat (1995)/h.mkv",
            "name": "h.mkv",
            "size": "1.0 Go",
            "size_bytes": 1073741824,
            "modified": "25/05/2026",
            "original_path": "Films/Heat (1995)/h.mkv",
            "category": "rejet_doublon",
            "kept_version": "Films/Heat (1995)",
        },
        {
            "path": "/sb/orphans/Films/X (2000)/x.mkv",
            "name": "x.mkv",
            "size": "2.0 Go",
            "size_bytes": 2147483648,
            "modified": "25/05/2026",
            "original_path": "Films/X (2000)/x.mkv",
            "category": "orphelin",
            "kept_version": None,
        },
    ]
    html = _render(items)
    # Badges de catégorie
    assert "sandbox-badge-rejet_doublon" in html
    assert "Doublon rejeté" in html
    assert "sandbox-badge-orphelin" in html
    # Indicateurs version conservée
    assert "sandbox-kept-yes" in html
    assert "sandbox-kept-no" in html
    # data-attributs pour le filtre / récap
    assert 'data-category="rejet_doublon"' in html
    assert 'data-kept="yes"' in html
    assert 'data-kept="no"' in html
    # Barre de filtre
    assert "sandbox-filter" in html


def test_section_no_filter_when_empty():
    tmpl = templates.env.get_template("maintenance/_sandbox_section.html")
    html = tmpl.render(
        sandbox_items=[], sandbox_count=0, sandbox_total_size="0 o", is_local=True
    )
    assert "sandbox-filter" not in html
    assert "sandbox-empty-state" in html


def test_filter_shows_autre_button_when_uncategorized_items_present():
    # Fichiers déposés hors des 3 catégories (ex. migration → .sandbox/Series/…)
    # classés « autre » : un bouton de filtre « Autre » doit apparaître pour
    # qu'ils restent filtrables et sélectionnables.
    items = [{
        "path": "/sb/Series/TV/U-Z/Utopia (2020)/Saison 1/u.mkv", "name": "u.mkv",
        "size": "2.0 Go", "size_bytes": 2147483648, "modified": "25/05/2026",
        "original_path": "Series/TV/U-Z/Utopia (2020)/Saison 1/u.mkv",
        "category": "autre", "kept_version": None,
    }]
    html = _render(items)
    assert 'data-filter="autre"' in html
    assert "sandboxFilter(this, 'autre')" in html
    assert 'data-category="autre"' in html


def test_filter_hides_autre_button_when_no_uncategorized_items():
    # Aucun fichier « autre » : pas de bouton « Autre » (évite un filtre vide).
    items = [{
        "path": "/sb/orphans/Films/X (2000)/x.mkv", "name": "x.mkv",
        "size": "2.0 Go", "size_bytes": 2147483648, "modified": "25/05/2026",
        "original_path": "Films/X (2000)/x.mkv", "category": "orphelin",
        "kept_version": None,
    }]
    html = _render(items)
    assert 'data-filter="autre"' not in html


def test_select_kept_control_present_when_local():
    # Contrôle pour cocher d'un coup tous les fichiers « présente » (data-kept=yes).
    items = [{
        "path": "/sb/rejets_doublons/Films/Heat (1995)/h.mkv", "name": "h.mkv",
        "size": "1.0 Go", "size_bytes": 1073741824, "modified": "25/05/2026",
        "original_path": "Films/Heat (1995)/h.mkv", "category": "rejet_doublon",
        "kept_version": "Films/Heat (1995)",
    }]
    html = _render(items, is_local=True)
    assert 'id="sandbox-select-kept"' in html
    assert "sandboxToggleKept(this)" in html


def test_select_kept_control_absent_when_not_local():
    # En non-local, pas de cases à cocher → pas de contrôle de sélection.
    items = [{
        "path": "/sb/rejets_doublons/Films/Heat (1995)/h.mkv", "name": "h.mkv",
        "size": "1.0 Go", "size_bytes": 1073741824, "modified": "25/05/2026",
        "original_path": "Films/Heat (1995)/h.mkv", "category": "rejet_doublon",
        "kept_version": "Films/Heat (1995)",
    }]
    html = _render(items, is_local=False)
    assert "sandbox-select-kept" not in html


def test_section_renders_without_checkboxes_when_not_local():
    items = [{
        "path": "/sb/orphans/Films/X (2000)/x.mkv", "name": "x.mkv",
        "size": "2.0 Go", "size_bytes": 2147483648, "modified": "25/05/2026",
        "original_path": "Films/X (2000)/x.mkv", "category": "orphelin",
        "kept_version": None,
    }]
    html = _render(items, is_local=False)
    # Pas de cases à cocher en non-local, mais le badge et l'indicateur restent
    assert "sandbox-cb" not in html
    assert "sandbox-badge-orphelin" in html
