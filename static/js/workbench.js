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

    /* ======================================================================
       Per-User 68BL Hub Customization Engine (Zero-Login localStorage)
       ====================================================================== */
    var PREFS_STORAGE_KEY = 'wb_user_prefs_v1';
    var ALLOWED_THEMES = ['crimson', 'department', 'vivid', 'ocean', 'emerald', 'custom'];
    var ALLOWED_CANVAS = ['white', 'soft'];
    var ALLOWED_DENSITY = ['compact', 'standard', 'comfortable'];
    var ALLOWED_SCALE = ['normal', 'large'];
    var ALLOWED_SIDES = ['right', 'left'];
    var ALLOWED_HOME_VIEWS = ['today', 'weekly'];
    var HEX_RE = /^#[0-9A-Fa-f]{6}$/;

    var DEFAULT_PREFS = {
        theme: 'crimson',
        customHex: '#2563EB',
        canvas: 'white',
        density: 'standard',
        scale: 'normal',
        simplifiedView: false,
        scheduleDrawerSide: 'right',
        homeDefaultView: 'today',
        pinnedShortcuts: []
    };

    var _peekCache = null;
    var _prefsInitialized = false;

    function _sanitizeHex(val) {
        var s = String(val || '').trim();
        if (s && s.charAt(0) !== '#') s = '#' + s;
        return HEX_RE.test(s) ? s.toUpperCase() : DEFAULT_PREFS.customHex;
    }

    function _hexToRgb(hex) {
        var clean = _sanitizeHex(hex).slice(1);
        return {
            r: parseInt(clean.slice(0, 2), 16),
            g: parseInt(clean.slice(2, 4), 16),
            b: parseInt(clean.slice(4, 6), 16)
        };
    }

    function _darkenHex(hex, ratio) {
        var rgb = _hexToRgb(hex);
        var f = Math.max(0, Math.min(1, 1 - (ratio || 0.22)));
        var toH = function(n) {
            var h = Math.max(0, Math.min(255, Math.round(n * f))).toString(16);
            return h.length < 2 ? '0' + h : h;
        };
        return ('#' + toH(rgb.r) + toH(rgb.g) + toH(rgb.b)).toUpperCase();
    }

    function _contrastForHex(hex) {
        var rgb = _hexToRgb(hex);
        var lin = function(c) {
            var v = c / 255;
            return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
        };
        var lum = 0.2126 * lin(rgb.r) + 0.7152 * lin(rgb.g) + 0.0722 * lin(rgb.b);
        return lum > 0.44 ? '#0F172A' : '#FFFFFF';
    }

    function _normalizePrefs(raw) {
        var src = (raw && typeof raw === 'object') ? raw : {};
        var out = {
            theme: ALLOWED_THEMES.indexOf(src.theme) >= 0 ? src.theme : DEFAULT_PREFS.theme,
            customHex: _sanitizeHex(src.customHex),
            canvas: ALLOWED_CANVAS.indexOf(src.canvas) >= 0 ? src.canvas : DEFAULT_PREFS.canvas,
            density: ALLOWED_DENSITY.indexOf(src.density) >= 0 ? src.density : DEFAULT_PREFS.density,
            scale: ALLOWED_SCALE.indexOf(src.scale) >= 0 ? src.scale : DEFAULT_PREFS.scale,
            simplifiedView: src.simplifiedView === true || src.simplifiedView === 'true',
            scheduleDrawerSide: ALLOWED_SIDES.indexOf(src.scheduleDrawerSide) >= 0 ? src.scheduleDrawerSide : DEFAULT_PREFS.scheduleDrawerSide,
            homeDefaultView: ALLOWED_HOME_VIEWS.indexOf(src.homeDefaultView) >= 0 ? src.homeDefaultView : DEFAULT_PREFS.homeDefaultView,
            pinnedShortcuts: []
        };
        if (Array.isArray(src.pinnedShortcuts)) {
            var seen = {};
            for (var i = 0; i < src.pinnedShortcuts.length && out.pinnedShortcuts.length < 8; i++) {
                var k = String(src.pinnedShortcuts[i] || '').trim();
                if (k && !seen[k] && k.length <= 40) {
                    seen[k] = true;
                    out.pinnedShortcuts.push(k);
                }
            }
        }
        return out;
    }

    function _readPrefs() {
        try {
            var raw = localStorage.getItem(PREFS_STORAGE_KEY);
            if (!raw) return _normalizePrefs(DEFAULT_PREFS);
            return _normalizePrefs(JSON.parse(raw));
        } catch (_) {
            return _normalizePrefs(DEFAULT_PREFS);
        }
    }

    function _writePrefs(p) {
        try {
            localStorage.setItem(PREFS_STORAGE_KEY, JSON.stringify(p));
        } catch (_) {}
    }

    function _detectActivePage() {
        var navEl = document.querySelector('nav[data-wb-active-page]');
        if (navEl && navEl.dataset.wbActivePage) {
            return navEl.dataset.wbActivePage;
        }
        var path = (window.location.pathname || '/').toLowerCase();
        if (path === '/' || path === '') return 'home';
        if (path.indexOf('/schedule') === 0) return 'schedule';
        if (path.indexOf('/yellow_entry') === 0 || path.indexOf('/chemist/yellow_entry') === 0) return 'yellow_entry';
        if (path.indexOf('/approvals') === 0 || path.indexOf('/waste_acceptance') === 0) return 'approvals';
        if (path.indexOf('/stu/sampling') === 0) return 'stu_sampling';
        if (path.indexOf('/stu/audit_trail') === 0) return 'stu_audit_trail';
        if (path.indexOf('/stu') === 0) return 'stu_hub';
        if (path.indexOf('/compliance') === 0) return 'compliance';
        if (path.indexOf('/reports') === 0) return 'reports';
        if (path.indexOf('/safety') === 0) return 'safety';
        if (path.indexOf('/training') === 0 || path.indexOf('/videos') === 0) return 'training_videos';
        if (path.indexOf('/receiving') === 0 || path.indexOf('/departments/receiving') === 0) return 'receiving_log';
        if (path.indexOf('/chemist') === 0 || path.indexOf('/lab') === 0 || path.indexOf('/departments/lab') === 0) return 'chemist';
        if (path.indexOf('/admin') === 0 || path.indexOf('/backups') === 0) return 'admin';
        return 'home';
    }

    function _getCatalog() {
        if (Array.isArray(window.__WB_SHORTCUT_CATALOG) && window.__WB_SHORTCUT_CATALOG.length) {
            return window.__WB_SHORTCUT_CATALOG;
        }
        return [
            { key: 'home', label: 'Facility Overview', href: '/', pages: ['home'] },
            { key: 'schedule', label: 'Daily Schedule', href: '/schedule', pages: ['schedule'] },
            { key: 'yellow_entry', label: 'Yellow Entry', href: '/yellow_entry', pages: ['yellow_entry'] },
            { key: 'approvals', label: 'Waste Acceptance', href: '/approvals', pages: ['approvals'] },
            { key: 'master_profile', label: 'Master Profile', href: '/approvals?view=registry', pages: ['approvals'] },
            { key: 'stu_hub', label: 'STU & Drum Hub', href: '/stu/hub', pages: ['stu_hub'] },
            { key: 'reports', label: 'Daily Reports', href: '/reports', pages: ['reports'] },
            { key: 'training_videos', label: 'Training & Videos', href: '/training', pages: ['training_videos'] },
            { key: 'quick_peek', label: 'Schedule Peek', href: '#quick-peek', isPeek: true }
        ];
    }

    function _applyRootAttributes(p) {
        var html = document.documentElement;
        var activePage = _detectActivePage();
        html.dataset.wbPage = activePage;
        html.dataset.wbTheme = p.theme;
        html.dataset.wbCanvas = p.canvas;
        html.dataset.wbDensity = p.density;
        html.dataset.wbScale = p.scale;
        html.dataset.wbSimplified = p.simplifiedView ? 'true' : 'false';
        html.dataset.wbSchedSide = p.scheduleDrawerSide;

        if (p.theme === 'custom') {
            var hex = _sanitizeHex(p.customHex);
            var rgb = _hexToRgb(hex);
            var dark = _darkenHex(hex, 0.22);
            var contrast = _contrastForHex(hex);
            html.style.setProperty('--wb-accent', hex);
            html.style.setProperty('--wb-accent-dark', dark);
            html.style.setProperty('--wb-accent-rgb', rgb.r + ', ' + rgb.g + ', ' + rgb.b);
            html.style.setProperty('--wb-accent-contrast', contrast);
        } else {
            html.style.removeProperty('--wb-accent');
            html.style.removeProperty('--wb-accent-dark');
            html.style.removeProperty('--wb-accent-rgb');
            html.style.removeProperty('--wb-accent-contrast');
        }
    }

    function _isShortcutActive(item) {
        if (!item || item.isPeek) return false;
        var curPath = window.location.pathname || '/';
        var curSearch = window.location.search || '';
        var href = String(item.href || '');
        if (href.indexOf('?') >= 0) {
            var parts = href.split('?');
            if (curPath === parts[0]) {
                var targetParams = new URLSearchParams(parts[1]);
                var curParams = new URLSearchParams(curSearch);
                var allMatch = true;
                targetParams.forEach(function(v, k) {
                    if (curParams.get(k) !== v) allMatch = false;
                });
                return allMatch;
            }
            return false;
        }
        if (href === '/') return curPath === '/' || curPath === '';
        return curPath === href && !curSearch;
    }

    function _renderPinnedShortcutsBar(p) {
        var header = document.getElementById('topWorkbenchHeader');
        if (!header) return;
        var bar = document.getElementById('wbPinnedShortcutsBar');
        var catalog = _getCatalog();
        var byKey = {};
        catalog.forEach(function(c) { byKey[c.key] = c; });
        var items = [];
        p.pinnedShortcuts.forEach(function(k) {
            if (byKey[k]) items.push(byKey[k]);
        });

        if (!items.length && !p.simplifiedView) {
            if (bar) bar.classList.add('d-none');
            return;
        }

        if (!bar) {
            bar = document.createElement('nav');
            bar.id = 'wbPinnedShortcutsBar';
            bar.className = 'wb-shortcuts-bar d-print-none';
            bar.setAttribute('aria-label', 'Pinned personal shortcuts');
            header.insertAdjacentElement('afterend', bar);
        }
        bar.classList.remove('d-none');

        var pillsHtml = '';
        if (items.length) {
            pillsHtml += '<span class="wb-shortcuts-eyebrow">Pinned:</span>';
            items.forEach(function(item) {
                if (item.isPeek) {
                    pillsHtml += '<button type="button" class="wb-shortcut-pill is-peek" data-wb-action="open-peek">&#9889; ' + window.escapeHtml(item.label) + '</button>';
                } else {
                    var actCls = _isShortcutActive(item) ? ' active' : '';
                    pillsHtml += '<a href="' + window.escapeHtml(item.href) + '" class="wb-shortcut-pill' + actCls + '">' + window.escapeHtml(item.label) + '</a>';
                }
            });
        }

        var rightControlsHtml = '<div class="d-flex align-items-center gap-2 flex-nowrap">';
        if (p.simplifiedView) {
            rightControlsHtml += '<button type="button" id="wbSimplifiedIndicatorPill" class="wb-simplified-pill" data-wb-action="exit-simplified" title="Decluttered Mode is active — click to switch back to Full View">Decluttered &bull; Show Full</button>';
        }
        rightControlsHtml += '<button type="button" class="wb-shortcut-edit-btn" data-wb-action="edit-shortcuts">' + (items.length ? '+ Edit Shortcuts' : 'Display Settings') + '</button></div>';

        bar.innerHTML =
            '<div class="wb-shortcuts-list">' + pillsHtml + '</div>' +
            rightControlsHtml;

        var peekBtn = bar.querySelector('[data-wb-action="open-peek"]');
        if (peekBtn) peekBtn.addEventListener('click', function() { window.WorkbenchPrefs.openQuickPeek(); });
        var exitSimpBtn = bar.querySelector('[data-wb-action="exit-simplified"]');
        if (exitSimpBtn) exitSimpBtn.addEventListener('click', function() {
            window.WorkbenchPrefs.set({ simplifiedView: false });
            window.showWorkbenchToast('Switched back to Full View.', 'info', 2200);
        });
        var editBtn = bar.querySelector('[data-wb-action="edit-shortcuts"]');
        if (editBtn) editBtn.addEventListener('click', function() { window.WorkbenchPrefs.openCustomize(items.length ? 'shortcuts' : undefined); });
    }

    function _ensureBackdrop() {
        var bd = document.getElementById('wbOverlayBackdrop');
        if (!bd) {
            bd = document.createElement('div');
            bd.id = 'wbOverlayBackdrop';
            bd.className = 'wb-overlay-backdrop d-print-none';
            bd.addEventListener('click', function() { window.WorkbenchPrefs.closeOverlays(); });
            document.body.appendChild(bd);
        }
        return bd;
    }

    function _syncCustomizeUI(p) {
        var drawer = document.getElementById('wbCustomizeDrawer');
        if (!drawer) return;

        drawer.querySelectorAll('[data-wb-theme-opt]').forEach(function(btn) {
            btn.classList.toggle('active', btn.dataset.wbThemeOpt === p.theme);
        });
        var customRow = drawer.querySelector('#wbCustomHexRow');
        if (customRow) customRow.classList.toggle('active', p.theme === 'custom');
        var colorInput = drawer.querySelector('#wbCustomHexColor');
        if (colorInput && colorInput.value.toUpperCase() !== p.customHex) {
            colorInput.value = p.customHex;
        }
        var hexText = drawer.querySelector('#wbCustomHexText');
        if (hexText && document.activeElement !== hexText) {
            hexText.value = p.customHex;
        }

        var sidebarPinned = localStorage.getItem('schedule_sidebar_pinned') === 'true';
        drawer.querySelectorAll('[data-wb-seg]').forEach(function(btn) {
            var parts = btn.dataset.wbSeg.split(':');
            var key = parts[0];
            var val = parts[1];
            var cur = (key === 'sidebarPinned') ? String(sidebarPinned) : String(p[key]);
            btn.classList.toggle('active', cur === val);
        });

        // Shortcut picker + order chips
        var catalog = _getCatalog();
        var byKey = {};
        catalog.forEach(function(c) { byKey[c.key] = c; });
        var validPinned = p.pinnedShortcuts.filter(function(k) { return !!byKey[k]; });

        var badge = drawer.querySelector('#wbPinnedCountBadge');
        if (badge) badge.textContent = validPinned.length + ' / 8 pinned';

        var grid = drawer.querySelector('#wbShortcutPickerGrid');
        if (grid) {
            grid.innerHTML = catalog.map(function(item) {
                var chk = validPinned.indexOf(item.key) >= 0;
                var prefix = item.isPeek ? '&#9889; ' : '';
                return '<button type="button" class="wb-shortcut-opt' + (chk ? ' checked' : '') + '" data-wb-sc-toggle="' + window.escapeHtml(item.key) + '">' +
                    '<span class="text-truncate">' + prefix + window.escapeHtml(item.label) + '</span>' +
                    '<span class="mono-num" style="font-size:0.78rem;">' + (chk ? '&#10003;' : '+') + '</span>' +
                '</button>';
            }).join('');
            grid.querySelectorAll('[data-wb-sc-toggle]').forEach(function(btn) {
                btn.addEventListener('click', function() {
                    window.WorkbenchPrefs.toggleShortcut(btn.dataset.wbScToggle);
                });
            });
        }

        var orderWrap = drawer.querySelector('#wbPinnedOrderWrap');
        var orderChips = drawer.querySelector('#wbPinnedOrderChips');
        if (orderWrap && orderChips) {
            orderWrap.style.display = validPinned.length ? 'block' : 'none';
            orderChips.innerHTML = validPinned.map(function(k, idx) {
                var item = byKey[k];
                var prevBtn = idx > 0 ? '<button type="button" data-wb-sc-move="' + idx + ':-1" title="Move left">&lsaquo;</button>' : '';
                var nextBtn = idx < validPinned.length - 1 ? '<button type="button" data-wb-sc-move="' + idx + ':1" title="Move right">&rsaquo;</button>' : '';
                return '<span class="wb-order-chip">' + prevBtn + '<span>' + window.escapeHtml(item.label) + '</span>' + nextBtn + '</span>';
            }).join('');
            orderChips.querySelectorAll('[data-wb-sc-move]').forEach(function(btn) {
                btn.addEventListener('click', function() {
                    var parts = btn.dataset.wbScMove.split(':');
                    window.WorkbenchPrefs.moveShortcut(parseInt(parts[0], 10), parseInt(parts[1], 10));
                });
            });
        }
    }

    function _ensureCustomizeDrawer() {
        var drawer = document.getElementById('wbCustomizeDrawer');
        if (drawer) return drawer;

        drawer = document.createElement('aside');
        drawer.id = 'wbCustomizeDrawer';
        drawer.className = 'wb-slide-drawer wb-drawer-right d-print-none';
        drawer.setAttribute('aria-label', 'Customize 68BL Display');
        drawer.innerHTML =
            '<div class="wb-slide-drawer-hdr">' +
                '<div>' +
                    '<div style="font-weight:800;font-size:0.9rem;">Customize 68BL Display</div>' +
                    '<div style="font-size:0.7rem;color:#CBD5E1;">Saved automatically to your Windows browser profile</div>' +
                '</div>' +
                '<button type="button" class="btn-close btn-close-white" aria-label="Close" data-wb-close="1"></button>' +
            '</div>' +
            '<div class="wb-slide-drawer-body">' +
                '<div class="wb-cust-sec">' +
                    '<div class="wb-cust-sec-title"><span>1. Color Theme</span><span style="font-weight:600;text-transform:none;color:#64748B;">Live preview</span></div>' +
                    '<div class="wb-theme-grid">' +
                        '<button type="button" class="wb-theme-card" data-wb-theme-opt="crimson">' +
                            '<div class="wb-swatch-bar"><span style="flex:1;background:#970000;"></span><span style="flex:1;background:#F8FAFC;"></span></div>' +
                            '<div style="font-size:0.76rem;font-weight:800;color:#0F172A;">Clean Harbors Crimson</div>' +
                            '<div style="font-size:0.66rem;color:#64748B;">Facility default (Variant C1)</div>' +
                        '</button>' +
                        '<button type="button" class="wb-theme-card" data-wb-theme-opt="department">' +
                            '<div class="wb-swatch-bar"><span style="flex:1;background:#970000;"></span><span style="flex:1;background:#1D4ED8;"></span><span style="flex:1;background:#D97706;"></span><span style="flex:1;background:#7C3AED;"></span><span style="flex:1;background:#0F766E;"></span></div>' +
                            '<div style="font-size:0.76rem;font-weight:800;color:#0F172A;">Department Colors</div>' +
                            '<div style="font-size:0.66rem;color:#64748B;">Color-coded by portal</div>' +
                        '</button>' +
                        '<button type="button" class="wb-theme-card" data-wb-theme-opt="vivid">' +
                            '<div class="wb-swatch-bar"><span style="flex:1;background:linear-gradient(90deg,#1D4ED8,#D97706,#7C3AED,#0F766E);"></span></div>' +
                            '<div style="font-size:0.76rem;font-weight:800;color:#0F172A;">Vibrant Bold Banners</div>' +
                            '<div style="font-size:0.66rem;color:#64748B;">Filled colored top headers</div>' +
                        '</button>' +
                        '<button type="button" class="wb-theme-card" data-wb-theme-opt="ocean">' +
                            '<div class="wb-swatch-bar"><span style="flex:1;background:#1D4ED8;"></span><span style="flex:1;background:#DBEAFE;"></span></div>' +
                            '<div style="font-size:0.76rem;font-weight:800;color:#0F172A;">Cobalt Blue</div>' +
                            '<div style="font-size:0.66rem;color:#64748B;">Unified steel-blue accent</div>' +
                        '</button>' +
                        '<button type="button" class="wb-theme-card" data-wb-theme-opt="emerald" style="grid-column:span 2;">' +
                            '<div class="wb-swatch-bar"><span style="flex:1;background:#047857;"></span><span style="flex:1;background:#D1FAE5;"></span></div>' +
                            '<div style="font-size:0.76rem;font-weight:800;color:#0F172A;">Safety Emerald</div>' +
                            '<div style="font-size:0.66rem;color:#64748B;">Unified forest-green accent across all pages</div>' +
                        '</button>' +
                    '</div>' +
                    '<div id="wbCustomHexRow" class="wb-custom-hex-row">' +
                        '<div>' +
                            '<div style="font-size:0.75rem;font-weight:800;color:#0F172A;">Custom Hex Color</div>' +
                            '<div style="font-size:0.66rem;color:#64748B;">Pick any color (auto-contrast text)</div>' +
                        '</div>' +
                        '<div class="d-flex align-items-center gap-2">' +
                            '<input type="color" id="wbCustomHexColor" value="#2563EB" title="Choose custom theme color" style="width:34px;height:28px;border:1px solid #CBD5E1;border-radius:4px;padding:1px;background:#FFF;cursor:pointer;">' +
                            '<input type="text" id="wbCustomHexText" value="#2563EB" maxlength="7" aria-label="Custom Hex Code" class="form-control form-control-sm mono-num text-uppercase" style="width:82px;font-size:0.74rem;padding:2px 6px;">' +
                        '</div>' +
                    '</div>' +
                '</div>' +
                '<div class="wb-cust-sec" id="wbCustShortcutsSec">' +
                    '<div class="wb-cust-sec-title"><span>2. Pinned Header Shortcuts</span><span id="wbPinnedCountBadge" class="mono-num" style="color:var(--wb-accent);">0 / 8 pinned</span></div>' +
                    '<div style="font-size:0.71rem;color:#64748B;margin-bottom:8px;">Pin your go-to pages right under the top bar. Uncheck all to hide the shortcut bar.</div>' +
                    '<div id="wbShortcutPickerGrid" class="wb-shortcut-picker-grid"></div>' +
                    '<div id="wbPinnedOrderWrap" style="margin-top:8px;display:none;">' +
                        '<div style="font-size:0.66rem;font-weight:700;color:#64748B;text-transform:uppercase;margin-bottom:4px;">Bar Order (click &lsaquo; &rsaquo;):</div>' +
                        '<div id="wbPinnedOrderChips" class="d-flex flex-wrap gap-1"></div>' +
                    '</div>' +
                '</div>' +
                '<div class="wb-cust-sec">' +
                    '<div class="wb-cust-sec-title"><span>3. Schedule Drawer &amp; Layout</span></div>' +
                    '<div class="mb-2">' +
                        '<div style="font-size:0.73rem;font-weight:700;margin-bottom:4px;">Schedule Inbound Load &amp; Quick Peek Side</div>' +
                        '<div class="wb-seg-group">' +
                            '<button type="button" class="wb-seg-btn" data-wb-seg="scheduleDrawerSide:left">&larr; Left Side</button>' +
                            '<button type="button" class="wb-seg-btn" data-wb-seg="scheduleDrawerSide:right">Right Side &rarr; (Default)</button>' +
                        '</div>' +
                    '</div>' +
                    '<div class="mb-2">' +
                        '<div style="font-size:0.73rem;font-weight:700;margin-bottom:4px;">Navigation Sidebar</div>' +
                        '<div class="wb-seg-group">' +
                            '<button type="button" class="wb-seg-btn" data-wb-seg="sidebarPinned:true">Pinned Open</button>' +
                            '<button type="button" class="wb-seg-btn" data-wb-seg="sidebarPinned:false">Menu Button Only</button>' +
                        '</div>' +
                    '</div>' +
                    '<div>' +
                        '<div style="font-size:0.73rem;font-weight:700;margin-bottom:4px;">Home Page Default Schedule View</div>' +
                        '<div class="wb-seg-group">' +
                            '<button type="button" class="wb-seg-btn" data-wb-seg="homeDefaultView:today">Today</button>' +
                            '<button type="button" class="wb-seg-btn" data-wb-seg="homeDefaultView:weekly">Weekly Breakdown</button>' +
                        '</div>' +
                    '</div>' +
                '</div>' +
                '<div class="wb-cust-sec">' +
                    '<div class="wb-cust-sec-title"><span>4. View Mode, Readability &amp; Density</span></div>' +
                    '<div class="mb-2">' +
                        '<div style="font-size:0.73rem;font-weight:700;margin-bottom:4px;">Workspace View Mode</div>' +
                        '<div class="wb-seg-group">' +
                            '<button type="button" class="wb-seg-btn" data-wb-seg="simplifiedView:false">Full View (Default)</button>' +
                            '<button type="button" class="wb-seg-btn" data-wb-seg="simplifiedView:true">Decluttered View</button>' +
                        '</div>' +
                        '<div style="font-size:0.65rem;color:#64748B;margin-top:3px;">Hides secondary KPI strips &amp; low-priority columns (safety/LAS alerts &amp; printing stay full).</div>' +
                    '</div>' +
                    '<div class="mb-2">' +
                        '<div style="font-size:0.73rem;font-weight:700;margin-bottom:4px;">Page Background</div>' +
                        '<div class="wb-seg-group">' +
                            '<button type="button" class="wb-seg-btn" data-wb-seg="canvas:white">Crisp White</button>' +
                            '<button type="button" class="wb-seg-btn" data-wb-seg="canvas:soft">Soft Tinted Slate</button>' +
                        '</div>' +
                    '</div>' +
                    '<div class="mb-2">' +
                        '<div style="font-size:0.73rem;font-weight:700;margin-bottom:4px;">Table Row Density</div>' +
                        '<div class="wb-seg-group">' +
                            '<button type="button" class="wb-seg-btn" data-wb-seg="density:compact">Compact</button>' +
                            '<button type="button" class="wb-seg-btn" data-wb-seg="density:standard">Standard</button>' +
                            '<button type="button" class="wb-seg-btn" data-wb-seg="density:comfortable">Comfortable</button>' +
                        '</div>' +
                    '</div>' +
                    '<div>' +
                        '<div style="font-size:0.73rem;font-weight:700;margin-bottom:4px;">Text Size</div>' +
                        '<div class="wb-seg-group">' +
                            '<button type="button" class="wb-seg-btn" data-wb-seg="scale:normal">Normal (100%)</button>' +
                            '<button type="button" class="wb-seg-btn" data-wb-seg="scale:large">Large (108%)</button>' +
                        '</div>' +
                    '</div>' +
                '</div>' +
            '</div>' +
            '<div class="wb-slide-drawer-ftr">' +
                '<button type="button" class="btn btn-sm btn-outline-secondary fw-semibold" id="wbBtnResetPrefs">Reset to Facility Default</button>' +
                '<button type="button" class="btn btn-sm btn-crimson fw-bold px-3" data-wb-close="1">Done</button>' +
            '</div>';

        document.body.appendChild(drawer);

        drawer.querySelectorAll('[data-wb-close="1"]').forEach(function(b) {
            b.addEventListener('click', function() { window.WorkbenchPrefs.closeOverlays(); });
        });
        drawer.querySelectorAll('[data-wb-theme-opt]').forEach(function(btn) {
            btn.addEventListener('click', function() {
                window.WorkbenchPrefs.set({ theme: btn.dataset.wbThemeOpt });
            });
        });
        var colorInput = drawer.querySelector('#wbCustomHexColor');
        var hexText = drawer.querySelector('#wbCustomHexText');
        if (colorInput) {
            colorInput.addEventListener('input', function() {
                var h = _sanitizeHex(colorInput.value);
                if (hexText) hexText.value = h;
                window.WorkbenchPrefs.set({ theme: 'custom', customHex: h });
            });
        }
        if (hexText) {
            hexText.addEventListener('input', function() {
                var val = hexText.value.trim();
                if (val && val.charAt(0) !== '#') val = '#' + val;
                if (HEX_RE.test(val)) {
                    var h = val.toUpperCase();
                    if (colorInput) colorInput.value = h;
                    window.WorkbenchPrefs.set({ theme: 'custom', customHex: h });
                }
            });
        }
        drawer.querySelectorAll('[data-wb-seg]').forEach(function(btn) {
            btn.addEventListener('click', function() {
                var parts = btn.dataset.wbSeg.split(':');
                var key = parts[0];
                var val = parts[1];
                if (key === 'sidebarPinned') {
                    var shouldPin = val === 'true';
                    if (typeof window.toggleSidebarPin === 'function') {
                        window.toggleSidebarPin(shouldPin);
                    } else {
                        localStorage.setItem('schedule_sidebar_pinned', shouldPin ? 'true' : 'false');
                    }
                    _syncCustomizeUI(_readPrefs());
                } else if (key === 'simplifiedView') {
                    window.WorkbenchPrefs.set({ simplifiedView: val === 'true' });
                } else {
                    var patch = {};
                    patch[key] = val;
                    window.WorkbenchPrefs.set(patch);
                }
            });
        });
        var resetBtn = drawer.querySelector('#wbBtnResetPrefs');
        if (resetBtn) {
            resetBtn.addEventListener('click', function() {
                window.WorkbenchPrefs.reset();
                window.showWorkbenchToast('Display reset to Clean Harbors C1 default.', 'info', 2500);
            });
        }
        return drawer;
    }

    function _renderQuickPeekRows(rows, filterText) {
        var container = document.getElementById('wbQuickPeekRows');
        if (!container) return;
        var q = String(filterText || '').trim().toLowerCase();
        var filtered = (rows || []).filter(function(r) {
            if (!q) return true;
            return String(r.profile_number || '').toLowerCase().indexOf(q) >= 0 ||
                   String(r.generator || '').toLowerCase().indexOf(q) >= 0 ||
                   String(r.load_bucket || '').toLowerCase().indexOf(q) >= 0 ||
                   String(r.routing_code || '').toLowerCase().indexOf(q) >= 0;
        });
        if (!filtered.length) {
            container.innerHTML = '<div class="text-center text-muted py-4 small">No matching scheduled loads for today.</div>';
            return;
        }
        var unitMeta = {
            UNIT35: { lbl: 'UNIT 35', bg: '#1E293B', fg: '#FFFFFF' },
            UNIT31: { lbl: 'UNIT 31', bg: '#0284C7', fg: '#FFFFFF' },
            STU:    { lbl: 'STU PAD', bg: '#D97706', fg: '#FFFFFF' },
            DRUM:   { lbl: 'DRUMS',   bg: '#7C3AED', fg: '#FFFFFF' }
        };
        container.innerHTML = filtered.map(function(r) {
            var u = unitMeta[r.load_bucket] || unitMeta.UNIT35;
            var statusLbl = 'Scheduled';
            var statusBg = '#F1F5F9';
            var statusFg = '#475569';
            if (r.in_yard) {
                statusLbl = 'In Yard'; statusBg = '#FEF3C7'; statusFg = '#92400E';
            } else if (r.received_count >= r.load_count && r.load_count > 0) {
                statusLbl = 'Received'; statusBg = '#DCFCE7'; statusFg = '#166534';
            } else if (r.received_count > 0) {
                statusLbl = 'Partial'; statusBg = '#DBEAFE'; statusFg = '#1E40AF';
            }
            var lasBadge = r.is_las ? '<span class="badge ms-1" style="background:#FEF3C7;color:#92400E;border:1px solid #FCD34D;font-size:0.62rem;">LAS</span>' : '';
            var notesHtml = r.clean_notes ? '<div class="text-muted text-truncate mt-1" style="font-size:0.69rem;">' + window.escapeHtml(r.clean_notes) + '</div>' : '';
            return '<div class="wb-peek-row-card">' +
                '<div class="d-flex align-items-center justify-content-between gap-2">' +
                    '<div><span class="mono-num fw-bold" style="font-size:0.8rem;">' + window.escapeHtml(r.profile_number) + '</span>' + lasBadge + '</div>' +
                    '<span class="mono-num fw-bold" style="background:' + u.bg + ';color:' + u.fg + ';padding:2px 6px;border-radius:3px;font-size:0.64rem;">' + u.lbl + '</span>' +
                '</div>' +
                '<div class="text-truncate" style="font-size:0.76rem;color:#334155;margin:2px 0 4px;" title="' + window.escapeHtml(r.generator) + '">' + window.escapeHtml(r.generator) + '</div>' +
                '<div class="d-flex align-items-center justify-content-between">' +
                    '<span class="mono-num text-muted" style="font-size:0.71rem;">Loads: <strong class="text-dark">' + r.received_count + ' / ' + r.load_count + '</strong> &bull; ' + Number(r.est_total_tons || 0).toFixed(1) + ' t</span>' +
                    '<span class="fw-bold" style="background:' + statusBg + ';color:' + statusFg + ';padding:1px 7px;border-radius:999px;font-size:0.67rem;">' + statusLbl + '</span>' +
                '</div>' +
                notesHtml +
            '</div>';
        }).join('');
    }

    function _ensureQuickPeekDrawer() {
        var drawer = document.getElementById('wbQuickPeekDrawer');
        if (drawer) return drawer;
        drawer = document.createElement('aside');
        drawer.id = 'wbQuickPeekDrawer';
        drawer.className = 'wb-slide-drawer wb-drawer-right d-print-none';
        drawer.setAttribute('aria-label', "Today's Inbound Schedule Quick Peek");
        drawer.innerHTML =
            '<div class="wb-slide-drawer-hdr">' +
                '<div>' +
                    '<div style="font-weight:800;font-size:0.88rem;">Today\'s Schedule &mdash; Quick Peek</div>' +
                    '<div id="wbPeekDateLabel" style="font-size:0.69rem;color:#CBD5E1;">Loading live inbound schedule...</div>' +
                '</div>' +
                '<div class="d-flex align-items-center gap-1">' +
                    '<button type="button" class="btn btn-sm btn-outline-light py-0 px-2 fw-semibold" style="font-size:0.69rem;" id="wbPeekFlipBtn" title="Flip drawer between Left and Right">&#8644; Flip</button>' +
                    '<button type="button" class="btn btn-sm btn-outline-light py-0 px-2 fw-semibold" style="font-size:0.69rem;" id="wbPeekRefreshBtn" title="Refresh today\'s schedule">&#8635;</button>' +
                    '<button type="button" class="btn-close btn-close-white ms-1" aria-label="Close" data-wb-close="1"></button>' +
                '</div>' +
            '</div>' +
            '<div class="wb-peek-kpi-strip">' +
                '<div class="wb-peek-kpi-cell"><div class="kpi-label">Loads</div><div id="wbPeekKpiLoads" class="mono-num fw-bold" style="font-size:0.98rem;">--</div></div>' +
                '<div class="wb-peek-kpi-cell"><div class="kpi-label">U35 VOCs</div><div id="wbPeekKpiVoc" class="mono-num fw-bold" style="font-size:0.98rem;">--</div></div>' +
                '<div class="wb-peek-kpi-cell"><div class="kpi-label">Drums Recv</div><div id="wbPeekKpiDrums" class="mono-num fw-bold" style="font-size:0.98rem;">--</div></div>' +
            '</div>' +
            '<div class="wb-slide-drawer-body p-2">' +
                '<input type="search" id="wbQuickPeekFilter" class="form-control form-control-sm mb-2" placeholder="Filter by profile, generator, or unit...">' +
                '<div id="wbQuickPeekRows"><div class="text-center text-muted py-4 small">Loading...</div></div>' +
            '</div>' +
            '<div class="wb-slide-drawer-ftr">' +
                '<span class="text-muted" style="font-size:0.7rem;">Read-only live snapshot</span>' +
                '<a href="/schedule" class="btn btn-sm btn-crimson fw-bold text-decoration-none">Open Full Schedule &rarr;</a>' +
            '</div>';
        document.body.appendChild(drawer);

        drawer.querySelectorAll('[data-wb-close="1"]').forEach(function(b) {
            b.addEventListener('click', function() { window.WorkbenchPrefs.closeOverlays(); });
        });
        var flipBtn = drawer.querySelector('#wbPeekFlipBtn');
        if (flipBtn) flipBtn.addEventListener('click', function() { window.WorkbenchPrefs.toggleScheduleSide(); });
        var refreshBtn = drawer.querySelector('#wbPeekRefreshBtn');
        if (refreshBtn) refreshBtn.addEventListener('click', function() { _loadQuickPeekData(true); });
        var filterInput = drawer.querySelector('#wbQuickPeekFilter');
        if (filterInput) {
            filterInput.addEventListener('input', function() {
                _renderQuickPeekRows(_peekCache ? _peekCache.rows : [], filterInput.value);
            });
        }
        return drawer;
    }

    function _syncQuickPeekSide(p) {
        var drawer = document.getElementById('wbQuickPeekDrawer');
        if (!drawer) return;
        drawer.classList.toggle('wb-drawer-left', p.scheduleDrawerSide === 'left');
        drawer.classList.toggle('wb-drawer-right', p.scheduleDrawerSide !== 'left');
    }

    function _loadQuickPeekData(force) {
        var rowsEl = document.getElementById('wbQuickPeekRows');
        if (rowsEl && (!_peekCache || force)) {
            rowsEl.innerHTML = '<div class="text-center text-muted py-4 small">Fetching today\'s live schedule...</div>';
        }
        fetch('/api/quick-schedule')
            .then(function(r) { return r.json(); })
            .then(function(data) {
                if (!data || !data.success) throw new Error('Invalid quick-schedule response');
                _peekCache = data;
                var dLbl = document.getElementById('wbPeekDateLabel');
                if (dLbl) dLbl.textContent = (data.date_display || data.date || 'Today') + ' • ' + (data.rows || []).length + ' line items';
                var s = data.summary || {};
                var kLoads = document.getElementById('wbPeekKpiLoads');
                if (kLoads) kLoads.textContent = (s.recv_loads || 0) + ' / ' + (s.sched_loads || 0);
                var kVoc = document.getElementById('wbPeekKpiVoc');
                if (kVoc) kVoc.textContent = Number(s.u35_weighted_voc_ppm || 0).toFixed(1) + ' ppm';
                var kDrums = document.getElementById('wbPeekKpiDrums');
                if (kDrums) kDrums.textContent = String(s.drums_received_count || 0);
                var filterVal = (document.getElementById('wbQuickPeekFilter') || {}).value || '';
                _renderQuickPeekRows(data.rows || [], filterVal);
            })
            .catch(function() {
                if (rowsEl) rowsEl.innerHTML = '<div class="alert alert-warning py-2 px-3 small mb-0">Could not load today\'s schedule right now.</div>';
            });
    }

    function _dispatchChanged(p) {
        try {
            window.dispatchEvent(new CustomEvent('wb:prefs-changed', { detail: p }));
        } catch (_) {}
    }

    window.WorkbenchPrefs = {
        get: function() {
            return _readPrefs();
        },
        apply: function() {
            var p = _readPrefs();
            _applyRootAttributes(p);
            _renderPinnedShortcutsBar(p);
            _syncCustomizeUI(p);
            _syncQuickPeekSide(p);
            return p;
        },
        set: function(partial) {
            var cur = _readPrefs();
            var next = _normalizePrefs(Object.assign({}, cur, partial || {}));
            _writePrefs(next);
            _applyRootAttributes(next);
            _renderPinnedShortcutsBar(next);
            _syncCustomizeUI(next);
            _syncQuickPeekSide(next);
            _dispatchChanged(next);
            return next;
        },
        reset: function() {
            var next = _normalizePrefs(DEFAULT_PREFS);
            _writePrefs(next);
            _applyRootAttributes(next);
            _renderPinnedShortcutsBar(next);
            _syncCustomizeUI(next);
            _syncQuickPeekSide(next);
            _dispatchChanged(next);
            return next;
        },
        toggleScheduleSide: function() {
            var cur = _readPrefs();
            return this.set({ scheduleDrawerSide: cur.scheduleDrawerSide === 'left' ? 'right' : 'left' });
        },
        toggleShortcut: function(key) {
            var cur = _readPrefs();
            var list = cur.pinnedShortcuts.slice();
            var idx = list.indexOf(key);
            if (idx >= 0) {
                list.splice(idx, 1);
            } else if (list.length < 8) {
                list.push(key);
            } else {
                window.showWorkbenchToast('Up to 8 pinned header shortcuts are supported.', 'warning', 2400);
                return cur;
            }
            return this.set({ pinnedShortcuts: list });
        },
        moveShortcut: function(idx, delta) {
            var cur = _readPrefs();
            var list = cur.pinnedShortcuts.slice();
            var target = idx + delta;
            if (target < 0 || target >= list.length) return cur;
            var tmp = list[idx];
            list[idx] = list[target];
            list[target] = tmp;
            return this.set({ pinnedShortcuts: list });
        },
        openCustomize: function(focusSection) {
            this.closeOverlays();
            var p = _readPrefs();
            var drawer = _ensureCustomizeDrawer();
            _syncCustomizeUI(p);
            _ensureBackdrop().classList.add('show');
            drawer.classList.add('open');
            if (focusSection === 'shortcuts') {
                var sec = drawer.querySelector('#wbCustShortcutsSec');
                if (sec) sec.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
            }
        },
        openQuickPeek: function() {
            this.closeOverlays();
            var p = _readPrefs();
            var drawer = _ensureQuickPeekDrawer();
            _syncQuickPeekSide(p);
            _ensureBackdrop().classList.add('show');
            drawer.classList.add('open');
            _loadQuickPeekData(false);
        },
        closeOverlays: function() {
            var cust = document.getElementById('wbCustomizeDrawer');
            if (cust) cust.classList.remove('open');
            var peek = document.getElementById('wbQuickPeekDrawer');
            if (peek) peek.classList.remove('open');
            var bd = document.getElementById('wbOverlayBackdrop');
            if (bd) bd.classList.remove('show');
        },
        init: function() {
            var p = _readPrefs();
            _applyRootAttributes(p);
            if (!_prefsInitialized) {
                _prefsInitialized = true;
                document.addEventListener('keydown', function(e) {
                    if (e.key === 'Escape') {
                        window.WorkbenchPrefs.closeOverlays();
                    }
                });
                window.addEventListener('wb:sidebar-pin-changed', function() {
                    _syncCustomizeUI(_readPrefs());
                });
            }
            if (document.readyState === 'loading') {
                document.addEventListener('DOMContentLoaded', function() {
                    window.WorkbenchPrefs.apply();
                });
            } else {
                _renderPinnedShortcutsBar(p);
                _syncCustomizeUI(p);
                _syncQuickPeekSide(p);
            }
        }
    };

    // Apply immediately on script load to minimize flash
    _applyRootAttributes(_readPrefs());
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', function() {
            window.WorkbenchPrefs.init();
        });
    } else {
        window.WorkbenchPrefs.init();
    }

})(window);
