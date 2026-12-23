## MODIFIED Requirements

### Requirement: Frozen-Safe Vendored audfprint Directory Resolution and Command Construction
A centralized `audfprint` runtime helper (`src/core/fingerprinter/audfprint_runtime.py`) SHALL resolve the vendored `audfprint` directory under `sys._MEIPASS` when frozen and construct frozen-safe CLI commands for both `FingerprintBuilderService` (single-part `new`, multi-part `extract` + `assemble`, and `merge`/`newmerge`) and `DependencyDoctorService`.

#### Scenario: Frozen runtime resolves audfprint directory inside _MEIPASS
- **GIVEN** a frozen runtime (`sys.frozen == True` with `sys._MEIPASS`)
- **WHEN** `resolve_audfprint_dir()` or `DependencyDoctorService()` resolves the default `audfprint` directory
- **THEN** it SHALL resolve `Path(sys._MEIPASS) / "src" / "core" / "fingerprinter" / "audfprint"`, and if those bundled files are absent, `DependencyDoctorService.check_audfprint()` SHALL report `DependencyState.MISSING`.

#### Scenario: Source mode preserves python script command construction and clean PYTHONPATH
- **GIVEN** a non-frozen source/dev runtime (`sys.frozen` absent or `False`)
- **WHEN** `build_audfprint_command(args, audfprint_dir=..., unbuffered=...)` or `FingerprintBuilderService.build_batch_subprocess()` constructs commands and env
- **THEN** it SHALL return `[sys.executable, str(audfprint_dir / "audfprint.py"), *args]` (with `"-u"` inserted after `sys.executable` when `unbuffered=True`), and `PYTHONPATH` SHALL omit any trailing `os.pathsep` when existing `PYTHONPATH` is empty.

#### Scenario: Frozen mode emits worker flag command for single-part, multi-part, merge, and doctor probes
- **GIVEN** a frozen runtime (`sys.frozen == True`) on Windows, Linux, or macOS
- **WHEN** `DependencyDoctorService.check_audfprint()` or `FingerprintBuilderService.build_batch_subprocess()` (single-part `new`, multi-part `>= 16` tracks `extract` + `assemble`, and `merge`/`newmerge`) builds subprocess commands
- **THEN** every command SHALL be `[sys.executable, "--audfprint-worker", *args]` with NO `"-u"` flag and NO `audfprint.py` path argument, and `FingerprintBuilderService` subprocess environments SHALL set `PYTHONUNBUFFERED="1"` and omit setting `PYTHONPATH`.
