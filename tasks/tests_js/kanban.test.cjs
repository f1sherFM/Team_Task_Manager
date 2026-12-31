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
function fixture({view = 'list', userId = '7', projectId = '31', savedSession = storage(), multiple = false,
    localStorageOverride = null, locale = 'en', translations = {}} = {}) {
    const events = {};
    const requests = [];
    const toasts = [];
    const refreshes = [];
    const ids = {};
    const bare = (id, ...classNames) => ({id, classList: classes(...classNames), closest: () => null, setAttribute(name, value) { this[name] = value; }});
    ids['tasks-view-container'] = {...bare('tasks-view-container'),
        getAttribute: name => ({'data-user-id':userId, 'data-project-id':projectId}[name] ?? null)};
    ids['task-list-view'] = bare('task-list-view', 'd-none');
    ids['kanban-board-view'] = bare('kanban-board-view');
    ids['view-mode-board-btn'] = bare('view-mode-board-btn');
    ids['view-mode-list-btn'] = bare('view-mode-list-btn');
    ids['task-list-container'] = bare('task-list-container');
    ids['task-filter-form'] = {
        ...bare('task-filter-form'),
        getAttribute: () => '/workspace/project/tasks/',
    };
    function makeQuickForm(initialTitle = 'Draft task', initialPriority = 'high', hidden = false, statusValue = 'todo') {
        const bowl = bare('quick-add-form-todo', ...(hidden ? ['d-none'] : []));
        const toggle = bare('toggle-todo', ...(hidden ? [] : ['d-none']));
        const title = {value: initialTitle};
        const priority = {value: initialPriority};
        const status = {value: statusValue};
        const form = {
            isConnected: true,
            closest: selector => selector === 'form' ? form : (selector === '.kanban-quick-add-form' ? bowl : null),
            querySelector: selector => ({'.quick-add-title-input': title, 'select[name="priority"]': priority, 'input[name="status"]': status}[selector]),
        };
        return {form, title, priority, bowl, toggle};
    }
    let active = makeQuickForm();
    const initial = active;
    const done = multiple ? makeQuickForm('Done draft', 'low', false, 'done') : null;
    function makeListForm() {
        const fields = Object.fromEntries(['title', 'description', 'priority', 'due_date', 'assignee'].map(
            name => [name, {value: '', defaultValue: ''}]));
        const form = {querySelector: selector => fields[selector.slice(7, -2)]};
        return {form, fields};
    }
    let list = makeListForm();
    ids['task-create-form'] = list.form;
    const document = {
        documentElement: {lang: locale},
        getElementById: id => ids[id] || null,
        querySelector: selector => selector.includes('done') && done ? done.toggle : selector.startsWith('.btn-toggle-quick-add') ? active.toggle : null,
        querySelectorAll: selector => selector === '.kanban-quick-add-form form' ? [active.form, ...(done ? [done.form] : [])] : [],
        addEventListener: (name, fn) => (events[name] ||= []).push(fn),
    };
    const localStorage = localStorageOverride || storage({['ttm_task_view_' + userId]: view});
    vm.runInNewContext(source, {
        document, localStorage, sessionStorage: savedSession,
        window: {location: {pathname: '/workspace/project/tasks/'},
            htmx: {ajax: (...args) => {requests.push(args);}, trigger: (...args) => refreshes.push(args)},
            ttm: {showToast: (...args) => toasts.push(args), translate: (key, fallback) => translations[key] || fallback}},
        setTimeout, URLSearchParams, FormData: class {entries() {return []; } [Symbol.iterator]() {return this.entries()[Symbol.iterator]();}},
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
    function replaceQuickForm({settle = true} = {}) {
        const detail = {target: ids['tasks-view-container'], shouldSwap: true};
        emit('htmx:beforeSwap', {detail});
        active.form.isConnected = false;
        active = makeQuickForm('', 'medium', true);
        list = makeListForm();
        ids['task-create-form'] = list.form;
        emit('htmx:afterSwap', {detail});
        if (settle) emit('htmx:afterSettle', {detail});
        return active;
    }
    return {emit, clickView, response, beginResponse, replaceQuickForm, ids, requests, ...initial, savedSession, toasts, refreshes, done, get listFields() {return list.fields;}};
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

test('settling id-matched server classes cannot override the selected List view', () => {
    const f = fixture({view: 'list'});
    f.emit('DOMContentLoaded');
    f.emit('htmx:afterSwap', {detail: {target: f.ids['tasks-view-container']}});
    // HTMX applies id-matched server attributes after its settle delay.
    f.ids['kanban-board-view'].classList.remove('d-none');
    f.ids['task-list-view'].classList.add('d-none');
    f.ids['view-mode-board-btn'].classList.add('active');
    f.ids['view-mode-list-btn'].classList.remove('active');
    f.emit('htmx:afterSettle', {detail: {target: f.ids['tasks-view-container']}});
    assert.equal(f.ids['kanban-board-view'].classList.contains('d-none'), true);
    assert.equal(f.ids['task-list-view'].classList.contains('d-none'), false);
    assert.equal(f.ids['view-mode-list-btn'].classList.contains('active'), true);
    assert.equal(f.ids['view-mode-board-btn'].classList.contains('active'), false);
    assert.equal(f.ids['view-mode-list-btn']['aria-pressed'], 'true');
    assert.equal(f.ids['view-mode-board-btn']['aria-pressed'], 'false');
    assert.equal(f.requests.length, 0);
});

test('blocked view storage preserves in-memory switching and draft recovery', () => {
    const blocked = {
        getItem() {throw new Error('SecurityError');},
        setItem() {throw new Error('SecurityError');},
    };
    const f = fixture({localStorageOverride: blocked, savedSession: storage({
        'ttm_quick_add:v2:7:31:todo': JSON.stringify({title: 'Recovered', priority: 'high'}),
    })});
    f.emit('DOMContentLoaded');
    assert.equal(f.ids['task-list-view'].classList.contains('d-none'), true);
    assert.equal(f.title.value, 'Recovered');
    f.clickView('list');
    assert.equal(f.requests.length, 1);
    f.emit('htmx:afterSwap', {detail: {target: f.ids['tasks-view-container']}});
    assert.equal(f.ids['task-list-view'].classList.contains('d-none'), false);
    assert.equal(f.requests.length, 1);
    f.clickView('board');
    assert.equal(f.ids['task-list-view'].classList.contains('d-none'), true);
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

test('reused project path never restores another project or legacy URL drafts', () => {
    const savedSession = storage({
        'ttm_quick_add:7:/workspace/project/tasks/:todo': JSON.stringify({title: 'Legacy', priority: 'high'}),
        'ttm_list_draft:7:/workspace/project/tasks/': JSON.stringify({title: 'Legacy list'}),
    });
    const first = fixture({view: 'board', projectId: '31', savedSession, multiple: true});
    first.emit('DOMContentLoaded');
    assert.equal(first.title.value, 'Draft task');
    assert.equal(first.listFields.title.value, '');
    first.listFields.title.value = 'Original list title';
    first.listFields.description.value = 'Original description';
    first.response({'HX-Redirect': '/accounts/login/'});

    const replacement = fixture({view: 'board', projectId: '32', savedSession});
    replacement.title.value = '';
    replacement.emit('DOMContentLoaded');
    assert.equal(replacement.title.value, '');
    assert.equal(replacement.listFields.title.value, '');
    assert.equal(replacement.listFields.description.value, '');

    const oldProject = fixture({view: 'board', projectId: '31', savedSession, multiple: true});
    oldProject.title.value = '';
    oldProject.done.title.value = '';
    oldProject.emit('DOMContentLoaded');
    assert.equal(oldProject.title.value, 'Draft task');
    assert.equal(oldProject.done.title.value, 'Done draft');
    assert.equal(oldProject.listFields.title.value, 'Original list title');
    assert.equal(oldProject.listFields.description.value, 'Original description');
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
        assert.equal(f.refreshes.length, 1);
        assert.equal(replacement.title.value, editAfterSwap ? 'New draft' : '');
        assert.equal(replacement.bowl.classList.contains('d-none'), !editAfterSwap);
        if (editAfterSwap) assert.equal(replacement.priority.value, 'low');
    }
});


test('all drafts and List fields survive outer swaps and expired-session redirect', () => {
    const f = fixture({view: 'board', multiple: true});
    f.emit('DOMContentLoaded');
    const values = {title: 'A new task', description: 'Detailed draft', priority: 'high',
        due_date: '2027-01-15', assignee: '12'};
    Object.entries(values).forEach(([name, value]) => {f.listFields[name].value = value;});
    f.replaceQuickForm();
    for (const [name, value] of Object.entries(values)) assert.equal(f.listFields[name].value, value);
    f.response({'HX-Redirect': '/accounts/login/'});
    const recovered = fixture({view: 'board', multiple: true, savedSession: f.savedSession});
    recovered.title.value = '';
    recovered.done.title.value = '';
    recovered.emit('DOMContentLoaded');
    assert.equal(recovered.title.value, 'Draft task');
    assert.equal(recovered.done.title.value, 'Done draft');
    assert.equal(recovered.done.priority.value, 'low');
    for (const [name, value] of Object.entries(values)) assert.equal(recovered.listFields[name].value, value);
    const unrelated = fixture({view: 'board', userId: '8', savedSession: f.savedSession});
    unrelated.emit('DOMContentLoaded');
    assert.equal(unrelated.listFields.title.value, '');
});


test('two swaps before the first settles preserve draft values and reopen the live form', () => {
    const f = fixture({view: 'board'});
    f.emit('DOMContentLoaded');
    f.listFields.description.value = 'Description not yet submitted';
    const first = f.replaceQuickForm({settle: false});
    assert.equal(first.title.value, 'Draft task');
    assert.equal(f.listFields.description.value, 'Description not yet submitted');
    // Simulate HTMX id-matched attributes hiding the first new form during settle.
    first.bowl.classList.add('d-none');
    first.title.value = 'Edited between swaps';
    const second = f.replaceQuickForm();
    assert.equal(second.title.value, 'Edited between swaps');
    assert.equal(second.bowl.classList.contains('d-none'), false);
    assert.equal(f.listFields.description.value, 'Description not yet submitted');
});


test('same task status writes are serialized across detached List and Board controls', () => {
    const f = fixture();
    function control() {
        const buttons = [{disabled:false},{disabled:false},{disabled:true}];
        const dropdown = {querySelectorAll: selector => selector === 'button' ? buttons : []};
        const events = {};
        const source = {
            isConnected:true,
            getAttribute:name=>name==='data-ttm-status-task'?'27':null,
            closest:selector=>selector==='.dropdown'?dropdown:null,
            addEventListener:(name,fn)=>{events[name]=fn;},
            removeEventListener:name=>{delete events[name];},
        };
        return {source,events,buttons};
    }
    function send(c) {
        const events = {};
        const xhr = {status:200,getResponseHeader:()=>null,addEventListener:(name,fn)=>{events[name]=fn;}};
        let blocked=false;
        f.emit('htmx:beforeRequest',{detail:{elt:c.source,xhr},preventDefault:()=>{blocked=true;}});
        return {xhr,events,blocked};
    }
    const list=control(), board=control();
    const first=send(list);
    assert.equal(first.blocked,false);
    assert.deepEqual(list.buttons.map(b=>b.disabled),[true,true,true]);
    list.source.isConnected=false;
    assert.equal(send(board).blocked,true);
    list.events['htmx:beforeOnLoad']({detail:{xhr:first.xhr}});
    first.events.loadend();
    assert.deepEqual(list.buttons.map(b=>b.disabled),[false,false,true]);
    assert.equal(f.refreshes.length,1);
    const second=send(board);
    assert.equal(second.blocked,false);
    second.events.loadend();
});

// Exercise the real Sortable callback and fetch promise with a small DOM model,
// including the persistent placeholder and separate counts in all columns.
function dragFixture({statusCode = 200, returnedId = 2, filters = {}, deferDrag = false,
    fromStatus = 'todo', toStatus = 'done', isOverdue = false} = {}) {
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
    const due = fromStatus === 'done'
        ? make('due', {title:'Due date'}, 'text-body-secondary')
        : make('due', {title:'Due date (Overdue!)'}, 'text-danger', 'fw-bold');
    b.querySelector = selector => selector === '.kanban-task-due-date' ? due : null;
    function makeMenu(status) {
        return {
            getAttribute:name=>name==='hx-vals'?JSON.stringify({status}):null,
            classList:classes(...(status===fromStatus?['active']:[])),
            checkmark:{classList:classes(...(status===fromStatus?[]:['d-none']))},
            querySelector(selector){return selector === '.task-status-checkmark' ? this.checkmark : null;},
        };
    }
    const boardItems = statuses.map(makeMenu);
    const listItems = statuses.map(makeMenu);
    b.querySelectorAll = selector => selector === '.dropdown-item' ? boardItems : [];
    ids['task-card-2'] = {querySelector:()=>null, querySelectorAll:sel=>sel === '.dropdown-item' ? listItems : [], remove(){}};
    ids['tasks-view-container'] = make('tasks-view-container', {'data-user-id': '7', 'data-project-id': '31'});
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
        let badgeText = status === fromStatus ? '3' : '0';
        ids['column-count-'+status]={get textContent(){return badgeText;},set textContent(value){badgeText=String(value);}};
    });
    const from = ids['kanban-cards-' + fromStatus];
    const to = ids['kanban-cards-' + toStatus];
    [a,b,c].forEach(el => from.appendChild(el));
    const title = {value: 'Overlap quick add'};
    const priority = {value: 'medium'};
    const status = {value: 'done'};
    const quickBox = make('quick-add-form-done',{},'kanban-quick-add-form');
    const quickForm = {
        closest: selector => selector === 'form' ? quickForm : selector === '.kanban-quick-add-form' ? quickBox : null,
        querySelector: selector => ({'.quick-add-title-input': title,'select[name="priority"]':priority,'input[name="status"]':status}[selector]),
        isConnected:true,
    };
    let resolveDrag;
    const dragGate = new Promise(resolve => resolveDrag = resolve);
    const document = {
        body: make('body'), cookie: '',
        getElementById: id => ids[id] || null,
        querySelector: () => null,
        querySelectorAll: selector => selector === '.kanban-cards-list' ? statuses.map(st=>ids['kanban-cards-'+st]) : selector === '.kanban-quick-add-form form' ? [quickForm] : [],
        addEventListener: (name, fn) => (events[name] ||= []).push(fn),
    };
    vm.runInNewContext(source, {
        document, localStorage: storage(), sessionStorage: storage(),
        window: {location:{pathname:'/task/'},
            htmx:{trigger: (...args)=>refreshes.push(args)},
            ttm:{showToast:(...args)=>toasts.push(args)}},
        setTimeout, URLSearchParams, FormData: class {entries() {return Object.entries(filters)[Symbol.iterator]();}},
        Sortable:{create: (el,opts) => {callbacks[el.id]=opts; return {destroy(){}};}},
        fetch: (url, opts) => {
            requests.push({url,opts});
            return (deferDrag ? dragGate : Promise.resolve()).then(() => ({status:statusCode, ok:statusCode>=200 && statusCode<300,
                headers:{get:()=> 'application/json'},
                json:()=>Promise.resolve({success:true,task_id:returnedId,status:toStatus,is_overdue:isOverdue}),
                text:()=>Promise.resolve('Rejected')}));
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
    function quickAddDuringMove() {
        const xhr = {status:200,getResponseHeader:name=>name==='X-TTM-Task-Created'?'true':null};
        const detail={elt:quickForm,xhr};
        for (const fn of events['htmx:beforeRequest'] || []) fn({detail,preventDefault(){}});
        // OOB absolute count predates held drag's commit.
        ids['column-count-done'].textContent='1';
        for (const fn of events['htmx:afterRequest'] || []) fn({detail});
    }
    function beginRead(target = ids['tasks-view-container']) {
        const xhr = {};
        const detail = {elt:ids['task-filter-form'],xhr,target,requestConfig:{verb:'get'}};
        for (const fn of events['htmx:beforeRequest'] || []) fn({detail,preventDefault(){}});
        return () => {
            let prevented = false;
            for (const fn of events['htmx:beforeSwap'] || []) fn({detail:{...detail,shouldSwap:true},preventDefault(){prevented=true;}});
            return prevented;
        };
    }
    return {move,from,to,cardIds,count,requests,refreshes,toasts,b,ids,quickAddDuringMove,resolveDrag,due,beginRead,boardItems,listItems};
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

test('overlapping quick-add absolute count waits for last drag before reconciling', async () => {
    const f=dragFixture({deferDrag:true});
    await f.move();
    f.quickAddDuringMove();
    assert.equal(f.refreshes.length,0);
    f.resolveDrag();
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(f.refreshes.length,1);
});


test('confirmed drag updates overdue date style in both directions without extra GET', async () => {
    const toDone = dragFixture();
    await toDone.move();
    assert.equal(toDone.due.classList.contains('text-danger'), false);
    assert.equal(toDone.due.classList.contains('fw-bold'), false);
    assert.equal(toDone.due.classList.contains('text-body-secondary'), true);
    assert.equal(toDone.due.getAttribute('title'), 'Due date');
    assert.equal(toDone.refreshes.length, 0);

    const reopened = dragFixture({fromStatus:'done',toStatus:'todo',isOverdue:true});
    await reopened.move();
    assert.equal(reopened.due.classList.contains('text-danger'), true);
    assert.equal(reopened.due.classList.contains('fw-bold'), true);
    assert.equal(reopened.due.classList.contains('text-body-secondary'), false);
    assert.equal(reopened.due.getAttribute('title'), 'Due date (Overdue!)');
    assert.equal(reopened.refreshes.length, 0);
});


test('a held board/list/column GET cannot overwrite a confirmed drag; a fresh read is allowed', async () => {
    const f = dragFixture();
    const heldBoard = f.beginRead();
    const heldList = f.beginRead({id:'task-list-container'});
    const heldColumn = f.beginRead(f.to);
    await f.move();
    assert.equal(f.refreshes.length, 0);
    assert.equal(heldBoard(), true);
    assert.equal(heldList(), true);
    assert.equal(heldColumn(), true);
    assert.equal(f.beginRead()(), false);
    await new Promise(resolve => setTimeout(resolve, 10));
    assert.equal(f.refreshes.length, 1);
});

test('confirmed drag synchronizes the visible status checkmark on both card renderings', async () => {
    const f = dragFixture();
    await f.move();
    for (const items of [f.boardItems, f.listItems]) {
        assert.deepEqual(items.map(item => item.classList.contains('active')), [false,false,true]);
        assert.deepEqual(items.map(item => item.checkmark.classList.contains('d-none')), [true,true,false]);
    }
});

test('history restoration reloads entire document instead of restoring cached HTML', () => {
    const app = fs.readFileSync(path.join(__dirname, '../../static/js/app.js'), 'utf8');
    const config = {};
    const localStorage = storage({'htmx-history-cache':'private'});
    vm.runInNewContext(app, {window:{htmx:{config}}, localStorage,document:{getElementById: () => null, addEventListener(){}}});
    assert.equal(config.historyCacheSize, 0);
    assert.equal(config.refreshOnHistoryMiss, true);
    assert.equal(localStorage.getItem('htmx-history-cache'), null);
});

test('Russian task counters use all three plural forms and update after an HTMX swap', () => {
    const f = fixture({locale: 'ru', translations: {
        result_one: 'Найдена %(count)s задача',
        result_few: 'Найдено %(count)s задачи',
        result_many: 'Найдено %(count)s задач',
    }});
    f.ids['task-result-count'] = {textContent: ''};
    for (const status of ['todo', 'in_progress', 'done']) {
        f.ids['column-count-' + status] = {textContent: '0'};
    }
    for (const [count, expected] of [[0, 'Найдено 0 задач'], [1, 'Найдена 1 задача'],
        [2, 'Найдено 2 задачи'], [5, 'Найдено 5 задач'], [11, 'Найдено 11 задач'],
        [21, 'Найдена 21 задача'], [24, 'Найдено 24 задачи']]) {
        f.ids['column-count-todo'].textContent = String(count);
        f.emit('DOMContentLoaded');
        assert.equal(f.ids['task-result-count'].textContent, expected);
    }
});
