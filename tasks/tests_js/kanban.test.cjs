const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '../../static/js/kanban.js'), 'utf8');
function storage(initial = {}) {
    const values = new Map(Object.entries(initial));
    return {
        getItem: key => values.get(key) ?? null,
        setItem: (key, value) => values.set(key, String(value)),
        removeItem: key => values.delete(key),
    };
}
function classes(...initial) {
    const set = new Set(initial);
    return {add: value => set.add(value), remove: value => set.delete(value), contains: value => set.has(value)};
}
function fixture({view = 'list', userId = '7', savedSession = storage()} = {}) {
    const events = {};
    const requests = [];
    const toasts = [];
    const ids = {};
    const bare = (id, ...classNames) => ({id, classList: classes(...classNames), closest: () => null});
    ids['tasks-view-container'] = {...bare('tasks-view-container'), getAttribute: () => userId};
    ids['task-list-view'] = bare('task-list-view', 'd-none');
    ids['kanban-board-view'] = bare('kanban-board-view');
    ids['view-mode-board-btn'] = bare('view-mode-board-btn');
    ids['view-mode-list-btn'] = bare('view-mode-list-btn');
    ids['task-list-container'] = bare('task-list-container');
    ids['task-filter-form'] = {
        ...bare('task-filter-form'),
        getAttribute: () => '/workspace/project/tasks/',
    };
    const bowl = bare('quick-add-form-todo');
    const toggle = bare('toggle-todo', 'd-none');
    const title = {value: 'Draft task'};
    const priority = {value: 'high'};
    const status = {value: 'todo'};
    const form = {
        closest: selector => selector === 'form' ? form : (selector === '.kanban-quick-add-form' ? bowl : null),
        querySelector: selector => ({'.quick-add-title-input': title, 'select[name="priority"]': priority, 'input[name="status"]': status}[selector]),
    };
    const document = {
        getElementById: id => ids[id] || null,
        querySelector: selector => selector.startsWith('.btn-toggle-quick-add') ? toggle : null,
        querySelectorAll: selector => selector === '.kanban-quick-add-form form' ? [form] : [],
        addEventListener: (name, fn) => (events[name] ||= []).push(fn),
    };
    const localStorage = storage({['ttm_task_view_' + userId]: view});
    vm.runInNewContext(source, {
        document, localStorage, sessionStorage: savedSession,
        window: {location: {pathname: '/workspace/project/tasks/'},
            htmx: {ajax: (...args) => {requests.push(args);}},
            ttm: {showToast: (...args) => toasts.push(args)}},
        URLSearchParams, FormData: class {entries() {return []; } [Symbol.iterator]() {return this.entries()[Symbol.iterator]();}},
    });
    function emit(name, event = {}) {for (const handler of events[name] || []) handler(event);}
    function clickView(mode) {
        emit('click', {target: {closest: sel => sel === '#task-view-switcher button' ? {getAttribute: () => mode} : null}});
    }
    function response(headers, statusCode = 200) {
        const xhr = {status: statusCode, getResponseHeader: name => headers[name] || null};
        const detail = {elt: form, xhr};
        emit('htmx:beforeOnLoad', {detail, preventDefault: () => {}});
        emit('htmx:afterRequest', {detail});
    }
    return {emit, clickView, response, ids, requests, form, title, priority, bowl, toggle, savedSession, toasts};
}

test('initial List view and HTMX swaps never trigger another List GET', () => {
    const f = fixture();
    f.emit('DOMContentLoaded');
    f.emit('htmx:afterSwap', {detail: {target: f.ids['task-list-container']}});
    f.emit('htmx:afterSwap', {detail: {target: f.ids['tasks-view-container']}});
    assert.equal(f.requests.length, 0);
    f.clickView('board');
    f.clickView('list');
    assert.equal(f.requests.length, 1);
    f.emit('htmx:afterSwap', {detail: {target: f.ids['task-list-container']}});
    f.clickView('list');
    assert.equal(f.requests.length, 1);
});

test('expired login redirect preserves same-user draft; only committed response clears it', () => {
    const f = fixture({view: 'board'});
    f.emit('DOMContentLoaded');
    f.response({'HX-Redirect': '/accounts/login/?next=/workspace/project/tasks/'});
    assert.equal(f.title.value, 'Draft task');
    assert.equal(f.bowl.classList.contains('d-none'), false);
    f.response({}, 200);
    assert.equal(f.title.value, 'Draft task');
    f.response({}, 400);
    assert.equal(f.title.value, 'Draft task');

    const otherAccount = fixture({view: 'board', userId: '8', savedSession: f.savedSession});
    otherAccount.title.value = '';
    otherAccount.emit('DOMContentLoaded');
    assert.equal(otherAccount.title.value, '');

    const reloaded = fixture({view: 'board', savedSession: f.savedSession});
    reloaded.title.value = '';
    reloaded.priority.value = 'medium';
    reloaded.bowl.classList.add('d-none');
    reloaded.emit('DOMContentLoaded');
    assert.equal(reloaded.title.value, 'Draft task');
    assert.equal(reloaded.priority.value, 'high');
    assert.equal(reloaded.bowl.classList.contains('d-none'), false);
    reloaded.response({'X-TTM-Task-Created': 'true'});
    assert.equal(reloaded.title.value, '');
    assert.equal(reloaded.bowl.classList.contains('d-none'), true);
});
