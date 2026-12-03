/* ==========================================================================
   Clean Harbors 68BL Industrial Workbench - Common Client Utilities
   ========================================================================== */

(function(window) {
    'use strict';

    /**
     * Escape untrusted text to safely render inside innerHTML or template literals.
     * Prevents DOM-based XSS when displaying user-entered notes, descriptions, or generator names.
     */
    window.escapeHtml = function(str) {
        if (str === null || str === undefined) return '';
        return String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    };

    /**
     * Safely format numbers with commas (e.g. 12500 -> "12,500").
     */
    window.formatNumber = function(val, defaultVal) {
        if (val === null || val === undefined || isNaN(val)) return defaultVal || '0';
        return Number(val).toLocaleString();
    };

    /**
     * Show a non-blocking top-right toast notification.
     * variant: 'success' | 'warning' | 'danger' | 'info'
     */
    window.showWorkbenchToast = function(message, variant, durationMs) {
        try {
            var palette = {
                success: { border: '#16A34A', title: 'Saved' },
                warning: { border: '#D97706', title: 'Notice' },
                danger:  { border: '#DC2626', title: 'Action Failed' },
                info:    { border: '#2563EB', title: 'Update' }
            };
            var cfg = palette[variant] || palette.info;
            var stack = document.getElementById('wbToastStack');
            if (!stack) {
                stack = document.createElement('div');
                stack.id = 'wbToastStack';
                stack.style.cssText = 'position:fixed;top:16px;right:16px;z-index:10940;display:flex;flex-direction:column;gap:8px;max-width:400px;pointer-events:none;';
                document.body.appendChild(stack);
            }
            var el = document.createElement('div');
            el.setAttribute('role', 'status');
            el.style.cssText = 'pointer-events:auto;background:#1E293B;color:#F8FAFC;border-left:4px solid ' + cfg.border + ';border-radius:6px;padding:10px 14px;box-shadow:0 10px 25px rgba(15,23,42,0.28);font-size:0.84rem;display:flex;align-items:flex-start;justify-content:space-between;gap:10px;';
            el.innerHTML =
                '<div style="line-height:1.35;">' + window.escapeHtml(message || '') + '</div>' +
                '<button type="button" aria-label="Close" style="background:none;border:none;color:#94A3B8;font-size:1.1rem;line-height:1;cursor:pointer;" onclick="this.parentElement.remove();">&times;</button>';
            stack.appendChild(el);
            window.setTimeout(function() {
                if (el && el.parentNode) el.remove();
            }, durationMs || 4500);
        } catch (_) {}
    };

    /**
     * Wrap an async button action with disabled state + inline Bootstrap spinner to prevent double submits.
     */
    window.withButtonSpinner = async function(btn, asyncFn, loadingText) {
        if (!btn || btn.dataset.wbBusy === '1') return;
        btn.dataset.wbBusy = '1';
        var origHtml = btn.innerHTML;
        var origDisabled = btn.disabled;
        btn.disabled = true;
        btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>' + window.escapeHtml(loadingText || 'Working...');
        try {
            return await asyncFn();
        } finally {
            btn.disabled = origDisabled;
            btn.innerHTML = origHtml;
            delete btn.dataset.wbBusy;
        }
    };

    /**
     * Attach a lightweight beforeunload unsaved-changes warning to one or more forms.
     * Automatically clears when the form is legitimately submitted or reset.
     */
    window.attachUnsavedChangesGuard = function(target, options) {
        try {
            var opts = options || {};
            var formEl = (typeof target === 'string') ? document.querySelector(target) : target;
            if (!formEl || formEl.dataset.wbDirtyGuardAttached === '1') return null;
            formEl.dataset.wbDirtyGuardAttached = '1';

            var isDirty = false;
            var markDirty = function(e) {
                if (!e || !e.target) return;
                var tag = (e.target.tagName || '').toUpperCase();
                if (tag !== 'INPUT' && tag !== 'SELECT' && tag !== 'TEXTAREA') return;
                if (e.target.type === 'hidden' || e.target.readOnly || e.target.dataset.ignoreDirty === '1') return;
                isDirty = true;
            };
            var clearDirty = function() { isDirty = false; };

            formEl.addEventListener('input', markDirty);
            formEl.addEventListener('change', markDirty);
            formEl.addEventListener('submit', clearDirty);
            formEl.addEventListener('reset', clearDirty);

            window.addEventListener('beforeunload', function(e) {
                if (!isDirty) return;
                if (typeof opts.shouldWarn === 'function' && !opts.shouldWarn()) return;
                e.preventDefault();
                e.returnValue = '';
            });

            return {
                isDirty: function() { return isDirty; },
                markDirty: function() { isDirty = true; },
                clear: clearDirty
            };
        } catch (_) {
            return null;
        }
    };

    /**
     * Show a non-blocking banner when an Admin-protected action returns HTTP 401.
     */
    window.showAdminAuthBanner = function(message, loginUrl) {
        try {
            var existing = document.getElementById('wbAdminAuthToast');
            if (existing) existing.remove();
            var nextParam = encodeURIComponent(window.location.pathname + window.location.search);
            var targetHref = (loginUrl || '/admin/login') + '?next=' + nextParam;
            var el = document.createElement('div');
            el.id = 'wbAdminAuthToast';
            el.setAttribute('role', 'alert');
            el.style.cssText = 'position:fixed;top:16px;right:16px;z-index:10950;max-width:420px;background:#1E293B;color:#F8FAFC;border-left:4px solid #DC2626;border-radius:6px;padding:12px 14px;box-shadow:0 10px 25px rgba(15,23,42,0.28);font-size:0.84rem;';
            el.innerHTML =
                '<div style="display:flex;align-items:flex-start;justify-content:space-between;gap:10px;">' +
                    '<div>' +
                        '<div style="font-weight:700;margin-bottom:4px;">Admin Unlock Required</div>' +
                        '<div style="color:#CBD5E1;margin-bottom:8px;">' + window.escapeHtml(message || 'Admin authentication is required for this action.') + '</div>' +
                        '<a href="' + window.escapeHtml(targetHref) + '" style="display:inline-block;background:#970000;color:#FFFFFF;text-decoration:none;font-weight:700;padding:4px 10px;border-radius:4px;font-size:0.78rem;">Sign In to Admin Portal</a>' +
                    '</div>' +
                    '<button type="button" aria-label="Close" style="background:none;border:none;color:#94A3B8;font-size:1.1rem;line-height:1;cursor:pointer;" onclick="this.closest(\'#wbAdminAuthToast\').remove();">&times;</button>' +
                '</div>';
            document.body.appendChild(el);
            window.setTimeout(function() {
                if (el && el.parentNode) el.remove();
            }, 9000);
        } catch (_) {}
    };

    // Passively surface Admin Unlock prompt if any fetch() receives a 401 with login_url
    if (typeof window.fetch === 'function' && !window.__wbFetchWrapped) {
        window.__wbFetchWrapped = true;
        var origFetch = window.fetch.bind(window);
        window.fetch = function() {
            return origFetch.apply(null, arguments).then(function(resp) {
                if (resp && resp.status === 401) {
                    try {
                        resp.clone().json().then(function(payload) {
                            if (payload && payload.login_url) {
                                window.showAdminAuthBanner(payload.error || payload.message, payload.login_url);
                            }
                        }).catch(function() {});
                    } catch (_) {}
                }
                return resp;
            });
        };
    }

})(window);
