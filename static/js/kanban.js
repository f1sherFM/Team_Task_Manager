// Team Task Manager - Kanban Board & Drag-and-Drop (Stage 4)
(function () {
    'use strict';

    var sortableInstances = [];
    var viewPreferences = new Map();
    var pendingQuickAdds = new WeakMap(); // XHR -> submission snapshot
    var pendingQuickAddKeys = new Map(); // stable form key -> pending XHR
    var boardDrafts = new Map();
    var openingDraftForms = new WeakSet();
    var listDraft = null;
    var pendingStatusChanges = new Map(); // numeric task id -> XHR or drag token
    var pendingBoardWrites = 0;
    var boardRefreshNeeded = false;
    var boardWriteGeneration = 0;
    var boardReadGenerations = new WeakMap();
    var reconciliationScheduled = false;

    function getCsrfToken() {
        var bodyHeaders = document.body.getAttribute('hx-headers');
        if (bodyHeaders) {
            try {
                var parsed = JSON.parse(bodyHeaders);
                if (parsed['X-CSRFToken']) {
                    return parsed['X-CSRFToken'];
                }
            } catch (e) {
                // ignore JSON parse error
            }
        }
        var cookieMatch = document.cookie.match(/csrftoken=([^;]+)/);
        if (cookieMatch) {
            return cookieMatch[1];
        }
        var csrfInput = document.querySelector('input[name="csrfmiddlewaretoken"]');
        return csrfInput ? csrfInput.value : '';
    }

    function tr(key, fallback) {
        return window.ttm && typeof window.ttm.translate === 'function' ?
            window.ttm.translate(key, fallback) : fallback;
    }

    function showToast(message, type) {
        if (window.ttm && typeof window.ttm.showToast === 'function') {
            window.ttm.showToast(message, type);
        } else {
            alert(message);
        }
    }

    // 1. View Preference & Switcher (Board vs List)
    function applyViewPreference() {
        var container = document.getElementById('tasks-view-container');
        if (!container) return;

        var userId = container.getAttribute('data-user-id') || 'guest';
        var storageKey = 'ttm_task_view_' + userId;
        // Explicit choices stay effective for this page even if storage access
        // is blocked, including subsequent swaps of the board container.
        var preferredView = viewPreferences.get(storageKey);
        if (!preferredView) {
            try {
                preferredView = localStorage.getItem(storageKey);
            } catch (e) { /* storage disabled */ }
        }
        preferredView = preferredView === 'list' ? 'list' : 'board';

        setViewMode(preferredView, false);
    }

    function setViewMode(mode, save) {
        var container = document.getElementById('tasks-view-container');
        if (!container) return;

        var boardView = document.getElementById('kanban-board-view');
        var listView = document.getElementById('task-list-view');
        var boardBtn = document.getElementById('view-mode-board-btn');
        var listBtn = document.getElementById('view-mode-list-btn');
        var userId = container.getAttribute('data-user-id') || 'guest';

        if (save) {
            var storageKey = 'ttm_task_view_' + userId;
            viewPreferences.set(storageKey, mode);
            try { localStorage.setItem(storageKey, mode); } catch (e) { /* storage disabled */ }
        }
        if (mode === 'list') {
            var switchingFromBoard = listView && listView.classList.contains('d-none');
            if (boardView) boardView.classList.add('d-none');
            if (listView) listView.classList.remove('d-none');
            if (boardBtn) { boardBtn.classList.remove('active'); boardBtn.setAttribute('aria-pressed', 'false'); }
            if (listBtn) { listBtn.classList.add('active'); listBtn.setAttribute('aria-pressed', 'true'); }

            // Initial and swapped content is already rendered by the server.
            // Refresh only for an explicit Board -> List transition, not after swaps.
            if (save && switchingFromBoard) refreshListView();
        } else {
            if (boardView) boardView.classList.remove('d-none');
            if (listView) listView.classList.add('d-none');
            if (boardBtn) { boardBtn.classList.add('active'); boardBtn.setAttribute('aria-pressed', 'true'); }
            if (listBtn) { listBtn.classList.remove('active'); listBtn.setAttribute('aria-pressed', 'false'); }
        }
    }

    function refreshListView() {
        if (!window.htmx) return;
        var filterForm = document.getElementById('task-filter-form');
        var listContainer = document.getElementById('task-list-container');
        if (filterForm && listContainer) {
            var actionUrl = filterForm.getAttribute('action') || window.location.pathname;
            var formData = new FormData(filterForm);
            var query = new URLSearchParams(formData).toString();
            var fullUrl = actionUrl + (query ? ('?' + query) : '');
            window.htmx.ajax('GET', fullUrl, {
                target: '#task-list-container',
                swap: 'outerHTML',
                headers: { 'HX-Target': 'task-list-container' }
            });
        }
    }

    function refreshBoardView() {
        if (window.htmx && document.getElementById('task-filter-form')) {
            window.htmx.trigger(document.body, 'taskStatusChanged');
        }
    }

    // Optimistic deltas and absolute OOB column counts can overlap. Reconcile
    // from the server after the last overlapping mutation finishes, not while
    // another mutation could still overwrite that snapshot.
    function beginBoardWrite() {
        if (pendingBoardWrites) boardRefreshNeeded = true;
        pendingBoardWrites += 1;
    }

    function requestBoardRefresh() {
        if (pendingBoardWrites) {
            boardRefreshNeeded = true;
        } else {
            refreshBoardView();
        }
    }

    function finishBoardWrite() {
        pendingBoardWrites -= 1;
        if (!pendingBoardWrites && boardRefreshNeeded) {
            boardRefreshNeeded = false;
            refreshBoardView();
        }
    }

    // A GET may have read the former state even if it completes after a
    // committed mutation. Reject that response (including OOB swaps/history),
    // then reconcile against the current filters after HTMX settles the request.
    function trackBoardRead(detail) {
        var target = detail.target;
        if (!detail.xhr || !detail.requestConfig || detail.requestConfig.verb !== 'get' || !target) return;
        if (target.id === 'tasks-view-container' || target.id === 'task-list-container' ||
            (target.id && target.id.indexOf('kanban-cards-') === 0)) {
            boardReadGenerations.set(detail.xhr, boardWriteGeneration);
        }
    }

    function rejectStaleBoardRead(evt) {
        var generation = boardReadGenerations.get(evt.detail.xhr);
        if (generation === undefined || generation === boardWriteGeneration ||
            evt.detail.shouldSwap === false) return false;
        evt.preventDefault();
        if (!reconciliationScheduled) {
            reconciliationScheduled = true;
            setTimeout(function () {
                reconciliationScheduled = false;
                requestBoardRefresh();
            }, 0);
        }
        return true;
    }

    function confirmBoardWrite() {
        boardWriteGeneration += 1;
    }

    function hasActiveFilters() {
        var filterForm = document.getElementById('task-filter-form');
        if (!filterForm) return false;
        return Array.from(new FormData(filterForm).entries()).some(function (entry) {
            return entry[1] !== '' && (entry[0] !== 'is_archived' || entry[1] !== '0');
        });
    }

    function statusMatchesFilters(newStatus) {
        var filterForm = document.getElementById('task-filter-form');
        if (!filterForm) return true;
        var status = filterForm.querySelector('select[name="status"]');
        var overdue = filterForm.querySelector('select[name="is_overdue"]');
        // Both explicit deadline filters exclude completed tasks on the server.
        return (!status || !status.value || status.value === newStatus) &&
            (!overdue || !overdue.value || newStatus !== 'done');
    }

    function isCurrentBoard(fromList, toList, oldStatus, newStatus) {
        return document.getElementById('kanban-cards-' + oldStatus) === fromList &&
            document.getElementById('kanban-cards-' + newStatus) === toList;
    }

    // 2. Helpers for optimistic UI updates & synchronization
    function updateColumnCount(status, delta) {
        var badge = document.getElementById('column-count-' + status);
        if (badge) {
            var current = parseInt(badge.textContent.trim(), 10) || 0;
            var next = Math.max(0, current + delta);
            badge.textContent = next;
        }
    }

    function checkEmptyPlaceholders() {
        ['todo', 'in_progress', 'done'].forEach(function (st) {
            var list = document.getElementById('kanban-cards-' + st);
            var emptyEl = document.getElementById('kanban-empty-' + st);
            if (list && emptyEl) {
                var cardCount = list.querySelectorAll('.kanban-card').length;
                if (cardCount === 0) {
                    emptyEl.classList.remove('d-none');
                } else {
                    emptyEl.classList.add('d-none');
                }
            }
        });
    }

    function checkAndDeduplicateCards() {
        ['todo', 'in_progress', 'done'].forEach(function (st) {
            var list = document.getElementById('kanban-cards-' + st);
            if (!list) return;
            var seen = {};
            var cards = list.querySelectorAll('.kanban-card');
            cards.forEach(function (card) {
                var id = card.getAttribute('data-task-id');
                if (id) {
                    if (seen[id]) {
                        card.remove();
                    } else {
                        seen[id] = true;
                    }
                }
            });
        });
    }

    function revertCardPosition(itemEl, fromList, oldIndex) {
        var children = Array.prototype.filter.call(fromList.children, function (el) {
            // SortableJS oldIndex includes the placeholder; exclude only the moved card.
            return el !== itemEl;
        });
        if (oldIndex >= children.length) {
            fromList.appendChild(itemEl);
        } else {
            fromList.insertBefore(itemEl, children[oldIndex]);
        }
    }

    function updateCardStatusDropdown(cardEl, newStatus) {
        var dropdownBtn = cardEl.querySelector('.task-status-btn');
        if (dropdownBtn) {
            dropdownBtn.classList.remove('btn-secondary', 'btn-primary', 'btn-success');
            var label = tr('todo', 'To Do');
            if (newStatus === 'done') {
                dropdownBtn.classList.add('btn-success');
                label = tr('done', 'Done');
            } else if (newStatus === 'in_progress') {
                dropdownBtn.classList.add('btn-primary');
                label = tr('in_progress', 'In Progress');
            } else {
                dropdownBtn.classList.add('btn-secondary');
            }
            dropdownBtn.textContent = label;
        }
        var menuItems = cardEl.querySelectorAll('.dropdown-item');
        menuItems.forEach(function (item) {
            var vals = item.getAttribute('hx-vals');
            var active = false;
            try { active = vals && JSON.parse(vals).status === newStatus; } catch (e) { /* invalid markup */ }
            var checkmark = item.querySelector('.task-status-checkmark');
            if (active) {
                item.classList.add('active');
                if (checkmark) checkmark.classList.remove('d-none');
            } else {
                item.classList.remove('active');
                if (checkmark) checkmark.classList.add('d-none');
            }
        });
    }

    function updateCardDueDate(cardEl, isOverdue) {
        var dueDate = cardEl.querySelector('.kanban-task-due-date');
        if (!dueDate || typeof isOverdue !== 'boolean') return;
        if (isOverdue) {
            dueDate.classList.remove('text-body-secondary');
            dueDate.classList.add('text-danger');
            dueDate.classList.add('fw-bold');
        } else {
            dueDate.classList.remove('text-danger');
            dueDate.classList.remove('fw-bold');
            dueDate.classList.add('text-body-secondary');
        }
        dueDate.setAttribute('title', isOverdue ? tr('overdue', 'Due date (Overdue!)') : tr('due', 'Due date'));
    }

    function syncListViewCard(taskId, newStatus) {
        if (!taskId) return;
        var listCard = document.getElementById('task-card-' + taskId);
        if (!listCard) return;

        if (!statusMatchesFilters(newStatus)) {
            listCard.remove();
            return;
        }

        updateCardStatusDropdown(listCard, newStatus);
    }

    // 3. Initialize SortableJS
    function initSortable() {
        if (typeof Sortable === 'undefined') {
            return;
        }

        sortableInstances.forEach(function (inst) {
            try {
                inst.destroy();
            } catch (e) {
                // ignore
            }
        });
        sortableInstances = [];

        var columnLists = document.querySelectorAll('.kanban-cards-list');
        columnLists.forEach(function (listEl) {
            var instance = Sortable.create(listEl, {
                group: 'kanban-board',
                animation: 150,
                ghostClass: 'kanban-ghost',
                chosenClass: 'kanban-chosen',
                dragClass: 'kanban-dragging',
                handle: '.kanban-drag-handle', // Drag only by dedicated handle
                filter: '.kanban-card-disabled, .kanban-empty-placeholder',
                preventOnFilter: true,
                onMove: function (evt) {
                    // Disallow intra-column position reordering (positions are not stored)
                    if (evt.from === evt.to) {
                        return false;
                    }
                    if (evt.dragged.classList.contains('kanban-card-disabled')) {
                        return false;
                    }
                    if (evt.dragged.getAttribute('data-busy') === 'true' ||
                        pendingStatusChanges.has(evt.dragged.getAttribute('data-task-id'))) {
                        return false;
                    }
                    return true;
                },
                onEnd: function (evt) {
                    var itemEl = evt.item;
                    var fromList = evt.from;
                    var toList = evt.to;
                    var oldStatus = fromList.getAttribute('data-status');
                    var newStatus = toList.getAttribute('data-status');

                    // If dropped within same column or no status change, revert any local reorder
                    if (fromList === toList || oldStatus === newStatus) {
                        if (evt.oldIndex !== evt.newIndex) {
                            revertCardPosition(itemEl, fromList, evt.oldIndex);
                        }
                        return;
                    }

                    // Double-submit protection
                    if (itemEl.getAttribute('data-busy') === 'true') {
                        revertCardPosition(itemEl, fromList, evt.oldIndex);
                        return;
                    }

                    // Client-side permission check
                    if (itemEl.classList.contains('kanban-card-disabled')) {
                        revertCardPosition(itemEl, fromList, evt.oldIndex);
                        showToast(tr('denied_status', 'Permission denied. You cannot change status of this task.'), 'danger');
                        return;
                    }

                    var statusUrl = itemEl.getAttribute('data-status-url');
                    var taskId = itemEl.getAttribute('data-task-id');
                    if (!taskId || !/^[1-9][0-9]*$/.test(taskId)) {
                        revertCardPosition(itemEl, fromList, evt.oldIndex);
                        showToast(tr('missing_identity', 'Task identity is missing. Refreshing the board.'), 'danger');
                        refreshBoardView();
                        return;
                    }
                    if (pendingStatusChanges.has(taskId)) {
                        revertCardPosition(itemEl, fromList, evt.oldIndex);
                        return;
                    }
                    var csrfToken = getCsrfToken();
                    pendingStatusChanges.set(taskId, itemEl);
                    beginBoardWrite();

                    // Optimistic UI updates
                    itemEl.setAttribute('data-busy', 'true');
                    itemEl.classList.add('opacity-75');

                    updateColumnCount(oldStatus, -1);
                    updateColumnCount(newStatus, 1);
                    checkEmptyPlaceholders();

                    // Send POST request with JSON expectation
                    fetch(statusUrl, {
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/x-www-form-urlencoded',
                            'X-CSRFToken': csrfToken,
                            'X-TTM-Kanban-Drag': 'true',
                            'Accept': 'application/json'
                        },
                        body: 'task_id=' + encodeURIComponent(taskId) + '&status=' + encodeURIComponent(newStatus)
                    }).then(function (response) {
                        if ([404, 409, 410].indexOf(response.status) !== -1) {
                            throw new Error('STALE_TASK');
                        }
                        if (response.status === 401) {
                            throw new Error('SESSION_EXPIRED');
                        }
                        if (!response.ok) {
                            return response.text().then(function (text) {
                                throw new Error(text || tr('request_error', 'Error %(status)s').replace('%(status)s', String(response.status)));
                            });
                        }
                        var contentType = response.headers.get('content-type') || '';
                        if (contentType.indexOf('application/json') === -1) {
                            // Non-JSON response (e.g. login HTML redirect) is rejected
                            throw new Error('INVALID_RESPONSE');
                        }
                        return response.json();
                    }).then(function (data) {
                        if (!data || data.success !== true || data.status !== newStatus ||
                            String(data.task_id) !== taskId) {
                            throw new Error('STALE_TASK');
                        }
                        // Confirmed success for the exact dragged identity.
                        confirmBoardWrite();
                        itemEl.removeAttribute('data-busy');
                        itemEl.classList.remove('opacity-75');
                        if (!isCurrentBoard(fromList, toList, oldStatus, newStatus)) {
                            // Filters/another action swapped the board while the write was pending.
                            requestBoardRefresh();
                            return;
                        }
                        itemEl.setAttribute('data-status', newStatus);
                        if (statusMatchesFilters(newStatus)) {
                            updateCardStatusDropdown(itemEl, newStatus);
                            updateCardDueDate(itemEl, data.is_overdue);
                        } else {
                            itemEl.remove();
                            updateColumnCount(newStatus, -1);
                            checkEmptyPlaceholders();
                        }
                        syncListViewCard(taskId, newStatus);
                        // Refresh filtered columns from the server to reconcile counts and cursors.
                        // Unfiltered boards retain the normal immediate move without an extra GET.
                        if (hasActiveFilters()) requestBoardRefresh();
                    }).catch(function (err) {
                        // Rollback on 401/403/404/500, network error, or invalid response
                        itemEl.removeAttribute('data-busy');
                        itemEl.classList.remove('opacity-75');
                        if (isCurrentBoard(fromList, toList, oldStatus, newStatus)) {
                            revertCardPosition(itemEl, fromList, evt.oldIndex);
                            updateColumnCount(oldStatus, 1);
                            updateColumnCount(newStatus, -1);
                            checkEmptyPlaceholders();
                        }

                        var errorMsg = tr('status_failed', 'Failed to update task status.');
                        if (err.message === 'STALE_TASK') {
                            errorMsg = tr('stale_task', 'This card no longer matches the current task. Refreshing the board.');
                            requestBoardRefresh();
                        } else if (err.message === 'SESSION_EXPIRED') {
                            errorMsg = tr('session_expired', 'Your session has expired. Please log in again to perform changes.');
                        } else if (err.message === 'INVALID_RESPONSE') {
                            errorMsg = tr('unexpected_response', 'Unexpected server response. Please refresh the page.');
                        } else if (err instanceof TypeError) {
                            errorMsg = tr('network_error', 'Network error. Please check your connection.');
                        } else if (err.message && !err.message.startsWith('<')) {
                            errorMsg = err.message;
                        }
                        showToast(errorMsg, 'danger');
                    }).finally(function () {
                        pendingStatusChanges.delete(taskId);
                        finishBoardWrite();
                    });
                }
            });
            sortableInstances.push(instance);
        });
    }

    // Keep an uncommitted title/priority across an expired-session login, scoped
    // to the current account and project in this tab. Never submit automatically.
    function draftScope() {
        var root = document.getElementById('tasks-view-container');
        var userId = root && root.getAttribute('data-user-id');
        var projectId = root && root.getAttribute('data-project-id');
        // Use server-rendered, immutable row IDs rather than a reusable URL.
        // Old URL-keyed drafts cannot be tied to a specific project, so never
        // migrate them to the new namespace.
        if (!/^[1-9][0-9]*$/.test(userId) || !/^[1-9][0-9]*$/.test(projectId)) return null;
        return userId + ':' + projectId;
    }

    function draftKey(form) {
        var scope = draftScope();
        var status = form.querySelector('input[name="status"]');
        if (!scope || !status) return null;
        return 'ttm_quick_add:v2:' + scope + ':' + status.value;
    }

    function listForm() {
        return document.getElementById('task-create-form');
    }

    function listDraftKey() {
        var scope = draftScope();
        return scope ? 'ttm_list_draft:v2:' + scope : null;
    }

    function readListDraft(form) {
        var draft = {};
        ['title', 'description', 'priority', 'due_date', 'assignee'].forEach(function (name) {
            var field = form.querySelector('[name="' + name + '"]');
            if (field) draft[name] = field.value;
        });
        return draft;
    }

    function showListDraft(form, draft) {
        Object.keys(readListDraft(form)).forEach(function (name) {
            var field = form.querySelector('[name="' + name + '"]');
            if (!draft || typeof draft[name] !== 'string') return;
            // Keep the new server-side allowed choices (membership can change).
            if (field.options && !Array.from(field.options).some(function (option) {
                return option.value === draft[name];
            })) return;
            field.value = draft[name];
        });
    }

    function preserveListDraft() {
        var form = listForm();
        if (!form) return true;
        var draft = readListDraft(form);
        var dirty = Object.keys(draft).some(function (name) {
            var field = form.querySelector('[name="' + name + '"]');
            if (field.options) {
                var defaults = Array.from(field.options).filter(function (option) { return option.defaultSelected; });
                var initial = defaults.length ? defaults[0].value : field.options[0].value;
                return field.value !== initial;
            }
            return field.value !== field.defaultValue;
        });
        if (!dirty) return true;
        try {
            var key = listDraftKey();
            if (!key) return false;
            sessionStorage.setItem(key, JSON.stringify(draft));
            return true;
        } catch (e) {
            return false;
        }
    }

    function readQuickAddDraft(form) {
        var title = form.querySelector('.quick-add-title-input');
        var priority = form.querySelector('select[name="priority"]');
        return {title: title ? title.value : '', priority: priority ? priority.value : 'medium'};
    }

    function sameDraft(a, b) {
        return a.title === b.title && a.priority === b.priority;
    }

    function showQuickAddDraft(form, draft) {
        var title = form.querySelector('.quick-add-title-input');
        if (!draft || typeof draft.title !== 'string' || !title) return false;
        title.value = draft.title;
        var priority = form.querySelector('select[name="priority"]');
        if (priority && ['low', 'medium', 'high'].indexOf(draft.priority) !== -1) {
            priority.value = draft.priority;
        }
        form.closest('.kanban-quick-add-form').classList.remove('d-none');
        var status = form.querySelector('input[name="status"]');
        var toggle = status && document.querySelector('.btn-toggle-quick-add[data-status="' + status.value + '"]');
        if (toggle) toggle.classList.add('d-none');
        return true;
    }

    function preserveDraft(form) {
        var draft = readQuickAddDraft(form);
        if (!draft.title) return true;
        var key = draftKey(form);
        if (!key) return false;
        try {
            sessionStorage.setItem(key, JSON.stringify(draft));
            return true;
        } catch (e) {
            return false;
        }
    }

    function restoreDrafts() {
        var form = listForm();
        var key = listDraftKey();
        if (form && key) {
            try {
                var draft = JSON.parse(sessionStorage.getItem(key) || 'null');
                if (draft) {
                    showListDraft(form, draft);
                    var panel = document.getElementById('task-create-panel');
                    if (panel) panel.open = true;
                    sessionStorage.removeItem(key);
                }
            } catch (e) { /* storage disabled */ }
        }
        document.querySelectorAll('.kanban-quick-add-form form').forEach(function (form) {
            var key = draftKey(form);
            if (!key) return;
            try {
                var saved = JSON.parse(sessionStorage.getItem(key) || 'null');
                if (showQuickAddDraft(form, saved)) sessionStorage.removeItem(key);
            } catch (e) {
                // Storage may be disabled; avoid touching the server or throwing.
            }
        });
    }

    // A board refresh replaces the entire set of forms. Preserve all visible
    // drafts until their exact submission is acknowledged, including in-flight ones.
    function captureBoardDrafts() {
        boardDrafts.clear();
        var form = listForm();
        var key = listDraftKey();
        var panel = document.getElementById('task-create-panel');
        listDraft = form && key ? {key: key, fields: readListDraft(form), open: Boolean(panel && panel.open)} : null;
        document.querySelectorAll('.kanban-quick-add-form form').forEach(function (form) {
            var key = draftKey(form);
            var draft = readQuickAddDraft(form);
            if (key && draft.title && (openingDraftForms.has(form) ||
                !form.closest('.kanban-quick-add-form').classList.contains('d-none'))) {
                boardDrafts.set(key, draft);
            }
        });
    }

    function restoreBoardDrafts() {
        var form = listForm();
        if (form && listDraft && listDraft.key === listDraftKey()) {
            showListDraft(form, listDraft.fields);
            var panel = document.getElementById('task-create-panel');
            if (panel && listDraft.open) panel.open = true;
        }
        listDraft = null;
        document.querySelectorAll('.kanban-quick-add-form form').forEach(function (form) {
            var draft = boardDrafts.get(draftKey(form));
            if (draft) {
                showQuickAddDraft(form, draft);
                openingDraftForms.add(form);
            }
        });
        boardDrafts.clear();
    }

    function quickAddForm(elt) {
        return elt && elt.closest('.kanban-quick-add-form') && elt.closest('form');
    }

    function liveQuickAddForm(pending) {
        if (!pending.key) return pending.form;
        return Array.from(document.querySelectorAll('.kanban-quick-add-form form')).find(function (form) {
            return draftKey(form) === pending.key;
        }) || pending.form;
    }

    function preserveRedirectDraft(evt) {
        var xhr = evt.detail.xhr;
        if (!xhr || !xhr.getResponseHeader('HX-Redirect')) return;
        var success = preserveListDraft();
        document.querySelectorAll('.kanban-quick-add-form form').forEach(function (form) {
            if (!preserveDraft(form)) success = false;
        });
        if (!success) {
            // When storage is unavailable, keep every unsaved draft on this page.
            evt.preventDefault();
            showToast(tr('drafts_expired', 'Session expired. Copy your unsaved task drafts before signing in again.'), 'danger');
        }
    }

    function finishQuickAdd(xhr) {
        var pending = xhr && pendingQuickAdds.get(xhr);
        if (!pending) return;
        pendingQuickAdds.delete(xhr);
        if (pendingQuickAddKeys.get(pending.key) === xhr) pendingQuickAddKeys.delete(pending.key);
        if (pending.redirectHandler) {
            pending.form.removeEventListener('htmx:beforeOnLoad', pending.redirectHandler);
        }
        if (xhr.status < 200 || xhr.status >= 300 || xhr.getResponseHeader('HX-Redirect') ||
            xhr.getResponseHeader('X-TTM-Task-Created') !== 'true') {
            finishBoardWrite();
            return;
        }

        confirmBoardWrite();
        syncTaskResultCount();
        // The source form may have disappeared in an outer board swap. Clear the
        // replacement only if it still contains the acknowledged title AND priority.
        var form = liveQuickAddForm(pending);
        var captured = boardDrafts.get(pending.key);
        if (captured && sameDraft(captured, pending.draft)) boardDrafts.delete(pending.key);
        var detached = pending.form.isConnected === false;
        if (!sameDraft(readQuickAddDraft(form), pending.draft)) {
            if (detached) requestBoardRefresh();
            finishBoardWrite();
            return;
        }
        try { if (pending.key) sessionStorage.removeItem(pending.key); } catch (e) { /* storage disabled */ }
        openingDraftForms.delete(form);
        var titleInput = form.querySelector('.quick-add-title-input');
        if (titleInput) titleInput.value = '';
        var container = form.closest('.kanban-quick-add-form');
        if (container) container.classList.add('d-none');
        var status = form.querySelector('input[name="status"]');
        var toggleBtn = status && document.querySelector('.btn-toggle-quick-add[data-status="' + status.value + '"]');
        if (toggleBtn) toggleBtn.classList.remove('d-none');
        if (detached) requestBoardRefresh();
        finishBoardWrite();
    }

    // Status links share an exact task id across list/board renderings. Reject a
    // second write until the first response settles, even if a filter swap
    // replaces the originating dropdown in the meantime.
    function trackStatusChange(evt) {
        var source = evt.detail.elt;
        var xhr = evt.detail.xhr;
        var id = source && source.getAttribute && source.getAttribute('data-ttm-status-task');
        if (!id || !xhr) return false;
        if (pendingStatusChanges.has(id)) {
            evt.preventDefault();
            showToast(tr('pending_status', 'Status update is still pending. Try again after it completes.'), 'warning');
            return true;
        }
        var dropdown = source.closest('.dropdown');
        var disabledButtons = dropdown ? Array.from(dropdown.querySelectorAll('button')).filter(function (button) {
            return !button.disabled;
        }) : [];
        disabledButtons.forEach(function (button) { button.disabled = true; });
        pendingStatusChanges.set(id, xhr);
        beginBoardWrite();
        var detached = false;
        var confirmed = false;
        function confirmStatusWrite() {
            if (!confirmed && xhr.status >= 200 && xhr.status < 300 &&
                !xhr.getResponseHeader('HX-Redirect')) {
                confirmed = true;
                confirmBoardWrite();
            }
        }
        function beforeLoad(event) {
            if (event.detail.xhr !== xhr) return;
            confirmStatusWrite();
            detached = source.isConnected === false;
            if (detached) preserveRedirectDraft(event);
        }
        function complete() {
            if (pendingStatusChanges.get(id) !== xhr) return;
            pendingStatusChanges.delete(id);
            confirmStatusWrite();
            source.removeEventListener('htmx:beforeOnLoad', beforeLoad);
            disabledButtons.forEach(function (button) { button.disabled = false; });
            if (detached && xhr.status >= 200 && xhr.status < 300 &&
                !xhr.getResponseHeader('HX-Redirect')) requestBoardRefresh();
            finishBoardWrite();
        }
        source.addEventListener('htmx:beforeOnLoad', beforeLoad);
        xhr.addEventListener('loadend', complete, {once: true});
        return true;
    }

    // Column totals are authoritative server-rendered counters (including OOB
    // updates after quick-create). Reconcile the overview without a new GET.
    function syncTaskResultCount() {
        var result = document.getElementById('task-result-count');
        if (!result) return;
        var counts = ['todo', 'in_progress', 'done'].map(function (status) {
            var badge = document.getElementById('column-count-' + status);
            return badge ? Number(badge.textContent.trim()) : NaN;
        });
        if (counts.some(function (count) { return !Number.isInteger(count) || count < 0; })) return;
        var total = counts.reduce(function (a, b) { return a + b; }, 0);
        var language = document.documentElement ? document.documentElement.lang : 'en';
        var category = new Intl.PluralRules(language || 'en').select(total);
        var key = category === 'one' ? 'result_one' : category === 'few' ? 'result_few' : 'result_many';
        var text = tr(key, total === 1 ? '%(count)s task found' : '%(count)s tasks found')
            .replace('%(count)s', String(total));
        if (result.textContent !== text) result.textContent = text;
    }

    // 4. Main Init
    function initKanban() {
        applyViewPreference();
        initSortable();
        checkEmptyPlaceholders();
        checkAndDeduplicateCards();
        syncTaskResultCount();
    }

    // Global event listeners
    document.addEventListener('DOMContentLoaded', function () {
        initKanban();
        restoreDrafts();
    });

    document.addEventListener('htmx:beforeSwap', function (evt) {
        if (rejectStaleBoardRead(evt)) return;
        var target = evt.detail.target;
        if (target && target.id === 'tasks-view-container' && evt.detail.shouldSwap !== false) {
            captureBoardDrafts();
        }
    });

    document.addEventListener('htmx:afterSwap', function (evt) {
        var target = evt.detail.target;
        if (target && (target.id === 'tasks-view-container' || target.id === 'task-list-container' || target.closest('#kanban-board-view'))) {
            if (target.id === 'tasks-view-container') restoreBoardDrafts();
            initKanban();
        }
    });

    // Restore form values synchronously on swap so even a second swap before
    // HTMX's settle delay cannot capture empty fields. After settling, reapply
    // the preferred view and open state using current values, never the older snapshot.
    document.addEventListener('htmx:afterSettle', function (evt) {
        var target = evt.detail.target;
        if (!target || target.id !== 'tasks-view-container') return;
        applyViewPreference();
        syncTaskResultCount();
        document.querySelectorAll('.kanban-quick-add-form form').forEach(function (form) {
            if (!openingDraftForms.has(form)) return;
            openingDraftForms.delete(form);
            var draft = readQuickAddDraft(form);
            if (draft.title) showQuickAddDraft(form, draft);
        });
    });

    document.addEventListener('htmx:beforeRequest', function (evt) {
        trackBoardRead(evt.detail);
        if (trackStatusChange(evt)) return;
        var form = quickAddForm(evt.detail.elt);
        var xhr = evt.detail.xhr;
        if (!form || !xhr) return;
        var key = draftKey(form);
        if (key && pendingQuickAddKeys.has(key)) {
            evt.preventDefault();
            showToast(tr('pending_create', 'Task creation is still pending. Wait for its result before submitting again.'), 'warning');
            return;
        }
        var pending = {form: form, key: key, draft: readQuickAddDraft(form)};
        pendingQuickAdds.set(xhr, pending);
        beginBoardWrite();
        if (key) pendingQuickAddKeys.set(key, xhr);
        // If a board swap detaches the initiating form, HTMX's error/abort
        // events may no longer bubble to document. XHR still reports loadend.
        if (typeof xhr.addEventListener === 'function') {
            xhr.addEventListener('loadend', function () { finishQuickAdd(xhr); }, {once: true});
        }
        if (typeof form.addEventListener === 'function') {
            pending.redirectHandler = function (redirectEvt) {
                if (!form.isConnected && redirectEvt.detail.xhr === xhr) preserveRedirectDraft(redirectEvt);
            };
            form.addEventListener('htmx:beforeOnLoad', pending.redirectHandler);
        }
    });

    // beforeOnLoad runs before HTMX processes HX-Redirect and navigates away.
    document.addEventListener('htmx:beforeOnLoad', preserveRedirectDraft);

    // Only the explicit commit acknowledgment may clear the quick-create form.
    // A login HX-Redirect is a 200 response; filtered creations may be empty 200s.
    document.addEventListener('htmx:afterRequest', function (evt) {
        finishQuickAdd(evt.detail.xhr);
    });

    // View Switcher clicks
    document.addEventListener('click', function (e) {
        var btn = e.target.closest('#task-view-switcher button');
        if (btn) {
            var view = btn.getAttribute('data-view');
            if (view) {
                setViewMode(view, true);
            }
            return;
        }

        // Toggle Quick Add form
        var toggleQuickAdd = e.target.closest('.btn-toggle-quick-add');
        if (toggleQuickAdd) {
            var st = toggleQuickAdd.getAttribute('data-status');
            var formEl = document.getElementById('quick-add-form-' + st);
            if (formEl) {
                formEl.classList.remove('d-none');
                toggleQuickAdd.classList.add('d-none');
                var input = formEl.querySelector('.quick-add-title-input');
                if (input) {
                    input.focus();
                }
            }
            return;
        }

        // Cancel Quick Add form
        var cancelQuickAdd = e.target.closest('.btn-cancel-quick-add');
        if (cancelQuickAdd) {
            var cancelStatus = cancelQuickAdd.getAttribute('data-status');
            var formBox = document.getElementById('quick-add-form-' + cancelStatus);
            if (formBox) {
                formBox.classList.add('d-none');
                var form = formBox.querySelector('form');
                if (form) openingDraftForms.delete(form);
                var btnShow = document.querySelector('.btn-toggle-quick-add[data-status="' + cancelStatus + '"]');
                if (btnShow) {
                    btnShow.classList.remove('d-none');
                }
            }
            return;
        }
    });
})();
