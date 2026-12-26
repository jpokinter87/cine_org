/**
 * Modale de confirmation / d'information aux couleurs de CinéOrg.
 *
 * - Remplace la confirmation native de HTMX (hx-confirm) sur toutes les pages.
 *   Réglages optionnels sur l'élément déclencheur :
 *     data-confirm-title  titre de la modale (défaut : « Confirmer ? »)
 *     data-confirm-ok     libellé du bouton de validation (défaut : « Confirmer »)
 *     data-confirm-tone   danger (défaut) | delete | primary
 * - Expose window.cineorgAlert(message, titre) à la place de la boîte native.
 */
(function () {
    var SVG_OPEN =
        '<svg width="24" height="24" viewBox="0 0 24 24" fill="none" ' +
        'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">';
    var ICONS = {
        delete: SVG_OPEN + '<polyline points="3 6 5 6 21 6"/>' +
            '<path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 ' +
            '2-2h4a2 2 0 0 1 2 2v2"/><line x1="10" y1="11" x2="10" y2="17"/>' +
            '<line x1="14" y1="11" x2="14" y2="17"/></svg>',
        danger: SVG_OPEN + '<line x1="18" y1="6" x2="6" y2="18"/>' +
            '<line x1="6" y1="6" x2="18" y2="18"/></svg>',
        primary: SVG_OPEN + '<polyline points="20 6 9 17 4 12"/></svg>',
        info: SVG_OPEN + '<circle cx="12" cy="12" r="10"/>' +
            '<line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>'
    };

    var onOk = null;

    function ensureOverlay() {
        var ov = document.getElementById('confirm-dialog-overlay');
        if (ov) return ov;
        ov = document.createElement('div');
        ov.id = 'confirm-dialog-overlay';
        ov.className = 'delete-overlay';
        ov.innerHTML =
            '<div class="delete-dialog confirm-dialog" role="dialog" aria-modal="true" ' +
            'aria-labelledby="confirm-dialog-title">' +
            '<div class="delete-dialog-icon" id="confirm-dialog-icon"></div>' +
            '<h3 class="delete-dialog-title" id="confirm-dialog-title"></h3>' +
            '<p class="delete-dialog-text" id="confirm-dialog-text"></p>' +
            '<div class="delete-dialog-actions">' +
            '<button type="button" class="reject-dialog-cancel" id="confirm-dialog-cancel">Annuler</button>' +
            '<button type="button" id="confirm-dialog-ok"></button>' +
            '</div></div>';
        document.body.appendChild(ov);
        ov.addEventListener('click', function (e) {
            if (e.target === ov) hide();
        });
        document.getElementById('confirm-dialog-cancel').addEventListener('click', hide);
        document.getElementById('confirm-dialog-ok').addEventListener('click', function () {
            var cb = onOk;
            hide();
            if (cb) cb();
        });
        return ov;
    }

    function hide() {
        var ov = document.getElementById('confirm-dialog-overlay');
        if (ov) ov.classList.remove('active');
        onOk = null;
    }

    function show(opts) {
        var ov = ensureOverlay();
        var tone = ICONS[opts.tone] ? opts.tone : 'danger';
        var dialog = ov.querySelector('.confirm-dialog');
        dialog.classList.toggle('confirm-dialog--primary', tone === 'primary' || tone === 'info');
        document.getElementById('confirm-dialog-icon').innerHTML = ICONS[tone];
        document.getElementById('confirm-dialog-title').textContent = opts.title;
        document.getElementById('confirm-dialog-text').textContent = opts.text;
        var ok = document.getElementById('confirm-dialog-ok');
        ok.textContent = opts.ok;
        ok.className = (tone === 'primary' || tone === 'info')
            ? 'action-btn action-primary confirm-dialog-ok'
            : 'reject-dialog-confirm';
        document.getElementById('confirm-dialog-cancel').hidden = !!opts.alertOnly;
        onOk = opts.onOk || null;
        ov.classList.add('active');
        ok.focus();
    }

    document.body.addEventListener('htmx:confirm', function (evt) {
        var question = evt.detail.question;
        if (!question) return; // Pas de hx-confirm : comportement HTMX normal.

        evt.preventDefault(); // Empêche le confirm() natif.
        var elt = evt.detail.elt;
        var detail = evt.detail;
        show({
            title: elt.getAttribute('data-confirm-title') || 'Confirmer ?',
            text: question,
            ok: elt.getAttribute('data-confirm-ok') || 'Confirmer',
            tone: elt.getAttribute('data-confirm-tone'),
            onOk: function () { detail.issueRequest(true); } // Relance sans re-confirmation.
        });
    });

    window.cineorgAlert = function (message, title) {
        show({ title: title || 'Information', text: message, ok: 'OK', tone: 'info', alertOnly: true });
    };

    document.addEventListener('keydown', function (e) {
        if (e.key === 'Escape') hide();
    });
})();
