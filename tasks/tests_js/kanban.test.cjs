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
    function makeQuickForm(initialTitle = 'Draft task', initialPriority = 'high', hidden = false) {
        const bowl = bare('quick-add-form-todo', ...(hidden ? ['d-none'] : []));
        const toggle = bare('toggle-todo', ...(hidden ? [] : ['d-none']));
        const title = {value: initialTitle};
        const priority = {value: initialPriority};
        const status = {value: 'todo'};
        const form = {
            closest: selector => selector === 'form' ? form : (selector === '.kanban-quick-add-form' ? bowl : null),
            querySelector: selector => ({'.quick-add-title-input': title, 'select[name="priority"]': priority, 'input[name="status"]': status}[selector]),
        };
        return {form, title, priority, bowl, toggle};
    }
    let active = makeQuickForm();
    const initial = active;
    const document = {
        getElementById: id => ids[id] || null,
        querySelector: selector => selector.startsWith('.btn-toggle-quick-add') ? active.toggle : null,
        querySelectorAll: selector => selector === '.kanban-quick-add-form form' ? [active.form] : [],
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
    function beginResponse(headers, statusCode = 200) {
        const xhrEvents = {};
        const xhr = {status: statusCode, getResponseHeader: name => headers[name] || null,
            addEventListener: (name, fn) => (xhrEvents[name] ||= []).push(fn)};
        const detail = {elt: active.form, xhr};
        let cancelled = false;
        emit('htmx:beforeRequest', {detail, preventDefault: () => {cancelled = true;}});
        const finish = ({nativeOnly = false} = {}) => {
            if (cancelled) return;
            if (!nativeOnly) {
                emit('htmx:beforeOnLoad', {detail, preventDefault: () => {}});
                emit('htmx:afterRequest', {detail});
            }
            for (const fn of xhrEvents.loadend || []) fn();
        };
        finish.cancelled = cancelled;
        return finish;
    }
    function response(headers, statusCode = 200) {beginResponse(headers, statusCode)();}
    function replaceQuickForm() {
        const detail = {target: ids['tasks-view-container'], shouldSwap: true};
        emit('htmx:beforeSwap', {detail});
        active = makeQuickForm('', 'medium', true);
        emit('htmx:afterSwap', {detail});
        emit('htmx:afterSettle', {detail});
        return active;
    }
    return {emit, clickView, response, beginResponse, replaceQuickForm, ids, requests, ...initial, savedSession, toasts};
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

test('acknowledged quick add leaves title/priority edited after submit untouched', () => {
    const f = fixture({view: 'board'});
    f.emit('DOMContentLoaded');
    const finish = f.beginResponse({'X-TTM-Task-Created': 'true'});
    f.title.value = 'Next task';
    f.priority.value = 'low';
    finish();
    assert.equal(f.title.value, 'Next task');
    assert.equal(f.priority.value, 'low');
    assert.equal(f.bowl.classList.contains('d-none'), false);
    const finishPriorityOnly = f.beginResponse({'X-TTM-Task-Created': 'true'});
    f.priority.value = 'high';
    finishPriorityOnly();
    assert.equal(f.title.value, 'Next task');
    assert.equal(f.priority.value, 'high');
    f.response({'X-TTM-Task-Created': 'true'});
    assert.equal(f.title.value, '');
    assert.ok(f.bowl.classList.contains('d-none'));
});

test('outer board replacement retains a pending draft on abort and blocks duplicate submission', () => {
    const f = fixture({view: 'board'});
    f.emit('DOMContentLoaded');
    const abort = f.beginResponse({}, 0);
    const replacement = f.replaceQuickForm();
    assert.equal(replacement.title.value, 'Draft task');
    assert.equal(replacement.priority.value, 'high');
    assert.equal(replacement.bowl.classList.contains('d-none'), false);
    assert.equal(f.beginResponse({'X-TTM-Task-Created': 'true'}).cancelled, true);
    // A detached source may emit only the native XHR loadend, not a document event.
    abort({nativeOnly: true});
    assert.equal(replacement.title.value, 'Draft task');
    assert.equal(replacement.priority.value, 'high');
    const retry = f.beginResponse({'X-TTM-Task-Created': 'true'});
    assert.equal(retry.cancelled, false);
    retry();
    assert.equal(replacement.title.value, '');
    assert.ok(replacement.bowl.classList.contains('d-none'));
});

test('outer board replacement clears only the exact acknowledged snapshot', () => {
    for (const editAfterSwap of [false, true]) {
        const f = fixture({view: 'board'});
        f.emit('DOMContentLoaded');
        const finish = f.beginResponse({'X-TTM-Task-Created': 'true'});
        const replacement = f.replaceQuickForm();
        assert.equal(replacement.title.value, 'Draft task');
        if (editAfterSwap) {
            replacement.title.value = 'New draft';
            replacement.priority.value = 'low';
        }
        finish({nativeOnly: true});
        assert.equal(replacement.title.value, editAfterSwap ? 'New draft' : '');
        assert.equal(replacement.bowl.classList.contains('d-none'), !editAfterSwap);
        if (editAfterSwap) assert.equal(replacement.priority.value, 'low');
    }
});

// Exercise the real Sortable callback and fetch promise with a small DOM model,
// including the persistent placeholder and separate counts in all columns.
function dragFixture({statusCode = 200, returnedId = 2, filters = {}} = {}) {
    const ids = {};
    const events = {};
    const requests = [];
    const refreshes = [];
    const toasts = [];
    const callbacks = {};
    const statuses = ['todo', 'in_progress', 'done'];
    const make = (id, attrs = {}, ...classNames) => ({
        id, classList: classes(...classNames), attrs: {...attrs},
        closest: () => null,
        getAttribute(name) {return this.attrs[name] ?? null;},
        setAttribute(name, value) {this.attrs[name] = value;},
        removeAttribute(name) {delete this.attrs[name];},
        querySelector: () => null, querySelectorAll: () => [],
        remove() {
            if (this.parent) {
                this.parent.children.splice(this.parent.children.indexOf(this), 1);
                this.parent = null;
            }
        },
    });
    const card = id => make('kanban-card-' + id, {'data-task-id': String(id), 'data-status-url': '/task/status/'}, 'kanban-card');
    const a=card(1), b=card(2), c=card(3);
    ids['tasks-view-container'] = make('tasks-view-container', {'data-user-id': '7'});
    ['kanban-board-view','task-list-view','view-mode-board-btn','view-mode-list-btn'].forEach(id => ids[id] = make(id));
    ids['task-filter-form'] = {
        ...make('task-filter-form'),
        querySelector(selector) {
            if (selector === 'select[name="status"]') return {value: filters.status || ''};
            if (selector === 'select[name="is_overdue"]') return {value: filters.is_overdue || ''};
            return null;
        },
    };
    statuses.forEach(status => {
        const empty=make('kanban-empty-'+status, {}, 'kanban-empty-placeholder');
        ids[empty.id]=empty;
        const list=make('kanban-cards-'+status, {'data-status':status});
        list.children=[];
        list.appendChild=function(el) {el.remove(); this.children.push(el); el.parent=this;};
        list.insertBefore=function(el, ref) {el.remove(); this.children.splice(this.children.indexOf(ref),0,el); el.parent=this;};
        list.querySelectorAll=function(selector) {return this.children.filter(el=>selector === '.kanban-card' && el.classList.contains('kanban-card'));};
        list.appendChild(empty);
        ids[list.id]=list;
        let badgeText = status === 'todo' ? '3' : '0';
        ids['column-count-'+status]={get textContent(){return badgeText;},set textContent(value){badgeText=String(value);}};
    });
    const from = ids['kanban-cards-todo'];
    const to = ids['kanban-cards-done'];
    [a,b,c].forEach(el => from.appendChild(el));
    const document = {
        body: make('body'), cookie: '',
        getElementById: id => ids[id] || null,
        querySelector: () => null,
        querySelectorAll: selector => selector === '.kanban-cards-list' ? statuses.map(st=>ids['kanban-cards-'+st]) : [],
        addEventListener: (name, fn) => (events[name] ||= []).push(fn),
    };
    vm.runInNewContext(source, {
        document, localStorage: storage(), sessionStorage: storage(),
        window: {location:{pathname:'/task/'},
            htmx:{trigger: (...args)=>refreshes.push(args)},
            ttm:{showToast:(...args)=>toasts.push(args)}},
        URLSearchParams, FormData: class {entries() {return Object.entries(filters)[Symbol.iterator]();}},
        Sortable:{create: (el,opts) => {callbacks[el.id]=opts; return {destroy(){}};}},
        fetch: (url, opts) => {
            requests.push({url,opts});
            return Promise.resolve({status:statusCode, ok:statusCode>=200 && statusCode<300,
                headers:{get:()=> 'application/json'},
                json:()=>Promise.resolve({success:true,task_id:returnedId,status:'done'}),
                text:()=>Promise.resolve('Rejected')});
        },
    });
    for (const fn of events.DOMContentLoaded || []) fn();
    async function move() {
        to.appendChild(b);
        callbacks[from.id].onEnd({item:b,from,to,oldIndex:2,newIndex:1});
        await new Promise(resolve=>setImmediate(resolve));
    }
    const cardIds = list => list.children.map(el=>el.id);
    const count = status => Number(ids['column-count-'+status].textContent);
    return {move,from,to,cardIds,count,requests,refreshes,toasts,b,ids};
}

test('wrong response ID and stale HTTP response both roll back exact original order', async () => {
    for (const options of [{returnedId:99}, {statusCode:404}, {statusCode:409}]) {
        const f=dragFixture(options);
        await f.move();
        assert.equal(new URLSearchParams(f.requests[0].opts.body).get('task_id'),'2');
        assert.deepEqual(f.cardIds(f.from),['kanban-empty-todo','kanban-card-1','kanban-card-2','kanban-card-3']);
        assert.deepEqual(f.cardIds(f.to),['kanban-empty-done']);
        assert.equal(f.count('todo'),3);
        assert.equal(f.count('done'),0);
        assert.equal(f.refreshes.length,1);
        assert.match(f.toasts[0][0],/no longer matches/);
    }
});

test('confirmed status and overdue filters remove newly hidden card and reconcile counts', async () => {
    for (const filters of [{status:'todo'}, {is_overdue:'true'}, {is_overdue:'false'}]) {
        const f=dragFixture({filters});
        await f.move();
        assert.deepEqual(f.cardIds(f.from),['kanban-empty-todo','kanban-card-1','kanban-card-3']);
        assert.deepEqual(f.cardIds(f.to),['kanban-empty-done']);
        assert.equal(f.count('todo'),2);
        assert.equal(f.count('done'),0);
        assert.equal(f.ids['kanban-empty-done'].classList.contains('d-none'),false);
        assert.equal(f.refreshes.length,1);
    }
    const f=dragFixture();
    await f.move();
    assert.deepEqual(f.cardIds(f.to),['kanban-empty-done','kanban-card-2']);
    assert.equal(f.count('todo'),2);
    assert.equal(f.count('done'),1);
    assert.equal(f.refreshes.length,0);
});
