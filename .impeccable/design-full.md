---
name: Asterismo
description: Neutral, high-craft desktop audio workbench for lostwave identification and acoustic fingerprint curation.
colors:
  accent-blue: "#3b82f6"
  accent-blue-hover: "#2563eb"
  accent-blue-light: "#2563eb"
  accent-blue-light-hover: "#1d4ed8"
  accent-text: "#ffffff"
  canvas-dark: "#18181b"
  surface-dark: "#1f1f23"
  surface-alt-dark: "#27272a"
  sidebar-dark: "#111113"
  border-dark: "#2e2e32"
  border-subtle-dark: "#242428"
  text-primary-dark: "#f4f4f5"
  text-secondary-dark: "#a1a1aa"
  text-muted-dark: "#8e8e98"
  canvas-light: "#f4f4f5"
  surface-light: "#ffffff"
  surface-alt-light: "#eaeaf0"
  sidebar-light: "#fafafa"
  border-light: "#e4e4e7"
  border-subtle-light: "#ececf0"
  text-primary-light: "#18181b"
  text-secondary-light: "#52525b"
  text-muted-light: "#63636e"
  status-ok-dark: "#22c55e"
  status-ok-text-dark: "#4ade80"
  status-warn-dark: "#f59e0b"
  status-warn-text-dark: "#fbbf24"
  status-error-dark: "#ef4444"
  status-error-text-dark: "#f87171"
  status-ok-light: "#16a34a"
  status-ok-bg-light: "#dcfce7"
  status-ok-text-light: "#15803d"
  status-warn-light: "#d97706"
  status-warn-bg-light: "#fef3c7"
  status-warn-text-light: "#b45309"
  status-error-light: "#dc2626"
  status-error-bg-light: "#fee2e2"
  status-error-text-light: "#b91c1c"
typography:
  title:
    fontFamily: "Inter, Segoe UI, Ubuntu, -apple-system, BlinkMacSystemFont, sans-serif"
    fontSize: "18px"
    fontWeight: 700
    lineHeight: 1.25
  header:
    fontFamily: "Inter, Segoe UI, Ubuntu, -apple-system, BlinkMacSystemFont, sans-serif"
    fontSize: "16px"
    fontWeight: 600
    lineHeight: 1.3
  subheader:
    fontFamily: "Inter, Segoe UI, Ubuntu, -apple-system, BlinkMacSystemFont, sans-serif"
    fontSize: "14px"
    fontWeight: 600
    lineHeight: 1.35
  body:
    fontFamily: "Inter, Segoe UI, Ubuntu, -apple-system, BlinkMacSystemFont, sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.45
  label:
    fontFamily: "Inter, Segoe UI, Ubuntu, -apple-system, BlinkMacSystemFont, sans-serif"
    fontSize: "11px"
    fontWeight: 600
    lineHeight: 1.2
    letterSpacing: "0.5px"
  mono:
    fontFamily: "JetBrains Mono, Cascadia Mono, Consolas, DejaVu Sans Mono, monospace"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.4
  metric:
    fontFamily: "JetBrains Mono, Cascadia Mono, Consolas, DejaVu Sans Mono, monospace"
    fontSize: "18px"
    fontWeight: 700
    lineHeight: 1.2
rounded:
  pill: "4px"
  control: "6px"
  panel: "8px"
spacing:
  control: "6px"
  margin-sm: "8px"
  section: "12px"
  margin-std: "16px"
  margin-lg: "20px"
components:
  button-primary:
    backgroundColor: "{colors.accent-blue}"
    textColor: "{colors.accent-text}"
    rounded: "{rounded.control}"
    padding: "6px 12px"
  button-primary-hover:
    backgroundColor: "{colors.accent-blue-hover}"
    textColor: "{colors.accent-text}"
  button-secondary:
    backgroundColor: "{colors.surface-dark}"
    textColor: "{colors.text-primary-dark}"
    rounded: "{rounded.control}"
    padding: "6px 12px"
  button-danger:
    backgroundColor: "{colors.status-error-dark}"
    textColor: "{colors.accent-text}"
    rounded: "{rounded.control}"
    padding: "6px 12px"
  input-field:
    backgroundColor: "{colors.canvas-dark}"
    textColor: "{colors.text-primary-dark}"
    rounded: "{rounded.control}"
    padding: "6px 10px"
  status-pill-ok:
    backgroundColor: "{colors.status-ok-bg-light}"
    textColor: "{colors.status-ok-text-light}"
    rounded: "{rounded.pill}"
    padding: "2px 8px"
  panel-surface:
    backgroundColor: "{colors.surface-dark}"
    textColor: "{colors.text-primary-dark}"
    rounded: "{rounded.panel}"
    padding: "16px"
---

# Design System: Asterismo

## Overview

**Creative North Star: "The Precision Audio Workbench"**

Asterismo is a local-first desktop workbench (Python 3.12 + PySide6 / Qt 6, Operate mode, Category Standard / Canon direction, `seed:e955d04f544d6834`) built for lostwave researchers and enthusiasts. It anchors its craft bar to Linear and Raycast for crisp hierarchy and keyboard-first workflows, VS Code and JetBrains for dense technical tables and collapsible log inspection, and MusicBrainz Picard / foobar2000 for batch audio throughput.

It rejects both cluttered developer-prototype forms and stripped-down consumer music-player minimalism. Every surface prioritizes immediate scannability, first-class Light and Dark parity, zero decorative ornament, zero nested cards, and progressive disclosure for advanced parameters.

**Key Characteristics:**
- Neutral zinc tonal ramp across both Dark and Light palettes (`src/ui/theme.py`).
- Single crisp blue action and selection accent, completely dropped on disabled controls.
- Quarantined semantic status pills always paired with explicit text labels.
- 1.75px-stroke SVG vector iconography (`src/ui/icons.py`) re-tinted dynamically on theme change.
- Tabular monospace numerals for durations, timecode offsets, drift values, counts, paths, and logs.
- Centralized user-facing copy (`src/ui/strings.py`) ready for future localization.

## Colors

A disciplined neutral zinc foundation with first-class Light and Dark parity, paired with one cobalt-blue interactive accent and quarantined semantic status tones (`src/ui/theme.py`).

### Primary
- **Cobalt Action Blue** (`#3b82f6` Dark / `#2563eb` Light, hover `#2563eb` / `#1d4ed8`): Primary CTA buttons, focus outlines, active progress chunks, and checked indicators. Selected nav items and table rows use translucent tints (`rgba(59, 130, 246, 0.16)` Dark / `rgba(37, 99, 235, 0.10)` Light).

### Neutral
- **Dark Workbench Ramp (`DARK_PALETTE`)**: Sidebar and log console (`#111113`), primary canvas (`#18181b`), elevated panels and topbar (`#1f1f23`), hover/disabled fills (`#27272a`), hairline borders (`#2e2e32`, subtle `#242428`), and text hierarchy (`#f4f4f5` primary, `#a1a1aa` secondary, `#8e8e98` muted).
- **Light Workbench Ramp (`LIGHT_PALETTE`)**: Primary canvas (`#f4f4f5`), navigation rail and status bar (`#fafafa`), crisp white panels and topbar (`#ffffff`), hover/disabled fills (`#eaeaf0`), hairline borders (`#e4e4e7`, subtle `#ececf0`), and text hierarchy (`#18181b` primary, `#52525b` secondary, `#63636e` muted).

### Semantic Status
- **Verified Green** (`#22c55e` / `#4ade80` Dark; `#16a34a` / `#dcfce7` / `#15803d` Light): Matched audio, configured engines, binaries ready.
- **Caution Amber** (`#f59e0b` / `#fbbf24` Dark; `#d97706` / `#fef3c7` / `#b45309` Light): Pending scans, missing API keys, or missing optional binaries.
- **Alert Red** (`#ef4444` / `#f87171` Dark; `#dc2626` / `#fee2e2` / `#b91c1c` Light): Errors, exhausted quotas, and destructive actions.

### Named Rules
**The Accent Drop Rule.** Disabled controls never tint with the primary accent; they fall back to neutral alt surfaces (`#27272a` Dark / `#eaeaf0` Light) and muted text so only actionable controls claim visual priority.

**The Quarantined Semantics Rule.** Green, amber, and red appear exclusively inside status pills, startup banners, and destructive buttons—never as ambient chrome or decorative backgrounds.

## Typography

**UI / Body Font:** `"Inter", "Segoe UI", "Ubuntu", -apple-system, BlinkMacSystemFont, sans-serif` for clean legibility across Linux, Windows, and macOS desktop surfaces.
**Tabular Monospace Font:** `"JetBrains Mono", "Cascadia Mono", "Consolas", "DejaVu Sans Mono", monospace` for durations, timecode offsets, drift values, track/hash counts, file paths, and log console output.

### Hierarchy
- **Title** (700, 18px): Topbar view titles and primary workbench headers.
- **Metric Value** (700, 18px, monospace): Key operational counters in metric strips.
- **Header** (600, 16px): Major workspace section headers.
- **Subheader** (600, 14px): Panel and card headers.
- **Body** (400, 13px): Standard controls, table rows, form labels, and descriptions.
- **Mono** (400, 12px, monospace): Inline paths, offsets, and log entries.
- **Label / Section Label** (600, 11px, uppercase, 0.5px tracking): Table headers, uppercase section labels, and status pills.

## Layout

Fixed structural chrome keeps the workbench predictable across all four destinations (`src/ui/main_window.py`):
- **Window Minimums:** `1120px` width by `740px` height; Settings forms cap at `760px` max width.
- **Chrome Dimensions:** `220px` fixed left navigation rail, `56px` top action bar across every view, `32px` bottom status bar, and `200px` default (`110px` minimum) collapsible log console drawer.
- **Spacing Rhythm:** `16px` standard workspace margin (`8px` small, `20px` large), `12px` section spacing, and `6px` control spacing.

## Elevation & Depth

Asterismo uses a flat, hairline-bordered tonal layering model with **no drop shadows**. Depth is communicated strictly through stepped neutral surfaces (rail `#111113` -> canvas `#18181b` -> surface `#1f1f23` in Dark; canvas `#f4f4f5` -> rail `#fafafa` -> surface `#ffffff` in Light) separated by `1px` hairline borders.

### Named Rules
**The Flat Separation Rule.** Panels, topbars, drawers, and tables separate via `1px` borders and tonal steps rather than drop shadows or nested cards.

## Shapes

Restrained, utilitarian corner radii tuned by element scale:
- **Panels, tables, and metric strips:** `8px` radius (`CARD_BORDER_RADIUS`).
- **Buttons, inputs, segmented containers, and menus:** `6px` radius (`BUTTON_BORDER_RADIUS`, `INPUT_BORDER_RADIUS`).
- **Status pills, checkboxes, progress bars, and tooltips:** `4px` radius (`PILL_BORDER_RADIUS`).

## Components

- **App Shell (`src/ui/main_window.py`):** 4-destination navigation rail (Scanner, Harvester, Catalog, Settings; shortcuts `Ctrl+1`..`4`), rail-footer Dependency Doctor health button, non-blocking startup missing-binary banner, and collapsible `LogConsole` drawer (`Ctrl+J`).
- **Buttons (`QPushButton`):** Default neutral bordered button, Primary Cobalt CTA (`class="primary"`), Danger (`class="danger"`), Ghost (`class="ghost"`), and Segmented Toggle (`class="segmented"` / `class="seg-btn"`). All use `6px` radius, `6px 12px` padding, and neutral disabled fallbacks.
- **Inputs & Form Controls:** `QLineEdit`, `QComboBox`, `QSpinBox`, and `QDoubleSpinBox` sit on canvas ground with `1px` borders, `6px` radius, `6px 10px` padding, and cobalt focus outlines.
- **Progressive Disclosure Drawers (`class="drawer"`):** Advanced Options in Multi-Engine Scanner and Harvest Options in Media Harvester stay collapsed by default and expand beneath the top action bar.
- **Semantic Status Pills (`pill-ok`, `pill-warn`, `pill-error`, `pill-neutral`, `pill-accent`):** `4px` radius, `2px 8px` padding, `11px` semibold text, always paired with explicit labels.
- **Data Tables & Trees (`QTableWidget`, `QTreeWidget`, `QListWidget`):** Surface background with alternating canvas rows, `1px` subtle row dividers, uppercase `11px` headers, and translucent accent selection.
- **Vector Iconography (`src/ui/icons.py`):** 1.75px-stroke SVG glyphs rendered via `QSvgRenderer` and re-tinted dynamically when switching Light/Dark themes.

## Do's and Don'ts

### Do:
- **Do** route all user-facing text through `src/ui/strings.py` and keep Light and Dark palettes in parity in `src/ui/theme.py`.
- **Do** use tabular monospace (`MONO_FONT_STACK`) for audio durations, offsets, drift values, counts, paths, and logs.
- **Do** pair every semantic color indicator with an explicit text label.
- **Do** tuck secondary scan and harvest parameters into collapsible `class="drawer"` panels.

### Don't:
- **Don't** nest bordered cards inside other bordered cards or add decorative drop shadows.
- **Don't** tint disabled buttons or inputs with the primary blue accent.
- **Don't** use Unicode emojis as substitutes for SVG icons from `src/ui/icons.py`.
- **Don't** modify `src/core` from UI styling or layout tasks.
