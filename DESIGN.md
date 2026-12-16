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

<!-- impeccable:design-map -->
Name: Asterismo
Colors: primary: accent-blue #3b82f6; neutral: canvas-dark #18181b; semantic: status-ok-dark #22c55e; primary: accent-blue-light #2563eb; neutral: canvas-light #f4f4f5 (+2 more in the sidecar)
Fonts: Inter (title, header, subheader, body, label); JetBrains Mono (mono, metric)
Type sizes: title 18px, header 16px, subheader 14px, body 13px, label 11px, mono 12px, metric 18px
Spacing: control 6px, margin-sm 8px, section 12px, margin-std 16px, margin-lg 20px
Radius: pill 4px, control 6px, panel 8px
North Star: "The Precision Audio Workbench"
Rules:
- The Accent Drop Rule. Disabled controls never tint with the primary accent; they fall back to neutral alt surfaces (`#27272a` Dark / `#eaeaf0` Light) and muted text so only actionable controls claim visual priority.
- The Quarantined Semantics Rule. Green, amber, and red appear exclusively inside status pills, startup banners, and destructive buttons—never as ambient chrome or decorative backgrounds.
- The Flat Separation Rule. Panels, topbars, drawers, and tables separate via `1px` borders and tonal steps rather than drop shadows or nested cards.
Don't:
- Don't nest bordered cards inside other bordered cards or add decorative drop shadows.
- Don't tint disabled buttons or inputs with the primary blue accent.
- Don't use Unicode emojis as substitutes for SVG icons from `src/ui/icons.py`.
- Don't modify `src/core` from UI styling or layout tasks.
Do:
- Do route all user-facing text through `src/ui/strings.py` and keep Light and Dark palettes in parity in `src/ui/theme.py`.
- Do use tabular monospace (`MONO_FONT_STACK`) for audio durations, offsets, drift values, counts, paths, and logs.
- Do pair every semantic color indicator with an explicit text label.
- Do tuck secondary scan and harvest parameters into collapsible `class="drawer"` panels.
Components (8): Buttons (`QPushButton`), Primary Button, Secondary Button, Danger Button, Text Input, Semantic Status Pill, Navigation Rail Item, Workbench Panel
Map: src/ui/theme.py
Map: src/ui/icons.py
Map: src/ui/strings.py
Map: src/ui/main_window.py
Map: src/core
Full: .impeccable/design-full.md (read a section when you need its detail)
