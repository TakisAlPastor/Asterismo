# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Primary users are **lostwave researchers and enthusiasts** across a mixed technical spectrum:
- **Casual enthusiasts and hobbyists** trying to identify unknown audio snippets (from radio rips, VHS, cassettes, or online posts) who want to avoid CLI tools, manual environment setup, and scattered utilities.
- **Experienced lostwave researchers and archivists** running large-scale batch downloads, compiling custom `.pklz` acoustic fingerprint databases, and executing long multi-engine scans (often unattended) to surface verifiable leads for community threads.

## Product Purpose

Asterismo unifies the full lostwave audio investigation lifecycle into a single cross-platform desktop application:
1. **Archive Harvesting & Ingestion**: Batch downloading audio from YouTube, SoundCloud, and web directories, splitting long recordings into manageable segments, and compiling local `.pklz` acoustic landmark databases.
2. **Database Catalog Management**: Inspecting, managing, and selecting local `.pklz` fingerprint databases and viewing registered tracks.
3. **Multi-Engine Identification**: Matching unknown snippets against local `.pklz` databases (`audfprint`) and online recognition services (Shazam, AcoustID, AudioTag), including **Long Scan** pitch and tempo variation synthesis to handle analog drift, tape distortion, or speed-altered recordings.
4. **Community-Ready Reporting & Alerts**: Exporting structured audit logs (CSV, JSON, Markdown) and sending real-time match notifications via Discord webhooks.

Success means a user can go from a fresh download to a working setup without touching a terminal or needing administrator privileges, run reliable long-running harvests and scans without the interface freezing, and produce transparent, reproducible evidence they can share directly with lostwave communities.

## Positioning

Unlike fragmented community workflows that require juggling separate tools (such as *Fingerprinter* for harvesting/compilation and *WerZatSonGUI* for multi-engine scanning) alongside manual CLI dependency installation, **Asterismo** is an independent, from-scratch reimplementation that combines harvesting, `.pklz` catalog management, multi-engine + pitch/tempo-shifted scanning, and SHA-256-verified in-app binary provisioning (`ffmpeg`, `ffprobe`, `fpcalc`) in a single local-first, open-source (MIT) desktop application—with no accounts, no telemetry, and no redistribution of third-party binaries.

## Operating Context

- **Runtime & Distribution**: Desktop application built with Python 3.12 and PySide6 (Qt 6), distributed for Windows x64 (portable `.zip`), Linux x86_64 (AppImage and portable `.tar.gz`), and designed for macOS compatibility. (Recorded under `## Platform` as `web` only because the `impeccable` schema's non-web values trigger mobile iOS/Android playbooks; all target surfaces are desktop PySide6 views.)
- **External CLI Tools**: Relies on `ffmpeg` (with automatic fallback when `librubberband` is unavailable), `ffprobe`, and `fpcalc` (Chromaprint), discovered system-first or provisioned locally into `bin/` via Dependency Doctor.
- **Usage Rituals**: Long-running background harvests and scans (sometimes overnight or across large archives), iterative database curation, reviewing candidate matches and confidence scores, and sharing exported Markdown/CSV/JSON reports or Discord webhook alerts in Discord servers and Reddit communities.
- **Data & Privacy**: Local-first SQLite state (`.state/asterismo_state.db` in WAL mode) and local API key storage (`.secrets.json`, gitignored). No user accounts, cloud sync, or telemetry.

## Capabilities and Constraints

- **Confirmed Core Modules & Views**:
  - `Media Harvester`: `yt-dlp` and `curl_cffi` web crawling/downloading, automatic long-audio splitting (default threshold 12 min into 6 min segments), and `.pklz` compilation via vendored `audfprint`.
  - `Database Catalog`: `.pklz` inspection, track listing, and database subset selection.
  - `Multi-Engine Scanner`: Local `audfprint` matching, cloud Shazam/AcoustID/AudioTag adapters, `Long Scan` pitch/speed-drift variation synthesizer, CSV/JSON/Markdown report export, and rate-limited Discord webhook alerts.
  - `Settings` & `Dependency Doctor`: Directory/theme configuration, API key management, non-blocking startup missing-binary banner, and in-app SHA-256-verified binary download (Windows x64 & Linux x64) plus native package-manager instructions (`winget`, `apt`, `dnf`, `pacman`, `brew`).
  - Persistent `LogConsole` and status bar for real-time operation feedback.
- **Architectural & Technical Constraints**:
  - `src/core` must remain strictly decoupled from PySide6 and UI concerns.
  - All long-running operations must execute off the Qt main thread with cooperative cancellation and bounded worker/subprocess shutdown on window close.
  - Third-party binaries (`ffmpeg`, `ffprobe`, `fpcalc`) must not be redistributed in releases; they are provisioned on demand from pinned manifests (`packaging/binaries.json`) with SHA-256 verification.
  - Vendored `audfprint` internals (`src/core/fingerprinter/audfprint`) should not be modified unless strictly justified.
  - Secrets and API keys must never be hardcoded, logged, or committed.
- **Terminology**: *Lostwave* (unidentified audio/songs), *Candidate* (unknown snippet to scan), *Harvester* (media ingestion & database builder), *Database / `.pklz`* (compiled `audfprint` landmark index), *Long Scan* (pitch/tempo permutation scan), *Dependency Doctor* (external binary diagnostics & setup).
- **Localization**: English-first UI routed through a centralized strings layer (`src/ui/strings.py`) to support future internationalization (e.g., Spanish). Note: legacy hardcoded strings in older views still need consolidation into `src/ui/strings.py`.
- **Open Decisions**:
  - Whether a standalone web landing/download page will be created in the future (out of scope for now).
  - Exact timeline and target languages for the first non-English translation (Spanish is the primary future candidate).

## Brand Commitments

- **Name**: `Asterismo`
- **License & Attribution**: MIT License. Openly credits *WerZatSonGUI*, *Fingerprinter*, and *audfprint* as conceptual and functional inspirations while making clear Asterismo is an independent reimplementation.
- **Existing Assets**:
  - Application icon: `packaging/linux/asterismo.svg`
- **Product Voice**: Technical yet approachable, transparent, and community-oriented—clear status and diagnostic language that respects power users without alienating newcomers.
- **Standing Visual Preference**: Neutral, modern desktop category standard executed at full craft—embracing familiar desktop conventions without irony or thematic ornament. Craft bar anchored to **Linear / Raycast** (clean hierarchy, crisp states, keyboard ergonomics), **VS Code / JetBrains** (dense technical workbench, structured tables, collapsible log console), and **MusicBrainz Picard / Audacity / foobar2000** (batch audio and cataloging throughput).

## Evidence on Hand

- **Repository Documentation & Specs**: `README.md`, `openspec/config.yaml`, and 13 behavioral specs under `openspec/specs/`.
- **Packaging & Release Metadata**: `packaging/binaries.json`, `packaging/THIRD_PARTY_LICENSES.txt`, `packaging/linux/asterismo.svg`, `packaging/linux/asterismo.desktop`, `.github/workflows/release.yml`.
- **Absences (Do Not Fabricate)**: No user testimonials, press quotes, benchmark charts, community download counts, or marketing screenshots exist in the repository yet.

## Product Principles

1. **Zero-friction setup**: Non-technical users must be able to diagnose and install required external binaries from inside the app without touching a terminal or elevating privileges.
2. **One cohesive workflow**: Harvesting, database curation, and multi-engine scanning belong together; changes in one view (like building or refreshing a `.pklz` database) should immediately reflect across the app.
3. **Never freeze the workspace**: Heavy I/O, downloads, audio synthesis, and acoustic matching always run asynchronously with clear progress, logs, and reliable cancellation.
4. **Transparent, shareable evidence**: Every match, confidence metric, and diagnostic state should be inspectable and easy to export or share with lostwave communities, with no hidden telemetry or black-box accounts.
5. **Cross-platform, local-first reliability**: Keep behavior predictable across Windows, Linux, and macOS, protect local databases and secrets, and centralize UI copy for future localization.

## Accessibility & Inclusion

- Standard desktop accessibility expectations: full keyboard navigability across views, forms, and dialogs; readable text contrast; and first-class support for both **light and dark themes**.
- No formal compliance standard (e.g., WCAG AA/AAA or Section 508 audit) has been mandated yet, though legible contrast and clear non-color-only status indicators are expected across diagnostic and match states.
