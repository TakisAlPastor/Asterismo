---
version: 1
slug: "src-ui-main-window-py"
primary_target: "src/ui/main_window.py"
related_targets: ["src/ui/theme.py","src/ui/views/scanner_view.py","src/ui/views/harvester_view.py","src/ui/views/database_catalog_view.py","src/ui/views/settings_view.py","src/ui/views/dependency_doctor_view.py"]
---

# Surface Brief: Asterismo Desktop Workbench

- **Scope:** Full PySide6 desktop shell (`src/ui/main_window.py`), theme & shared components (`src/ui/theme.py`, `src/ui/components/`), strings (`src/ui/strings.py`), and all views (`scanner_view.py`, `harvester_view.py`, `database_catalog_view.py`, `settings_view.py`, `dependency_doctor_view.py`).
- **Mode:** Operate
- **Audience:** Mixed technical spectrum of lostwave researchers and enthusiasts (Windows, Linux, macOS).
- **Primary Job:** Identify unknown audio snippets via Multi-Engine Scanner, build `.pklz` databases via Media Harvester, curate databases via Database Catalog, and configure/diagnose binaries via Settings & Dependency Doctor.
- **Constraints:** Light & Dark first-class parity, PySide6 native controls, `src/core` strictly untouched, centralized `src/ui/strings.py`, collapsible `LogConsole`, progressive disclosure for advanced options without sacrificing tabular operational density.

## Direction contract

- **THESIS:** A high-craft, neutral desktop audio workbench that makes lostwave identification immediately trustworthy and scannable, refusing both cluttered developer-prototype forms and stripped-down consumer music-player minimalism.
- **OWN-WORLD:** Neutral zinc tonal ramp for Dark and Light themes with a subtly differentiated navigation rail, a single crisp blue action/selection accent dropped completely on disabled controls, quarantined semantic status badges with text labels, crisp 1.5px stroke SVG icons, and tabular monospace numerals for audio metrics.
- **STORY:** The researcher lands directly on Multi-Engine Scanner, sees armed databases, active engines, and candidate queue state in seconds, launches Quick or Long Scan with advanced options tucked into progressive disclosure, inspects exact match offsets and confidence without freezing, and toggles logs only when needed.
- **FIRST VIEWPORT:** Fixed 220px left navigation rail (Scanner, Harvester, Catalog, Settings + footer Dependency Doctor health), clean 56px top action bar with Quick/Long segmented toggle, progressive Advanced Options drawer, Export, and primary Start Scan CTA, 65/35 horizontal split between Candidate Queue table and stacked Match Evidence + Target `.pklz` Databases, and a 32px bottom status strip with collapsible Log Console toggle.
- **FORM:** Category Standard (Canon, chosen intentionally; craft bar anchored to Linear/Raycast, VS Code/JetBrains, and MusicBrainz Picard/foobar2000; sketch `.impeccable/mocks/decision/canon.html`), `seed:e955d04f544d6834`.
- **FINISH:** "unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance"
