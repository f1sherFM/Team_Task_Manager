# TTM 2.0 — product UX implementation

The existing Django, HTMX and Sortable architecture stays in place. The **Today** workspace replaces an authenticated marketing page with deadline and action-oriented views. The public home remains separate and never queries private workspace data. Existing permission selectors drive recent workspaces, projects, invitation activity and upcoming deadlines; overdue work uses the same scoped queryset and status/archive criteria as the metric. Both upcoming and overdue task rows now link to the actual task.

## Design and interaction contract

- Shared `static/css/nande.css` and existing ecosystem switcher are byte-identical across NANDE apps; TTM uses the blue workbench accent and system typography. No new UI framework, remote font, or new API/schema.
- Product navigation is visible without JavaScript, the current section announces its state, a skip link reaches the main landmark, and main touch controls use 44 px hit targets. Status badges convey text, not color alone. User tag colors are small decorative dots on readable neutral labels.
- Board and List share exactly one full task form, inside an expandable native disclosure above the view selector; validation expands the form. Filter labels, explicit native Apply and Clear, and a result count make the current query understandable. List view is the no-JavaScript fallback. Existing HTMX filter/swap targets, scoped draft keys, status IDs, quick-create ACKs and optimistic concurrency guard remain intact. Disclosure open state and drafts survive an HTMX list/board swap.
- Cards wrap long content, display checklist completed/total and text deadlines. The mobile board stacks status columns; medium widths contain horizontal board scrolling rather than scrolling the document. Task details offer workspace/project/task breadcrumbs, explicit edit cancellation, and comment composer adjacent to discussion.
- Supporting project/workspace/member pages remove technical slugs from primary presentation, expose a working create-project anchor, announce active sections and role controls, and put the invitation action before its history.
- The status dropdown's native fallback POST carries task identity, CSRF and existing role conditions. No-JS task create, filter and status update are available; drag is enhanced only by JavaScript.

## Verification

Run `python manage.py test`, `python manage.py check`, `python manage.py makemigrations --check --dry-run`, `python manage.py spectacular --validate --fail-on-warn --file /tmp/ttm-schema.yaml`, `ruff check .`, and `node --test tasks/tests_js/kanban.test.cjs`.

An optional real Chromium test exercises synthetic fixture data only:

```sh
pip install playwright
playwright install chromium
TTM_TEST_BROWSER=1 python manage.py test tasks.test_nande_browser
```

`TTM_CHROMIUM_PATH` optionally points to an installed Chromium executable; `TTM_SCREENSHOT_DIR` writes visual evidence; `TTM_BOOTSTRAP_DIR` can supply original pinned Bootstrap 5.3.3 CDN files named `bootstrap-5.3.3.min.css` and `bootstrap-5.3.3.bundle.min.js` when CI network access is restricted. No application HTML or business logic is mocked.

## Follow-ups

A complete accessibility audit with assistive technology, live production deployment and real user acceptance remain separate. The existing pinned Bootstrap CDN dependency is retained. The change intentionally does not introduce global cross-workspace search, new authentication infrastructure, or unrelated features; these deserve independent scope and security review. The release branch and production deployment are separate; merging a release is not proof of a successful live rollout.
