# NANDE 2.0: русский / English

TTM renders both Russian and English from the same templates and backend.
Select RU or EN in the ecosystem bar. The selection applies to normal page
navigation, form validation, permissions, native status changes, HTMX fragments,
Kanban toasts and status labels. Cross-product links carry the selected language
without copying current-page query parameters.

A validated, same-origin POST preserves the current page and filters, removes
stale language overrides, and updates the normal Django language-preference
cookie. Before selection, Django negotiates the browser language (English is the
default). No change is made to users' content, slugs, task or role identifiers,
REST/CLI/MCP responses, or ecosystem summary field labels. The HTML date input
stays ISO 8601 in both languages; visible date and count formats are localized.
The common admin shell uses Django's built-in translations; technical API
documentation and machine contracts remain in their original language. The optional
OpenAPI schema-document language parameter now advertises the two supported
locales (en/ru); all business route schemas and enum values are unchanged.

## Maintenance

- English source strings use Django gettext tags or Python gettext.
- Russian translations, including all three plural forms, are in
  `locale/ru/LC_MESSAGES/django.po`.
- Compiled `django.mo` is tracked so Docker/deploy need no gettext binaries.
- Run `python scripts/check_locales.py --compile --audit-marked` after a
  translation change. CI verifies completeness and compiled catalog equality.
- Domain errors retain their English raw representation for API clients and
  status classification; only the HTML presentation uses `localize_ui_error`.
- JS receives an inert, safely escaped JSON catalog from Django; no inline eval
  or duplication of Russian translations in JavaScript.

## Verification

`python manage.py test core.test_bilingual_ui` exercises both languages,
CSRF, safe redirect, cookie persistence, cross-app links, unchanged user
content and machine-facing enums, HTMX/native forms, validation and error pages.

`node --test tasks/tests_js/kanban.test.cjs` includes the Russian plural
categories for locally updated counters.

The opt-in `TTM_TEST_BROWSER=1 python manage.py test tasks.test_nande_browser`
covers isolated synthetic guest and authenticated sessions, desktop/mobile
layout, language switching, existing draft/HTMX flows, Russian quick-create
and no-JS status changes. Set `TTM_CHROMIUM_PATH` to an installed Chromium
binary and optionally `TTM_BOOTSTRAP_DIR` to existing pinned CDN fixtures for
an offline browser run.
