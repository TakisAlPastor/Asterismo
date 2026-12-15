# Design System — Asterismo

<!-- impeccable:design-schema 1 -->

## Visual World & Craft Bar

- **Mode:** Operate (Desktop Workbench — Python 3.12 + PySide6 / Qt 6)
- **Direction:** Category Standard (Canon, chosen intentionally; `seed:e955d04f544d6834`)
- **Craft Bar:** Linear / Raycast (hierarchy, crisp interactive states, keyboard shortcuts), VS Code / JetBrains (dense technical tables, collapsible log console), MusicBrainz Picard / Audacity / foobar2000 (batch audio throughput).
- **Core Rule:** Familiar desktop ergonomics executed cleanly with first-class Light and Dark parity, zero decorative ornament, zero nested cards, and progressive disclosure for advanced parameters.

## Color Tokens (`src/ui/theme.py`)

### Dark Palette (`DARK_PALETTE`)
| Token | Hex / Value | Role |
|---|---|---|
| `bg_main` | `#18181b` | Primary canvas ground |
| `bg_surface` | `#1f1f23` | Panels, tables, topbar, elevated containers |
| `bg_surface_alt` | `#27272a` | Hover fills, disabled controls, progress track |
| `bg_sidebar` | `#111113` | Navigation rail, log console, status bar |
| `border` | `#2e2e32` | Standard hairline borders |
| `border_subtle` | `#242428` | Row dividers and muted outlines |
| `border_focus` | `#3b82f6` | Focus outlines and active highlights |
| `text_primary` | `#f4f4f5` | Primary body, headings, values |
| `text_secondary` | `#a1a1aa` | Secondary labels, table headers, inactive nav |
| `text_muted` | `#8e8e98` | Disabled labels, placeholders, metadata |
| `accent` | `#3b82f6` | Primary CTA buttons and checked indicators |
| `accent_hover` | `#2563eb` | Primary CTA hover |
| `accent_subtle` | `rgba(59, 130, 246, 0.16)` | Selected nav items and table rows |
| `status_ok` / `text` | `#22c55e` / `#4ade80` | Matched, configured, binaries ready |
| `status_missing` / `text` | `#f59e0b` / `#fbbf24` | Pending, scanning, missing key/binary warning |
| `status_broken` / `text` | `#ef4444` / `#f87171` | Error, quota exhausted, destructive action |

### Light Palette (`LIGHT_PALETTE`)
| Token | Hex / Value | Role |
|---|---|---|
| `bg_main` | `#f4f4f5` | Primary canvas ground |
| `bg_surface` | `#ffffff` | Panels, tables, topbar, elevated containers |
| `bg_surface_alt` | `#eaeaf0` | Hover fills, disabled controls, progress track |
| `bg_sidebar` | `#fafafa` | Navigation rail, log console, status bar |
| `border` | `#e4e4e7` | Standard hairline borders |
| `border_subtle` | `#ececf0` | Row dividers and muted outlines |
| `border_focus` | `#2563eb` | Focus outlines and active highlights |
| `text_primary` | `#18181b` | Primary body, headings, values |
| `text_secondary` | `#52525b` | Secondary labels, table headers, inactive nav |
| `text_muted` | `#63636e` | Disabled labels, placeholders, metadata |
| `accent` | `#2563eb` | Primary CTA buttons and checked indicators |
| `accent_hover` | `#1d4ed8` | Primary CTA hover |
| `accent_subtle` | `rgba(37, 99, 235, 0.10)` | Selected nav items and table rows |
| `status_ok` / `bg` / `text` | `#16a34a` / `#dcfce7` / `#15803d` | Matched, configured, binaries ready |
| `status_missing` / `bg` / `text` | `#d97706` / `#fef3c7` / `#b45309` | Pending, scanning, missing key/binary warning |
| `status_broken` / `bg` / `text` | `#dc2626` / `#fee2e2` / `#b91c1c` | Error, quota exhausted, destructive action |

## Typography & Spacing

- **UI Font Stack:** `"Inter", "Segoe UI", "Ubuntu", -apple-system, BlinkMacSystemFont, sans-serif`
- **Tabular Monospace Stack:** `"JetBrains Mono", "Cascadia Mono", "Consolas", "DejaVu Sans Mono", monospace` (used for durations, timecode offsets, drift values, track/hash counts, paths, and logs).
- **Fixed Scale:** `11px` (small/uppercase section headers/pills), `13px` (body/controls), `14px` (subheader), `16px` (header), `18px` (topbar title & metric values).
- **Layout Rhythm:** `220px` left navigation rail, `56px` consistent top action bar across all views, `16px` standard workspace margin, `12px` section spacing, `6px` control spacing, `8px` panel radius, `6px` button/input radius, `4px` status pill radius.

## Components & Patterns

- **Vector Iconography (`src/ui/icons.py`):** 1.75px-stroke SVG glyphs rendered cleanly via `QSvgRenderer` and re-tinted dynamically when switching Light/Dark themes (no Unicode emoji substitutes).
- **App Shell (`src/ui/main_window.py`):** 4-destination rail (default landing: Multi-Engine Scanner, shortcuts `Ctrl+1..4`), rail-footer Dependency Doctor health button, non-blocking startup missing-binary banner, and a collapsible `LogConsole` drawer toggled from the status bar or `Ctrl+J`.
- **Progressive Disclosure Drawers (`class="drawer"`):** Advanced Options in Multi-Engine Scanner (engines & guardrails) and Harvest Options in Media Harvester (cookies & audio splitting) stay collapsed by default and expand cleanly beneath the top action bar.
- **Semantic Pills (`pill-ok`, `pill-warn`, `pill-error`, `pill-neutral`, `pill-accent`):** Quarantined status indicators always paired with explicit text labels.
- **Centralized Copy (`src/ui/strings.py`):** User-facing strings centralized for future localization.
