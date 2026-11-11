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

})(window);
