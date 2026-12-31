# NANDE 2.0 — Workbench design system

## Product distinction and identity

One calm, reliable workspace family, not four identical products. Graphite global strip with a teal NANDE mark; clear white/light gray surfaces, subtle dividers, one functional accent per product. Dense operational layouts over decorative nested cards or oversized heroes. No remote fonts/tracking or new UI framework. Keep local languages and existing auth/API boundaries.

- Home / Dev Dashboard: operational daily command center.
- Knowledge / Knowledge System: private capture, find, connect, edit, read.
- Base / Knowledge Base: public editorial discovery/publishing + private owner access.
- Tasks / Team Task Manager: scoped workspace, projects and task execution.

Use the actual shared server-provided ecosystem app IDs, URLs, order and labels. Do not invent hosts, credentials, data fetches or SSO. Preserve existing Home, Knowledge, Base, Tasks labels in the global strip, even when local app UI is Russian.

## Integration

1. Copy the canonical `nande.css` to `static/css/nande.css`, link it **after** the existing/reworked local stylesheet in the base template. Copy the same `ecosystem_switcher.html` to `templates/includes/ecosystem_switcher.html`. The current shared markup is deliberately unchanged; the behavior stays native links and exact server-side aria-current.
2. Locally define only the three accent variables from the table. Use them for primary actions and selected state; map existing app variables to the shared tokens where safe. TTM also defines `--nande-switcher-z: 1031` to preserve Bootstrap's stacking order.
3. Render the switcher immediately inside the body or a truly full-width root (KS currently inside its narrow .site-shell; move it before that wrapper). Do not nest it in a max-width panel or clipping parent. When a local header/desktop rail uses sticky under the strip, set `top:60px`; at <=760px reset it to static (or top: auto). The common strip is sticky at desktop, static at mobile.
4. Insert localized `<a class="nande-skip-link" href="#main-content">Skip to content</a>` ahead of navigation; use an actual `<main id="main-content">` for its target. Add aria-current to local active route links and use accessible names for nav landmarks. Whole strip remains native, no-JS.

| Product | --nande-accent | --nande-accent-soft | --nande-accent-hover |
|---|---|---|---|
| TTM | #294fbd | #eaf0ff | #1f3a90 |
| DD | #0e7490 | #e6f5f7 | #155e75 |
| KS | #86501f | #faeddd | #663c16 |
| KB | #a43a20 | #fff0e9 | #7d2918 |

Use the common tokens for quiet canvas, surfaces, neutral borders (decorative line vs control border), ink, subtle status fills and accessible status text. CSS variable definitions are in the canonical file; keep it byte-identical.

## Layout and interaction guidance

- Main frame 1440px max, 24–32px desktop and 16px mobile gutters. Keep continuous whitespace; use side rails only when they help. Use min-width:0 and wrapping long labels. Any horizontal scroll should be confined to a genuinely two-dimensional board or table, not the document.
- Shared system sans interface, body >= 1rem, controls/navigation 14–15px; H1 clamp(1.75rem,3vw,2.4rem) at weight 650/700; H2 1.125rem. Editorial body in KS/KB may use Georgia 1.05rem, line-height 1.7, max 68–76ch.
- 4/8/12/16/24/32px rhythm; 10px panels and 6px controls; one clear accent primary action per section; secondary actions have neutral outline. Use text + optional indicator shape, not color-only statuses.
- Explicit empty/error/validation/loading states; give direct next steps and preserve input and focus after swaps; server-rendered, accessible fallback links/forms.
- Primary/touch controls at least 44px; visible keyboard focus (3px accent outline, 2px offset on light, teal on the graphite strip). 4.5:1 text contrast and 3:1 visible actionable outline. Do not rely on motion; honor prefers-reduced-motion for any app-level animation. Mobile strip 2x2 grid, no hidden app link.
- No new global reset, no blanket styling in shared stylesheet; apply common tokens in each app's own scoped styles and components.

## Acceptance

Verify 320, 390, 768 and 1440px real browser widths, all four app links with configured URLs, exactly one aria-current in the app strip, no document overflow, keyboard focus/tab/skip, readable text and local controls, native forms without JS where supported, screen-reader semantics. Exercise guest/authorized/private views, failure/empty states, and preserve existing security, HTMX and API contracts. No production data.
