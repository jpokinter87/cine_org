// Fusion de deux fiches séries — greffé sur le mode sélection de delete.js
(function () {
    'use strict';

    // Lit la sélection courante depuis le sessionStorage de delete.js
    function selectedSeries() {
        try {
            var raw = sessionStorage.getItem('cineorg_delete_selection');
            if (!raw) return [];
            var state = JSON.parse(raw);
            var items = state.items || {};
            return Object.keys(items)
                .map(function (k) { return items[k]; })
                .filter(function (it) { return it.type === 'series'; });
        } catch (e) { return []; }
    }

    // Affiche le bouton « Fusionner » seulement si exactement 2 séries cochées
    function refreshButton() {
        var btn = document.getElementById('merge-confirm-btn');
        if (!btn) return;
        btn.style.display = selectedSeries().length >= 2 ? '' : 'none';
    }

    // explicit=true → respecte l'ordre demandé (pas de re-tri par date côté serveur)
    function openOverlay(ids, keep) {
        var params = new URLSearchParams();
        ids.forEach(function (id) { params.append('ids', id); });
        if (keep) { params.append('keep', keep); }
        var url = '/library/merge/overlay?' + params.toString();
        fetch(url)
            .then(function (r) { return r.text(); })
            .then(function (html) {
                document.getElementById('merge-overlay-container').innerHTML = html;
                bindRadioReload();
            });
    }

    // Inverser le sens (changer le récipiendaire) recharge l'aperçu
    function bindRadioReload() {
        var form = document.getElementById('merge-form');
        if (!form) return;
        form.querySelectorAll('input[name="keep"]').forEach(function (radio) {
            radio.addEventListener('change', function () {
                openOverlay(formIds(form), parseInt(this.value, 10));
            });
        });
    }

    function formIds(form) {
        return form.dataset.ids.split(',').map(function (id) { return parseInt(id, 10); });
    }

    window.CineMerge = {
        close: function () {
            var c = document.getElementById('merge-overlay-container');
            if (c) c.innerHTML = '';
        },
        apply: function () {
            var form = document.getElementById('merge-form');
            var keep = parseInt(form.querySelector('input[name="keep"]:checked').value, 10);
            var body = new URLSearchParams();
            formIds(form).forEach(function (id) {
                if (id !== keep) { body.append('absorbed_id', id); }
            });

            // État de chargement : la fusion peut être longue (régénération des
            // symlinks). On désactive les boutons et on affiche un indicateur.
            var applyBtn = document.querySelector('.merge-apply');
            var cancelBtn = document.querySelector('.merge-cancel');
            if (applyBtn) {
                applyBtn.disabled = true;
                applyBtn.classList.add('is-loading');
                applyBtn.innerHTML =
                    '<span class="merge-spinner"></span> Fusion en cours…';
            }
            if (cancelBtn) { cancelBtn.disabled = true; }

            function restoreButtons() {
                if (applyBtn) {
                    applyBtn.disabled = false;
                    applyBtn.classList.remove('is-loading');
                    applyBtn.textContent = 'Fusionner ▶';
                }
                if (cancelBtn) { cancelBtn.disabled = false; }
            }

            fetch('/library/series/' + keep + '/merge', { method: 'POST', body: body })
                .then(function (res) {
                    if (!res.ok) {
                        // 403 (machine non maître), 400 (fiche supprimée entre-temps), 500…
                        return res.json().then(function (d) {
                            cineorgAlert(d.error || 'Échec de la fusion.', 'Fusion impossible');
                            throw new Error('merge-failed');
                        });
                    }
                    // Les fiches absorbées n'existent plus : la sélection
                    // mémorisée est périmée et ne doit pas être restaurée.
                    sessionStorage.removeItem('cineorg_delete_selection');
                    var redirect = res.headers.get('HX-Redirect');
                    if (redirect) {
                        // Succès : on garde l'indicateur jusqu'à la redirection.
                        if (applyBtn) { applyBtn.innerHTML = '<span class="merge-spinner"></span> Redirection…'; }
                        window.location.href = redirect;
                    }
                    return res.json();
                })
                .catch(function () {
                    // Échec : feedback déjà affiché via cineorgAlert, on réactive l'UI.
                    restoreButtons();
                });
        }
    };

    // Clic sur le bouton « Fusionner » (aucun stopPropagation en amont ici).
    document.addEventListener('click', function (e) {
        if (e.target.closest && e.target.closest('#merge-confirm-btn')) {
            var series = selectedSeries();
            if (series.length >= 2) {
                openOverlay(series.map(function (it) { return it.id; }));
            }
        }
    });

    // Rafraîchir la visibilité du bouton après chaque clic. En phase CAPTURE :
    // delete.js appelle e.stopPropagation() sur les cases à cocher, ce qui
    // empêcherait un écouteur en phase de bulle de voir l'événement. Le
    // setTimeout lit l'état une fois que delete.js l'a écrit dans sessionStorage.
    document.addEventListener('click', function () {
        setTimeout(refreshButton, 0);
    }, true);

    document.addEventListener('DOMContentLoaded', refreshButton);
    window.addEventListener('pageshow', refreshButton);
    document.body.addEventListener('htmx:afterSwap', function () {
        setTimeout(refreshButton, 0);
    });
})();
