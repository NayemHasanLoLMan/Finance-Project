document.addEventListener('DOMContentLoaded', () => {
    // -----------------------------------------------------------------
    // State
    // -----------------------------------------------------------------
    let adviceRecords = [];
    let registryEntries = [];
    const expandedRecordKeys = new Set();
    let seenRecordKeys = new Set();
    let newlyAddedKeys = new Set();
    let initialLoadDone = false;

    let recordsEtag = null;
    let statsEtag = null;
    let registryEtag = null;
    let recordsRequestActive = false;
    let registryRequestActive = false;

    let filterType = 'ALL';
    let filterCheck = 'ALL';
    let filterMonth = 'ALL';
    let filterLogStatus = 'ALL';
    let sortField = 'advice_date';
    let sortDir = 'desc';

    let lastSyncIso = null;
    let dismissedError = null;
    let pollDelayMs = 3000;
    let pollTimerId = null;
    let stagedFiles = [];

    // -----------------------------------------------------------------
    // DOM References
    // -----------------------------------------------------------------
    const tabButtons = Array.from(document.querySelectorAll('.tab-btn'));
    const tabPanes = Array.from(document.querySelectorAll('.tab-pane'));
    const statusIndicator = document.getElementById('system-status');
    const statusLabel = document.getElementById('status-label');
    const btnDownloadExcel = document.getElementById('btn-download-excel');
    const btnToggleUpload = document.getElementById('btn-toggle-upload');
    const uploadPanel = document.getElementById('upload-panel');
    const btnCloseUpload = document.getElementById('btn-close-upload');
    const fileInputSingle = document.getElementById('file-input-single');
    const fileInputBulk = document.getElementById('file-input-bulk');
    const btnPickSingle = document.getElementById('btn-pick-single');
    const btnPickBulk = document.getElementById('btn-pick-bulk');
    const pdfDropzone = document.getElementById('pdf-dropzone');
    const stagedFilesWrap = document.getElementById('staged-files-wrap');
    const stagedFilesSummary = document.getElementById('staged-files-summary');
    const stagedFilesList = document.getElementById('staged-files-list');
    const btnClearStaged = document.getElementById('btn-clear-staged');
    const btnSubmitUpload = document.getElementById('btn-submit-upload');
    const uploadResult = document.getElementById('upload-result');

    const errorBanner = document.getElementById('error-banner');
    const errorBannerMessage = document.getElementById('error-banner-message');
    const errorBannerClose = document.getElementById('error-banner-close');
    const staleNotice = document.getElementById('stale-notice');

    const kpiCardReceived = document.getElementById('kpi-card-received');
    const kpiCardExtracted = document.getElementById('kpi-card-extracted');
    const kpiCardVerified = document.getElementById('kpi-card-verified');
    const kpiCardReview = document.getElementById('kpi-card-review');
    const kpiTotalRecords = document.getElementById('kpi-total-records');
    const kpiTotalReceived = document.getElementById('kpi-total-received');
    const kpiVerified = document.getElementById('kpi-verified');
    const kpiNeedsReview = document.getElementById('kpi-needs-review');

    const tabRecordsCount = document.getElementById('tab-records-count');
    const tabFailedCount = document.getElementById('tab-failed-count');

    const monthFilter = document.getElementById('month-filter');
    const recordSearch = document.getElementById('record-search');
    const recordSearchClear = document.getElementById('record-search-clear');
    const typeFilterPills = document.querySelectorAll('#type-filter-pills .filter-pill');
    const checkFilterPills = document.querySelectorAll('#check-filter-pills .filter-pill');
    const btnResetFilters = document.getElementById('btn-reset-filters');

    const totalsBdt = document.getElementById('totals-bdt');
    const totalsUsd = document.getElementById('totals-usd');
    const totalsBreakdown = document.getElementById('totals-breakdown');

    const sortButtons = document.querySelectorAll('.sort-btn');
    const recordsTbody = document.getElementById('records-tbody');
    const recordsSummaryCount = document.getElementById('records-summary-count');

    const logStatusPills = document.querySelectorAll('#log-status-pills .filter-pill');
    const logFailedCount = document.getElementById('log-failed-count');
    const registryTbody = document.getElementById('registry-tbody');
    const registrySummaryCount = document.getElementById('registry-summary-count');

    // -----------------------------------------------------------------
    // Formatting Helpers
    // -----------------------------------------------------------------
    const MONTHS_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

    function escapeHtml(value) {
        return String(value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function formatBytes(bytes) {
        if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
        const units = ['B', 'KB', 'MB', 'GB'];
        const idx = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
        return `${(bytes / (1024 ** idx)).toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
    }

    function formatCurrency(value) {
        const number = Number(value);
        return Number.isFinite(number)
            ? number.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
            : '-';
    }

    function formatDisplayDate(value) {
        if (!value) return '-';
        const str = String(value).trim();
        const isoMatch = /^(\d{4})-(\d{2})-(\d{2})/.exec(str);
        if (isoMatch) {
            const year = isoMatch[1];
            const monthIdx = parseInt(isoMatch[2], 10) - 1;
            const day = isoMatch[3];
            if (monthIdx >= 0 && monthIdx < 12) {
                return `${day} ${MONTHS_SHORT[monthIdx]} ${year}`;
            }
        }
        return str;
    }

    function formatRelativeTime(isoString) {
        if (!isoString) return '';
        const parsed = new Date(isoString);
        if (Number.isNaN(parsed.getTime())) return '';
        const diffSec = Math.max(0, Math.floor((Date.now() - parsed.getTime()) / 1000));
        if (diffSec < 5) return 'just now';
        if (diffSec < 60) return `${diffSec}s ago`;
        const diffMin = Math.floor(diffSec / 60);
        if (diffMin < 60) return `${diffMin}m ago`;
        const diffHr = Math.floor(diffMin / 60);
        if (diffHr < 24) return `${diffHr}h ago`;
        const diffDays = Math.floor(diffHr / 24);
        return `${diffDays}d ago`;
    }

    const STANDARD_CHARGE_NAMES = [
        'LC opening commission',
        'LC amendment commission',
        'Acceptance commission',
        'SWIFT Charge',
        'Shipping guarantee charge',
        'Stationery charge',
        'IMP charge',
        'Stamp duty',
        'Contract registration fee',
        'Certificate charge',
        'Export bill commission',
        'AIT',
        'Central fund for RMG',
        'Postage charge',
    ];
    const CURRENCY_FIELD_SET = new Set([...STANDARD_CHARGE_NAMES, 'Total Debited']);

    function formatCell(header, value) {
        if (value === null || value === undefined || value === '') return '-';
        if (header.includes('Date')) return formatDisplayDate(value);
        if (typeof value === 'number' && (header.includes('(USD') || header.includes('(BDT)') || CURRENCY_FIELD_SET.has(header))) {
            return formatCurrency(value);
        }
        if (typeof value === 'number' && header === 'Conversion Rate') return value.toFixed(2);
        return String(value);
    }

    function getRecordKey(record) {
        const values = record.values || {};
        return JSON.stringify([
            record.advice_type || '',
            record.reference || values['LC Number'] || values['IWLC Number'] || '',
            record.advice_date || values['Bank Deduction Date'] || '',
            record.unit_name || values['Unit Name'] || '',
            record.vendor_name || values['Vendor Name'] || ''
        ]);
    }

    // -----------------------------------------------------------------
    // Status Pill & Error Banner
    // -----------------------------------------------------------------
    function updateSyncLabel() {
        if (!statusLabel || !statusIndicator) return;
        if (statusIndicator.classList.contains('pipeline-error')) return;
        if (!lastSyncIso) {
            statusLabel.textContent = 'Starting pipeline...';
            return;
        }
        const rel = formatRelativeTime(lastSyncIso);
        statusLabel.textContent = rel === 'just now' ? 'Synced just now' : `Synced ${rel}`;
    }

    function showErrorBanner(message) {
        if (!errorBanner || !errorBannerMessage) return;
        if (dismissedError === message) return;
        errorBannerMessage.textContent = message;
        errorBanner.hidden = false;
    }

    function hideErrorBanner() {
        if (!errorBanner) return;
        errorBanner.hidden = true;
    }

    if (errorBannerClose) {
        errorBannerClose.addEventListener('click', () => {
            dismissedError = errorBannerMessage ? errorBannerMessage.textContent : null;
            hideErrorBanner();
        });
    }

    setInterval(updateSyncLabel, 1000);

    // -----------------------------------------------------------------
    // Tab Switching (WAI-ARIA)
    // -----------------------------------------------------------------
    function activateTab(targetId, focusTab = false) {
        tabButtons.forEach(btn => {
            const isSelected = btn.getAttribute('data-tab') === targetId;
            btn.classList.toggle('active', isSelected);
            btn.setAttribute('aria-selected', String(isSelected));
            btn.setAttribute('tabindex', isSelected ? '0' : '-1');
            if (isSelected && focusTab) btn.focus();
        });
        tabPanes.forEach(pane => {
            const isActive = pane.id === targetId;
            pane.classList.toggle('active', isActive);
            pane.hidden = !isActive;
        });
        if (targetId === 'tab-registry') {
            loadRegistry();
        }
    }

    tabButtons.forEach((button, idx) => {
        button.addEventListener('click', () => activateTab(button.getAttribute('data-tab')));
        button.addEventListener('keydown', event => {
            let nextIdx = null;
            if (event.key === 'ArrowRight') nextIdx = (idx + 1) % tabButtons.length;
            else if (event.key === 'ArrowLeft') nextIdx = (idx - 1 + tabButtons.length) % tabButtons.length;
            else if (event.key === 'Home') nextIdx = 0;
            else if (event.key === 'End') nextIdx = tabButtons.length - 1;
            if (nextIdx !== null) {
                event.preventDefault();
                activateTab(tabButtons[nextIdx].getAttribute('data-tab'), true);
            }
        });
    });

    // -----------------------------------------------------------------
    // Filters, KPIs & Sorting
    // -----------------------------------------------------------------
    function syncFilterControls() {
        typeFilterPills.forEach(pill => {
            pill.classList.toggle('active', pill.dataset.type === filterType);
        });
        checkFilterPills.forEach(pill => {
            pill.classList.toggle('active', pill.dataset.check === filterCheck);
        });
        if (kpiCardExtracted) {
            kpiCardExtracted.classList.toggle('is-active', filterType === 'ALL' && filterCheck === 'ALL');
        }
        if (kpiCardVerified) {
            kpiCardVerified.classList.toggle('is-active', filterCheck === 'PASS');
        }
        if (kpiCardReview) {
            kpiCardReview.classList.toggle('is-active', filterCheck === 'NEEDS_REVIEW' || filterCheck === 'REVIEW' || filterCheck === 'FAIL');
        }
        const query = (recordSearch ? recordSearch.value : '').trim();
        const hasFilters = filterType !== 'ALL' || filterCheck !== 'ALL' || filterMonth !== 'ALL' || query.length > 0;
        if (btnResetFilters) btnResetFilters.hidden = !hasFilters;
        if (recordSearchClear) recordSearchClear.hidden = query.length === 0;
    }

    function populateMonthOptions() {
        if (!monthFilter) return;
        const months = new Set();
        adviceRecords.forEach(rec => {
            const d = String(rec.advice_date || '');
            if (/^\d{4}-\d{2}/.test(d)) months.add(d.slice(0, 7));
        });
        const sorted = Array.from(months).sort().reverse();
        const current = filterMonth;
        monthFilter.innerHTML = '<option value="ALL">All months</option>' + sorted.map(ym => {
            const [y, m] = ym.split('-');
            const label = `${MONTHS_SHORT[parseInt(m, 10) - 1] || m} ${y}`;
            return `<option value="${escapeHtml(ym)}">${escapeHtml(label)}</option>`;
        }).join('');
        if (sorted.includes(current)) {
            monthFilter.value = current;
        } else {
            filterMonth = 'ALL';
            monthFilter.value = 'ALL';
        }
    }

    function getFilteredSortedRecords() {
        const query = (recordSearch ? recordSearch.value : '').trim().toLowerCase();
        const filtered = adviceRecords.filter(record => {
            if (filterType !== 'ALL' && record.advice_type !== filterType) return false;
            if (filterCheck !== 'ALL') {
                const res = record.validation_result || (record.data_check === 'verified' ? 'PASS' : 'REVIEW');
                if (filterCheck === 'NEEDS_REVIEW') {
                    if (record.data_check !== 'needs_review') return false;
                } else if (res !== filterCheck) {
                    return false;
                }
            }
            if (filterMonth !== 'ALL') {
                const dateStr = String(record.advice_date || '');
                if (!dateStr.startsWith(filterMonth)) return false;
            }
            if (!query) return true;
            const values = Object.values(record.values || {}).map(v => String(v ?? ''));
            const searchable = [
                record.advice_type,
                record.advice_date,
                formatDisplayDate(record.advice_date),
                record.reference,
                record.unit_name,
                record.vendor_name,
                ...(record.data_check_details || []),
                ...values
            ].join(' ').toLowerCase();
            return searchable.includes(query);
        });

        const dirMult = sortDir === 'asc' ? 1 : -1;
        filtered.sort((a, b) => {
            let va;
            let vb;
            if (sortField === 'total_bdt') {
                const vaObj = a.values || {};
                const vbObj = b.values || {};
                va = Number(vaObj['Total Debited'] ?? vaObj['Total Debited (BDT)'] ?? -Infinity);
                vb = Number(vbObj['Total Debited'] ?? vbObj['Total Debited (BDT)'] ?? -Infinity);
                return (va - vb) * dirMult;
            }
            if (sortField === 'currency') {
                va = String((a.values || {})['Currency'] || 'BDT').toLowerCase();
                vb = String((b.values || {})['Currency'] || 'BDT').toLowerCase();
                if (va < vb) return -1 * dirMult;
                if (va > vb) return 1 * dirMult;
                return 0;
            }
            va = String(a[sortField] || '').toLowerCase();
            vb = String(b[sortField] || '').toLowerCase();
            if (va < vb) return -1 * dirMult;
            if (va > vb) return 1 * dirMult;
            return 0;
        });

        return filtered;
    }

    function renderTotalsStrip(filtered) {
        if (!totalsBdt || !totalsUsd || !totalsBreakdown) return;
        let totalBdt = 0;
        let totalUsd = 0;
        const byType = new Map();

        filtered.forEach(rec => {
            const values = rec.values || {};
            const curr = String(values['Currency'] || 'BDT').toUpperCase();
            const bdt = Number(values['Total Debited'] ?? values['Total Debited (BDT)']);
            const usd = Number(values['Total Debited (USD Equivalent)']);
            if (curr === 'BDT' && Number.isFinite(bdt)) {
                totalBdt += bdt;
                byType.set(rec.advice_type, (byType.get(rec.advice_type) || 0) + bdt);
            }
            if (Number.isFinite(usd)) {
                totalUsd += usd;
            }
        });

        totalsBdt.textContent = `BDT ${formatCurrency(totalBdt)}`;
        totalsUsd.textContent = `(USD ${formatCurrency(totalUsd)} eq.)`;
        totalsBreakdown.innerHTML = Array.from(byType.entries()).map(([type, amount]) =>
            `<span class="breakdown-chip"><span>${escapeHtml(type)}</span><strong>BDT ${formatCurrency(amount)}</strong></span>`
        ).join('');
    }

    function renderDataCheck(record) {
        const result = record.validation_result;
        if (result === 'PASS') {
            return '<span class="badge badge-success" title="PASS: Calculated Total equals Bank Total Debited (Difference = 0.00)">PASS</span>';
        }
        if (result === 'FAIL') {
            return '<span class="badge badge-danger" title="FAIL: Calculated Total does not equal Bank Total Debited (Difference != 0.00)">FAIL</span>';
        }
        if (result === 'REVIEW') {
            return '<span class="badge badge-warning" title="REVIEW: Required information missing or value discrepancy">REVIEW</span>';
        }
        const checks = {
            verified: ['badge-success', 'PASS'],
            needs_review: ['badge-warning', 'REVIEW'],
            not_checked: ['badge-neutral', 'N/A']
        };
        const [badgeClass, label] = checks[record.data_check] || checks.not_checked;
        return `<span class="badge ${badgeClass}">${label}</span>`;
    }

    function renderCompactIssue(record) {
        const issues = record.data_check_details || [];
        if (record.data_check !== 'needs_review' || !issues.length) {
            return '<span class="issue-none">&mdash;</span>';
        }
        const first = issues[0].split('.')[0];
        const prefix = issues.length > 1 ? `${issues.length} issues · ` : '';
        const text = `${prefix}${first}`;
        const cls = record.validation_result === 'FAIL' ? 'issue-compact issue-compact--fail' : 'issue-compact';
        return `<span class="${cls}" title="${escapeHtml(issues.join('\n'))}">${escapeHtml(text)}</span>`;
    }

    function getIssueInfo(record) {
        if (Array.isArray(record.issue_details) && record.issue_details.length) {
            return {
                issueDetails: record.issue_details,
                flaggedFields: Array.isArray(record.flagged_fields) ? record.flagged_fields : [],
            };
        }
        const issueDetails = [];
        const flaggedFields = [];
        const seen = new Set();
        const addFields = (fields, category, message) => {
            issueDetails.push({ category, message, fields });
            fields.forEach(f => {
                if (!seen.has(f)) {
                    seen.add(f);
                    flaggedFields.push(f);
                }
            });
        };

        (record.data_check_details || []).forEach(msg => {
            if (msg.startsWith('LC Value:') || msg.includes('USD/BDT')) {
                addFields(['LC Value (BDT)'], 'fx_conversion', msg);
            } else if (msg.startsWith('IWLC Value:')) {
                addFields(['IWLC Value (BDT)'], 'fx_conversion', msg);
            } else if (msg.startsWith('Total Debited:')) {
                addFields(['Total Debited', 'Total Debited (USD Equivalent)'], 'total_debited', msg);
            } else {
                addFields([], 'review_note', msg);
            }
        });
        return { issueDetails, flaggedFields };
    }

    function renderGroupedDetails(record) {
        const values = record.values || {};
        const { issueDetails, flaggedFields } = getIssueInfo(record);
        const flaggedSet = new Set(flaggedFields);
        const fieldNotes = new Map();
        const fieldCategories = new Map();
        issueDetails.forEach(detail => {
            const cat = detail.category || 'review_note';
            const msg = detail.message || '';
            (detail.fields || []).forEach(field => {
                if (!fieldNotes.has(field)) fieldNotes.set(field, []);
                if (msg && !fieldNotes.get(field).includes(msg)) fieldNotes.get(field).push(msg);
                if (fieldCategories.get(field) !== 'total_debited') fieldCategories.set(field, cat);
            });
        });

        function renderDetailItem(header, val, extraClass = '') {
            const isFlagged = flaggedSet.has(header);
            const isError = fieldCategories.get(header) === 'total_debited';
            const notes = fieldNotes.get(header) || [];
            const isNumericOrDate = CURRENCY_FIELD_SET.has(header) || header.includes('(BDT)') || header.includes('(USD') || header.includes('Date') || header === 'Conversion Rate' || header.includes('Number');
            const classes = ['detail-item'];
            if (extraClass) classes.push(extraClass);
            if (isFlagged) {
                classes.push('detail-item--flagged');
                if (isError) classes.push('detail-item--error');
            }
            const tag = isFlagged
                ? `<span class="detail-flag">${isError ? 'FAIL' : 'REVIEW'}</span>`
                : '';
            const titleAttr = isFlagged && notes.length
                ? ` title="${escapeHtml(notes.join('\n'))}"`
                : '';
            const valCls = isNumericOrDate ? 'detail-value font-mono' : 'detail-value';
            return `<div class="${classes.join(' ')}"${titleAttr}><div class="detail-item__head"><span class="detail-label">${escapeHtml(header)}</span>${tag}</div><strong class="${valCls}">${escapeHtml(formatCell(header, val))}</strong></div>`;
        }

        function renderGroupBlock(title, entries, gridModifier = '', itemClassFn = null) {
            if (!entries.length) return '';
            const groupFlagged = entries.filter(([h]) => flaggedSet.has(h));
            const hasFlag = groupFlagged.length > 0;
            const hasError = groupFlagged.some(([h]) => fieldCategories.get(h) === 'total_debited');
            const groupCls = hasFlag
                ? `detail-group detail-group--flagged${hasError ? ' detail-group--error' : ''}`
                : 'detail-group';
            const badgeHtml = hasFlag
                ? `<span class="detail-group__badge">${hasError ? 'Mismatch in this section' : 'Issue in this section'}</span>`
                : '';
            const items = entries.map(([header, val]) => {
                const extra = itemClassFn ? itemClassFn(header, val) : '';
                return renderDetailItem(header, val, extra);
            }).join('');
            const gridCls = gridModifier ? `details-grid ${gridModifier}` : 'details-grid';
            return `<div class="${groupCls}"><div class="detail-group__head"><div class="detail-group__title">${escapeHtml(title)}</div>${badgeHtml}</div><div class="${gridCls}">${items}</div></div>`;
        }

        const totalHeaders = ['Total Debited', 'Total Debited (USD Equivalent)'];
        const partyHeaders = ['Advice Type', 'Bank Name', 'Unit Name', 'Vendor Name'];

        const assigned = new Set();
        const partyEntries = partyHeaders
            .filter(h => Object.prototype.hasOwnProperty.call(values, h))
            .map(h => { assigned.add(h); return [h, values[h]]; });

        const chargeEntries = STANDARD_CHARGE_NAMES
            .filter(h => Object.prototype.hasOwnProperty.call(values, h))
            .map(h => { assigned.add(h); return [h, values[h]]; });

        const totalEntries = totalHeaders
            .filter(h => Object.prototype.hasOwnProperty.call(values, h))
            .map(h => { assigned.add(h); return [h, values[h]]; });

        const contractEntries = Object.entries(values).filter(([header, val]) => {
            if (assigned.has(header)) return false;
            return val !== null && val !== undefined && val !== '';
        });

        const partiesHtml = renderGroupBlock('Document & Parties', partyEntries, 'details-grid--contract');
        const contractHtml = renderGroupBlock('Contract & Dates', contractEntries, 'details-grid--contract');
        const curr = String(values['Currency'] || 'BDT').toUpperCase();
        const chargesHtml = renderGroupBlock(
            `Standardized Charges (${curr}) · Missing charges default to 0.00`,
            chargeEntries,
            'details-grid--charges',
            (_h, val) => (Number(val) > 0 ? 'detail-item--active' : 'detail-item--zero')
        );

        // Totals & Validation Rule card strip (3 equal columns)
        const vResult = record.validation_result || (record.data_check === 'verified' ? 'PASS' : 'REVIEW');
        const ruleCls = vResult === 'PASS'
            ? 'detail-item--rule-pass'
            : (vResult === 'FAIL' ? 'detail-item--rule-fail' : 'detail-item--rule-review');
        const calcTxt = record.calculated_total_bdt != null ? `${curr} ${formatCurrency(record.calculated_total_bdt)}` : 'N/A';
        const bankTxt = record.bank_total_bdt != null ? `${curr} ${formatCurrency(record.bank_total_bdt)}` : 'N/A';
        const diffTxt = record.difference_bdt != null ? `${record.difference_bdt >= 0 ? '+' : ''}${formatCurrency(record.difference_bdt)}` : 'N/A';
        const ruleCard = `<div class="detail-item ${ruleCls}">
            <div class="detail-item__head"><span class="detail-label">Validation Rule</span><span class="badge ${vResult === 'PASS' ? 'badge-success' : (vResult === 'FAIL' ? 'badge-danger' : 'badge-warning')}">${escapeHtml(vResult)}</span></div>
            <strong class="detail-value font-mono">Diff: ${escapeHtml(diffTxt)} ${escapeHtml(curr)}</strong>
            <span class="detail-sub">Calculated ${escapeHtml(calcTxt)} &minus; Bank ${escapeHtml(bankTxt)}</span>
        </div>`;

        const totalCards = totalEntries.map(([h, val]) => renderDetailItem(h, val, 'detail-item--total')).join('');
        const totalsFlagged = totalEntries.some(([h]) => flaggedSet.has(h));
        const totalsCls = totalsFlagged ? 'detail-group detail-group--flagged detail-group--error' : 'detail-group';
        const totalsHtml = `<div class="${totalsCls}">
            <div class="detail-group__head"><div class="detail-group__title">Totals &amp; Validation Summary (Only Total Converted to USD)</div>${totalsFlagged ? '<span class="detail-group__badge">Total mismatch</span>' : ''}</div>
            <div class="details-grid details-grid--summary">${totalCards}${ruleCard}</div>
        </div>`;

        return partiesHtml + contractHtml + chargesHtml + totalsHtml;
    }

    function renderRecordsTable() {
        if (!recordsTbody) return;
        syncFilterControls();
        const filtered = getFilteredSortedRecords();
        renderTotalsStrip(filtered);

        if (recordsSummaryCount) {
            recordsSummaryCount.textContent = `Showing ${filtered.length} of ${adviceRecords.length} advice records`;
        }

        if (filtered.length === 0) {
            const hasSearchOrFilter = filterType !== 'ALL' || filterCheck !== 'ALL' || filterMonth !== 'ALL' || (recordSearch && recordSearch.value.trim());
            const emptyHtml = hasSearchOrFilter
                ? '<div class="empty-state"><div class="empty-state__title">No matching advice records</div><div class="empty-state__desc">Try clearing your search or adjusting the type and check filters.</div></div>'
                : '<div class="empty-state"><div class="empty-state__title">No advice records available yet</div><div class="empty-state__desc">Drop City Bank advice PDFs into <code>inputs/CITY/</code> &mdash; they will appear here within a few seconds.</div></div>';
            recordsTbody.innerHTML = `<tr><td colspan="10">${emptyHtml}</td></tr>`;
            return;
        }

        recordsTbody.innerHTML = filtered.map((record, index) => {
            const detailsId = `advice-details-${index}`;
            const recordKey = getRecordKey(record);
            const expanded = expandedRecordKeys.has(recordKey);
            const isNew = newlyAddedKeys.has(recordKey);
            const vals = record.values || {};
            const totalAmt = vals['Total Debited'] ?? vals['Total Debited (BDT)'];
            const rowCurr = String(vals['Currency'] || 'BDT').toUpperCase();
            const currBadgeCls = rowCurr === 'USD' ? 'badge-success' : 'badge-neutral';
            const totalDisplay = totalAmt != null && totalAmt !== '' ? formatCurrency(totalAmt) : '-';

            const reviewDetails = record.data_check === 'needs_review'
                ? `<div class="review-callout"><div class="review-callout__head"><span class="review-callout__badge">Review required</span><span class="review-callout__count">${(record.data_check_details || []).length} issue${(record.data_check_details || []).length === 1 ? '' : 's'}</span></div><ul>${(record.data_check_details || []).map(reason => `<li>${escapeHtml(reason)}</li>`).join('')}</ul></div>`
                : '';

            const rowClasses = ['advice-row'];
            if (isNew) rowClasses.push('is-new');
            if (record.data_check === 'needs_review') rowClasses.push('advice-row--review');

            return `<tr class="${rowClasses.join(' ')}">
                <td data-label="Advice Type"><span class="advice-type" title="${escapeHtml(record.advice_type || '')}">${escapeHtml(record.advice_type || '-')}</span></td>
                <td data-label="Advice Date" class="font-mono cell-nowrap">${escapeHtml(formatDisplayDate(record.advice_date))}</td>
                <td data-label="Reference" class="font-mono"><span class="cell-ellipsis" title="${escapeHtml(record.reference || '')}">${escapeHtml(record.reference || '-')}</span></td>
                <td data-label="Unit"><span class="cell-ellipsis" title="${escapeHtml(record.unit_name || '')}">${escapeHtml(record.unit_name || '-')}</span></td>
                <td data-label="Beneficiary"><span class="cell-ellipsis" title="${escapeHtml(record.vendor_name || '')}">${escapeHtml(record.vendor_name || '-')}</span></td>
                <td data-label="Currency" class="text-center"><span class="badge ${currBadgeCls}">${escapeHtml(rowCurr)}</span></td>
                <td data-label="Total" class="num-cell cell-nowrap">${escapeHtml(totalDisplay)}</td>
                <td data-label="Check" class="text-center">${renderDataCheck(record)}</td>
                <td data-label="Issue Found">${renderCompactIssue(record)}</td>
                <td data-label="Details" class="text-right"><button type="button" class="details-toggle ep-btn ep-btn--ghost ep-btn--sm" aria-expanded="${expanded}" aria-controls="${detailsId}" data-details-id="${detailsId}" data-record-key="${escapeHtml(recordKey)}">${expanded ? 'Hide' : 'View'} <span aria-hidden="true">${expanded ? '−' : '+'}</span></button></td>
            </tr>
            <tr class="details-row" id="${detailsId}"${expanded ? '' : ' hidden'}>
                <td colspan="10"><div class="record-details">${reviewDetails}${renderGroupedDetails(record)}</div></td>
            </tr>`;
        }).join('');
    }

    // -----------------------------------------------------------------
    // Processing Log Rendering
    // -----------------------------------------------------------------
    function renderRegistryTable() {
        if (!registryTbody) return;
        const failedCount = registryEntries.filter(e => e.status === 'failed').length;
        if (logFailedCount) {
            logFailedCount.textContent = String(failedCount);
            logFailedCount.hidden = failedCount === 0;
        }
        if (tabFailedCount) {
            tabFailedCount.textContent = `${failedCount} failed`;
            tabFailedCount.hidden = failedCount === 0;
        }

        const filtered = registryEntries.filter(entry =>
            filterLogStatus === 'ALL' || entry.status === filterLogStatus
        );

        if (registrySummaryCount) {
            registrySummaryCount.textContent = `Showing ${filtered.length} of ${registryEntries.length} entries`;
        }

        if (filtered.length === 0) {
            const msg = registryEntries.length === 0
                ? 'No documents processed yet. Drop City Bank PDFs into inputs/CITY/.'
                : 'No log entries match the selected status.';
            registryTbody.innerHTML = `<tr><td colspan="7" class="text-center py-4 text-muted">${escapeHtml(msg)}</td></tr>`;
            return;
        }

        const badges = {
            success: ['badge-success', 'Success'],
            duplicate: ['badge-warning', 'Duplicate'],
            non_advice: ['badge-neutral', 'Non-Advice'],
            failed: ['badge-danger', 'Failed']
        };

        registryTbody.innerHTML = filtered.map(item => {
            const [badgeClass, label] = badges[item.status] || ['badge-neutral', item.status || 'Unknown'];
            const exactTime = item.timestamp ? item.timestamp.replace('T', ' ').slice(0, 19) : '-';
            const relTime = formatRelativeTime(item.timestamp) || exactTime;

            let summary = '-';
            if (item.error) {
                summary = item.error;
            } else if ((item.data_check_details || []).length) {
                summary = item.data_check_details.join(' ');
            } else if (item.sheet_name || item.reference) {
                summary = [item.sheet_name, item.reference ? `Ref ${item.reference}` : ''].filter(Boolean).join(' · ');
            } else if (item.status === 'non_advice') {
                summary = 'Skipped (not a City Bank trade advice)';
            } else if (item.status === 'duplicate') {
                summary = 'Skipped (duplicate transaction)';
            }

            return `<tr>
                <td data-label="Status"><span class="badge ${badgeClass}">${escapeHtml(label)}</span></td>
                <td data-label="Check" class="text-center">${renderDataCheck(item)}</td>
                <td data-label="File Name" class="font-mono"><span class="cell-ellipsis" title="${escapeHtml(item.filename || '')}">${escapeHtml(item.filename || '-')}</span></td>
                <td data-label="Document Type"><span class="cell-ellipsis" title="${escapeHtml(item.sheet_name || item.document_type || '')}">${escapeHtml(item.sheet_name || item.document_type || '-')}</span></td>
                <td data-label="SHA-256" class="font-mono text-muted cell-nowrap" title="${escapeHtml(item.fingerprint || '')}">${escapeHtml(item.hash || '-')}</td>
                <td data-label="Processed" class="font-mono text-muted cell-nowrap" title="${escapeHtml(exactTime)}">${escapeHtml(relTime)}</td>
                <td data-label="Summary / Error" class="log-details-cell text-muted">${escapeHtml(summary)}</td>
            </tr>`;
        }).join('');
    }

    // -----------------------------------------------------------------
    // API Polling & ETag Handling
    // -----------------------------------------------------------------
    async function loadStats() {
        const headers = statsEtag ? { 'If-None-Match': statsEtag } : {};
        const response = await fetch('/api/stats', { headers });
        if (response.status === 304) return;
        if (!response.ok) throw new Error(`Stats request failed (${response.status})`);
        statsEtag = response.headers.get('ETag');
        const data = await response.json();
        const pipeline = data.pipeline || {};

        if (kpiTotalRecords) kpiTotalRecords.textContent = data.total_records ?? 0;
        if (kpiTotalReceived) kpiTotalReceived.textContent = data.total_received ?? '--';
        if (kpiVerified) kpiVerified.textContent = data.verified_records ?? '--';
        if (kpiNeedsReview) kpiNeedsReview.textContent = data.records_needing_review ?? '--';
        if (tabRecordsCount) tabRecordsCount.textContent = data.total_records ?? 0;

        const reviewCount = Number(data.records_needing_review || 0);
        const totalCount = Number(data.total_records || 0);
        if (kpiCardReview) kpiCardReview.classList.toggle('has-issues', reviewCount > 0);
        if (kpiCardVerified) kpiCardVerified.classList.toggle('all-verified', totalCount > 0 && reviewCount === 0);

        if (btnDownloadExcel) {
            const exists = Boolean(data.excel_exists);
            btnDownloadExcel.classList.toggle('is-disabled', !exists);
            btnDownloadExcel.setAttribute('aria-disabled', String(!exists));
            btnDownloadExcel.title = exists
                ? `Download ${data.excel_filename || 'workbook'} to open in Excel`
                : 'Workbook will be available once the first advice is processed';
        }

        lastSyncIso = pipeline.last_sync || null;

        if (pipeline.status === 'error') {
            if (statusLabel) statusLabel.textContent = 'Pipeline Error';
            if (statusIndicator) {
                statusIndicator.classList.add('pipeline-error');
                statusIndicator.title = pipeline.last_error || 'Pipeline encountered an error';
            }
            showErrorBanner(pipeline.last_error || 'Auto-sync reported an error.');
        } else {
            if (statusIndicator) {
                statusIndicator.classList.remove('pipeline-error');
                statusIndicator.title = 'Monitoring automatic input-folder synchronization';
            }
            dismissedError = null;
            hideErrorBanner();
            updateSyncLabel();
        }
    }

    async function loadRecords() {
        if (recordsRequestActive) return;
        recordsRequestActive = true;
        try {
            const headers = recordsEtag ? { 'If-None-Match': recordsEtag } : {};
            const response = await fetch('/api/records', { headers });
            if (response.status === 304) {
                if (staleNotice) staleNotice.hidden = true;
                return;
            }
            if (!response.ok) throw new Error(`Records request failed (${response.status})`);
            recordsEtag = response.headers.get('ETag');
            const data = await response.json();
            const nextRecords = Array.isArray(data.records) ? data.records : [];

            const nextKeys = new Set(nextRecords.map(getRecordKey));
            if (initialLoadDone) {
                newlyAddedKeys = new Set([...nextKeys].filter(k => !seenRecordKeys.has(k)));
            } else {
                initialLoadDone = true;
            }
            seenRecordKeys = nextKeys;
            adviceRecords = nextRecords;
            populateMonthOptions();
            renderRecordsTable();
            if (staleNotice) staleNotice.hidden = true;
        } catch (error) {
            console.error('Unable to load workbook records:', error);
            if (adviceRecords.length > 0) {
                if (staleNotice) staleNotice.hidden = false;
            } else if (recordsTbody) {
                recordsTbody.innerHTML = '<tr><td colspan="10" class="text-center py-4 text-danger">Unable to load workbook records.</td></tr>';
            }
            throw error;
        } finally {
            recordsRequestActive = false;
        }
    }

    async function loadRegistry() {
        if (!registryTbody || registryRequestActive) return;
        registryRequestActive = true;
        try {
            const headers = registryEtag ? { 'If-None-Match': registryEtag } : {};
            const response = await fetch('/api/registry', { headers });
            if (response.status === 304) return;
            if (!response.ok) throw new Error(`Audit request failed (${response.status})`);
            registryEtag = response.headers.get('ETag');
            const entries = await response.json();
            registryEntries = Array.isArray(entries) ? entries : [];
            renderRegistryTable();
        } catch (error) {
            console.error('Unable to load audit log:', error);
            registryTbody.innerHTML = `<tr><td colspan="7" class="text-center py-4 text-danger">${escapeHtml(error.message)}</td></tr>`;
        } finally {
            registryRequestActive = false;
        }
    }

    // -----------------------------------------------------------------
    // Event Listeners
    // -----------------------------------------------------------------
    if (btnDownloadExcel) {
        btnDownloadExcel.addEventListener('click', event => {
            if (btnDownloadExcel.getAttribute('aria-disabled') === 'true') {
                event.preventDefault();
            }
        });
    }

    // -----------------------------------------------------------------
    // Single & Bulk PDF Upload Panel
    // -----------------------------------------------------------------
    function setUploadPanelOpen(isOpen) {
        if (!uploadPanel || !btnToggleUpload) return;
        uploadPanel.hidden = !isOpen;
        btnToggleUpload.setAttribute('aria-expanded', String(isOpen));
    }

    function showUploadResult(message, isError = false) {
        if (!uploadResult) return;
        uploadResult.textContent = message;
        uploadResult.className = `upload-result ${isError ? 'upload-result--error' : 'upload-result--success'}`;
        uploadResult.hidden = false;
    }

    function renderStagedFiles() {
        if (!stagedFilesWrap || !stagedFilesList || !stagedFilesSummary) return;
        if (stagedFiles.length === 0) {
            stagedFilesWrap.hidden = true;
            stagedFilesList.innerHTML = '';
            return;
        }
        stagedFilesWrap.hidden = false;
        stagedFilesSummary.textContent = `${stagedFiles.length} PDF file${stagedFiles.length === 1 ? '' : 's'} ready for extraction`;
        stagedFilesList.innerHTML = stagedFiles.map((file, idx) => `
            <li class="staged-file-item">
                <span class="staged-file-item__name" title="${escapeHtml(file.name)}">${escapeHtml(file.name)}</span>
                <span class="staged-file-item__meta">
                    <span class="staged-file-item__size">${escapeHtml(formatBytes(file.size))}</span>
                    <button type="button" class="staged-file-item__remove" data-remove-idx="${idx}" aria-label="Remove ${escapeHtml(file.name)}">&times;</button>
                </span>
            </li>
        `).join('');
    }

    function stageFiles(files, replaceAll = false) {
        const pdfs = Array.from(files || []).filter(f => f.name.toLowerCase().endsWith('.pdf'));
        if (pdfs.length === 0) {
            showUploadResult('Please select valid .pdf advice files.', true);
            return;
        }
        if (uploadResult) uploadResult.hidden = true;
        if (replaceAll) {
            stagedFiles = [pdfs[0]];
        } else {
            pdfs.forEach(file => {
                if (!stagedFiles.some(existing => existing.name === file.name && existing.size === file.size)) {
                    stagedFiles.push(file);
                }
            });
        }
        setUploadPanelOpen(true);
        renderStagedFiles();
    }

    if (btnToggleUpload) {
        btnToggleUpload.addEventListener('click', () => {
            const isOpen = uploadPanel ? !uploadPanel.hidden : false;
            setUploadPanelOpen(!isOpen);
        });
    }
    if (btnCloseUpload) {
        btnCloseUpload.addEventListener('click', () => setUploadPanelOpen(false));
    }
    if (btnPickSingle && fileInputSingle) {
        btnPickSingle.addEventListener('click', () => fileInputSingle.click());
        fileInputSingle.addEventListener('change', () => {
            if (fileInputSingle.files && fileInputSingle.files.length) {
                stageFiles(fileInputSingle.files, true);
                fileInputSingle.value = '';
            }
        });
    }
    if (btnPickBulk && fileInputBulk) {
        btnPickBulk.addEventListener('click', () => fileInputBulk.click());
        fileInputBulk.addEventListener('change', () => {
            if (fileInputBulk.files && fileInputBulk.files.length) {
                stageFiles(fileInputBulk.files, false);
                fileInputBulk.value = '';
            }
        });
    }
    if (pdfDropzone && fileInputBulk) {
        pdfDropzone.addEventListener('click', () => fileInputBulk.click());
        pdfDropzone.addEventListener('keydown', event => {
            if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                fileInputBulk.click();
            }
        });
        pdfDropzone.addEventListener('dragover', event => {
            event.preventDefault();
            pdfDropzone.classList.add('dragover');
        });
        pdfDropzone.addEventListener('dragleave', () => pdfDropzone.classList.remove('dragover'));
        pdfDropzone.addEventListener('drop', event => {
            event.preventDefault();
            pdfDropzone.classList.remove('dragover');
            if (event.dataTransfer && event.dataTransfer.files.length) {
                stageFiles(event.dataTransfer.files, false);
            }
        });
    }
    if (stagedFilesList) {
        stagedFilesList.addEventListener('click', event => {
            const btn = event.target.closest('.staged-file-item__remove');
            if (!btn) return;
            const idx = parseInt(btn.dataset.removeIdx, 10);
            if (!Number.isNaN(idx)) {
                stagedFiles.splice(idx, 1);
                renderStagedFiles();
            }
        });
    }
    if (btnClearStaged) {
        btnClearStaged.addEventListener('click', () => {
            stagedFiles = [];
            renderStagedFiles();
        });
    }
    if (btnSubmitUpload) {
        btnSubmitUpload.addEventListener('click', async () => {
            if (stagedFiles.length === 0) return;
            const formData = new FormData();
            stagedFiles.forEach(file => formData.append('files', file));

            btnSubmitUpload.disabled = true;
            const labelEl = btnSubmitUpload.querySelector('span');
            if (labelEl) labelEl.textContent = 'Extracting & Syncing...';

            try {
                const response = await fetch('/api/upload', {
                    method: 'POST',
                    body: formData,
                });
                const data = await response.json();
                if (!response.ok) {
                    throw new Error(data.error || `Upload failed (${response.status})`);
                }
                const extra = (data.skipped_invalid || []).length
                    ? ` Skipped non-PDF: ${data.skipped_invalid.join(', ')}.`
                    : '';
                showUploadResult((data.message || 'Upload complete.') + extra, false);
                stagedFiles = [];
                renderStagedFiles();
                statsEtag = null;
                recordsEtag = null;
                registryEtag = null;
                await refreshDashboard();
            } catch (error) {
                showUploadResult(error.message || 'Upload failed.', true);
            } finally {
                btnSubmitUpload.disabled = false;
                if (labelEl) labelEl.textContent = 'Upload & Extract to Pipeline';
            }
        });
    }

    if (kpiCardReceived) {
        kpiCardReceived.addEventListener('click', () => activateTab('tab-registry'));
    }
    if (kpiCardExtracted) {
        kpiCardExtracted.addEventListener('click', () => {
            filterType = 'ALL';
            filterCheck = 'ALL';
            activateTab('tab-records');
            renderRecordsTable();
        });
    }
    if (kpiCardVerified) {
        kpiCardVerified.addEventListener('click', () => {
            filterCheck = filterCheck === 'PASS' ? 'ALL' : 'PASS';
            activateTab('tab-records');
            renderRecordsTable();
        });
    }
    if (kpiCardReview) {
        kpiCardReview.addEventListener('click', () => {
            filterCheck = filterCheck === 'NEEDS_REVIEW' ? 'ALL' : 'NEEDS_REVIEW';
            activateTab('tab-records');
            renderRecordsTable();
        });
    }

    typeFilterPills.forEach(pill => {
        pill.addEventListener('click', () => {
            filterType = pill.dataset.type || 'ALL';
            renderRecordsTable();
        });
    });

    checkFilterPills.forEach(pill => {
        pill.addEventListener('click', () => {
            filterCheck = pill.dataset.check || 'ALL';
            renderRecordsTable();
        });
    });

    if (monthFilter) {
        monthFilter.addEventListener('change', () => {
            filterMonth = monthFilter.value || 'ALL';
            renderRecordsTable();
        });
    }

    let searchTimeoutId = null;
    if (recordSearch) {
        recordSearch.addEventListener('input', () => {
            if (recordSearchClear) recordSearchClear.hidden = recordSearch.value.trim().length === 0;
            clearTimeout(searchTimeoutId);
            searchTimeoutId = setTimeout(renderRecordsTable, 200);
        });
    }
    if (recordSearchClear && recordSearch) {
        recordSearchClear.addEventListener('click', () => {
            recordSearch.value = '';
            clearTimeout(searchTimeoutId);
            renderRecordsTable();
            recordSearch.focus();
        });
    }

    if (btnResetFilters) {
        btnResetFilters.addEventListener('click', () => {
            filterType = 'ALL';
            filterCheck = 'ALL';
            filterMonth = 'ALL';
            if (monthFilter) monthFilter.value = 'ALL';
            if (recordSearch) recordSearch.value = '';
            renderRecordsTable();
        });
    }

    sortButtons.forEach(btn => {
        btn.addEventListener('click', () => {
            const field = btn.dataset.sort;
            if (sortField === field) {
                sortDir = sortDir === 'asc' ? 'desc' : 'asc';
            } else {
                sortField = field;
                sortDir = field === 'advice_date' || field === 'total_bdt' ? 'desc' : 'asc';
            }
            sortButtons.forEach(other => {
                const isActive = other.dataset.sort === sortField;
                other.classList.toggle('active', isActive);
                const ind = other.querySelector('.sort-ind');
                if (ind) {
                    ind.innerHTML = isActive ? (sortDir === 'asc' ? '&uarr;' : '&darr;') : '';
                }
            });
            renderRecordsTable();
        });
    });

    logStatusPills.forEach(pill => {
        pill.addEventListener('click', () => {
            filterLogStatus = pill.dataset.logStatus || 'ALL';
            logStatusPills.forEach(other => other.classList.toggle('active', other === pill));
            renderRegistryTable();
        });
    });

    if (recordsTbody) {
        recordsTbody.addEventListener('click', event => {
            const button = event.target.closest('.details-toggle');
            if (!button) return;
            const row = document.getElementById(button.dataset.detailsId);
            if (!row) return;
            const expanded = button.getAttribute('aria-expanded') === 'true';
            const recordKey = button.dataset.recordKey;
            if (expanded) {
                expandedRecordKeys.delete(recordKey);
            } else {
                expandedRecordKeys.add(recordKey);
            }
            button.setAttribute('aria-expanded', String(!expanded));
            button.innerHTML = expanded
                ? 'View <span aria-hidden="true">+</span>'
                : 'Hide <span aria-hidden="true">−</span>';
            row.hidden = expanded;
        });
    }

    // -----------------------------------------------------------------
    // Polling Loop with Visibility Pause & Error Backoff
    // -----------------------------------------------------------------
    async function refreshDashboard() {
        if (document.hidden) return;
        try {
            await Promise.all([loadStats(), loadRecords()]);
            const activeTab = document.querySelector('.tab-btn.active');
            if (activeTab && activeTab.getAttribute('data-tab') === 'tab-registry') {
                await loadRegistry();
            }
            pollDelayMs = 3000;
        } catch (error) {
            if (statusLabel) statusLabel.textContent = 'Dashboard connection error';
            if (statusIndicator) statusIndicator.classList.add('pipeline-error');
            showErrorBanner('Unable to reach the dashboard server. Retrying automatically.');
            pollDelayMs = Math.min(12000, pollDelayMs * 2);
        } finally {
            scheduleNextPoll();
        }
    }

    function scheduleNextPoll() {
        clearTimeout(pollTimerId);
        if (!document.hidden) {
            pollTimerId = setTimeout(refreshDashboard, pollDelayMs);
        }
    }

    document.addEventListener('visibilitychange', () => {
        if (document.hidden) {
            clearTimeout(pollTimerId);
        } else {
            pollDelayMs = 3000;
            refreshDashboard();
        }
    });

    refreshDashboard();
});
