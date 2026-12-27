"""Unit tests for configuration schemas, models, and atomic secrets store."""
from __future__ import annotations

from pathlib import Path
import pytest

from src.core.config.constants import (
    DEFAULT_ALLOW_CLOUD_LONG_SCAN,
    DEFAULT_FP_WORKER_COUNT,
    DEFAULT_LONG_SCAN_SEMITONE_STEPS,
    DEFAULT_LONG_SCAN_SPEED_DRIFT_STEPS,
    DEFAULT_MAX_CONCURRENT_DOWNLOADS,
    DEFAULT_SPLIT_SEGMENT_SECONDS,
    DEFAULT_SPLIT_THRESHOLD_SECONDS,
    ENGINE_NAME_AUDFPRINT,
    ENGINE_NAME_SHAZAM,
    REDACTED_SECRET_PLACEHOLDER,
)
from src.core.config.models import (
    AppSettings,
    BrowserCookieSource,
    ConfigurationError,
    DownloadResilienceConfig,
    LocalMatchResult,
    MatchOptions,
    ScanCandidateRecord,
    ScanCandidateStatus,
    ScanMatchRecord,
    ScanMode,
    SecretCredentials,
    ThemeMode,
    WorkspacePaths,
)
from src.core.config.secrets_store import SecretsStore


def test_workspace_paths_default_and_roundtrip(tmp_path: Path) -> None:
    """Verify default directory resolution omits input_dir and roundtrips losslessly."""
    base_dir = tmp_path / "app_root"

    paths = WorkspacePaths.default(base_dir)
    data = paths.to_dict()
    restored = WorkspacePaths.from_dict(data, base_dir=base_dir)

    assert "input_dir" not in data
    assert paths.db_dir == base_dir.resolve() / "databases"
    assert paths.output_dir == base_dir.resolve() / "output"
    assert paths.logs_dir == base_dir.resolve() / "logs"
    assert paths.bin_dir == base_dir.resolve() / "bin"
    assert paths.archive_dir == base_dir.resolve() / "archive"
    assert restored == paths


def test_workspace_paths_from_dict_ignores_legacy_input_dir(tmp_path: Path) -> None:
    """Verify legacy serialized payloads containing input_dir deserialize cleanly and omit it."""
    base_dir = tmp_path / "app_root"
    legacy_data = {
        "input_dir": str(tmp_path / "legacy_in"),
        "archive_dir": str(tmp_path / "custom_arch"),
        "db_dir": str(tmp_path / "custom_db"),
        "output_dir": str(tmp_path / "custom_out"),
        "logs_dir": str(tmp_path / "custom_logs"),
    }

    restored = WorkspacePaths.from_dict(legacy_data, base_dir=base_dir)

    assert "input_dir" not in restored.to_dict()
    assert restored.archive_dir == tmp_path / "custom_arch"
    assert restored.db_dir == tmp_path / "custom_db"
    assert restored.output_dir == tmp_path / "custom_out"
    assert restored.logs_dir == tmp_path / "custom_logs"
    assert restored.bin_dir == base_dir.resolve() / "bin"


def test_workspace_paths_locks_bin_dir_on_deserialization(tmp_path: Path) -> None:
    """Verify that bin_dir cannot be overridden via serialized dictionary payloads."""
    base_dir = tmp_path / "app_root"
    spoofed_data = {
        "input_dir": str(tmp_path / "custom_in"),
        "archive_dir": str(tmp_path / "custom_arch"),
        "db_dir": str(tmp_path / "custom_db"),
        "output_dir": str(tmp_path / "custom_out"),
        "logs_dir": str(tmp_path / "custom_logs"),
        "bin_dir": str(tmp_path / "hijacked_bin"),
    }
    restored = WorkspacePaths.from_dict(spoofed_data, base_dir=base_dir)
    assert restored.bin_dir == base_dir.resolve() / "bin"


def test_workspace_paths_ensure_directories(tmp_path: Path) -> None:
    """Verify that ensure_directories creates active workspace folders without creating input/."""
    base_dir = tmp_path / "custom_root"
    paths = WorkspacePaths.default(base_dir)
    for p in (paths.db_dir, paths.output_dir, paths.logs_dir, paths.bin_dir, paths.archive_dir):
        assert not p.exists()

    paths.ensure_directories()

    for p in (paths.db_dir, paths.output_dir, paths.logs_dir, paths.bin_dir, paths.archive_dir):
        assert p.is_dir()
    assert not (base_dir / "input").exists()


def test_app_settings_default_and_roundtrip(tmp_path: Path) -> None:
    """Verify default settings initialization and JSON roundtrip."""
    base_dir = tmp_path / "app_root"

    settings = AppSettings.default(base_dir)
    payload = settings.to_dict()
    restored = AppSettings.from_dict(payload, base_dir=base_dir)

    assert settings.theme == ThemeMode.SYSTEM
    assert settings.scan_mode == ScanMode.QUICK
    assert settings.split_threshold_seconds == DEFAULT_SPLIT_THRESHOLD_SECONDS
    assert settings.split_segment_seconds == DEFAULT_SPLIT_SEGMENT_SECONDS
    assert settings.max_concurrent_downloads == DEFAULT_MAX_CONCURRENT_DOWNLOADS
    assert settings.fp_worker_count == DEFAULT_FP_WORKER_COUNT
    assert restored.to_dict() == payload


def test_app_settings_legacy_harvester_fields_backward_compatibility(tmp_path: Path) -> None:
    """Verify legacy settings payloads lacking harvester fields deserialize with defaults."""
    legacy_dict = {
        "paths": WorkspacePaths.default(tmp_path).to_dict(),
        "theme": "dark",
        "scan_mode": "quick",
        "split_long_audio": True,
        "split_threshold_seconds": 720,
        "split_segment_seconds": 360,
        "max_concurrent_downloads": 4,
        "fp_worker_count": 4,
        "keep_downloaded_audio": False,
    }

    settings = AppSettings.from_dict(legacy_dict, base_dir=tmp_path)

    assert settings.cookies_browser == BrowserCookieSource.NONE
    assert settings.skip_already_fingerprinted is True
    assert not hasattr(settings, "extra_ytdlp_args")
    assert settings.download_socket_timeout_seconds == 30
    assert settings.download_max_retries == 5
    assert settings.download_force_ipv4 is True
    assert settings.download_request_delay_seconds == 0.5

    invalid_dict = dict(legacy_dict)
    invalid_dict["cookies_browser"] = "unsupported_browser"
    with pytest.raises(ConfigurationError, match="Invalid browser cookie source"):
        AppSettings.from_dict(invalid_dict, base_dir=tmp_path)


def test_app_settings_download_resilience_defaults_and_legacy_extra_args_ignored(
    tmp_path: Path,
) -> None:
    """Verify new resilience defaults, removal of extra_ytdlp_args, and legacy JSON tolerance."""
    settings = AppSettings.default(tmp_path)

    assert settings.max_concurrent_downloads == 2
    assert settings.download_socket_timeout_seconds == 30
    assert settings.download_max_retries == 5
    assert settings.download_force_ipv4 is True
    assert settings.download_request_delay_seconds == 0.5
    assert not hasattr(settings, "extra_ytdlp_args")
    assert "extra_ytdlp_args" not in settings.to_dict()

    legacy_payload = settings.to_dict()
    legacy_payload["extra_ytdlp_args"] = "--impersonate chrome"
    restored = AppSettings.from_dict(legacy_payload, base_dir=tmp_path)

    assert not hasattr(restored, "extra_ytdlp_args")
    assert "extra_ytdlp_args" not in restored.to_dict()
    assert restored.download_socket_timeout_seconds == 30
    assert restored.download_max_retries == 5
    assert restored.download_force_ipv4 is True
    assert restored.download_request_delay_seconds == 0.5


def test_download_resilience_config_defaults_and_bounds() -> None:
    """Verify DownloadResilienceConfig defaults, immutability, and validation bounds."""
    default_cfg = DownloadResilienceConfig()
    assert default_cfg.socket_timeout_seconds == 30
    assert default_cfg.max_retries == 5
    assert default_cfg.force_ipv4 is True
    assert default_cfg.request_delay_seconds == 0.5

    custom_cfg = DownloadResilienceConfig(
        socket_timeout_seconds=120,
        max_retries=0,
        force_ipv4=False,
        request_delay_seconds=0.0,
    )
    assert custom_cfg.socket_timeout_seconds == 120
    assert custom_cfg.max_retries == 0
    assert custom_cfg.force_ipv4 is False
    assert custom_cfg.request_delay_seconds == 0.0

    with pytest.raises(ConfigurationError, match="socket_timeout_seconds"):
        DownloadResilienceConfig(socket_timeout_seconds=4)
    with pytest.raises(ConfigurationError, match="socket_timeout_seconds"):
        DownloadResilienceConfig(socket_timeout_seconds=301)
    with pytest.raises(ConfigurationError, match="max_retries"):
        DownloadResilienceConfig(max_retries=-1)
    with pytest.raises(ConfigurationError, match="max_retries"):
        DownloadResilienceConfig(max_retries=21)
    with pytest.raises(ConfigurationError, match="request_delay_seconds"):
        DownloadResilienceConfig(request_delay_seconds=-0.1)
    with pytest.raises(ConfigurationError, match="request_delay_seconds"):
        DownloadResilienceConfig(request_delay_seconds=30.1)


@pytest.mark.parametrize(
    ("kwargs", "expected_msg"),
    [
        ({"split_threshold_seconds": 0}, "split_threshold_seconds must be >="),
        ({"split_segment_seconds": 0}, "split_segment_seconds must be >="),
        (
            {"split_segment_seconds": 800, "split_threshold_seconds": 720},
            "cannot exceed split_threshold_seconds",
        ),
        ({"max_concurrent_downloads": 0}, "max_concurrent_downloads must be >="),
        ({"fp_worker_count": -1}, "fp_worker_count must be >="),
        ({"download_socket_timeout_seconds": 4}, "download_socket_timeout_seconds"),
        ({"download_socket_timeout_seconds": 301}, "download_socket_timeout_seconds"),
        ({"download_max_retries": -1}, "download_max_retries"),
        ({"download_max_retries": 21}, "download_max_retries"),
        ({"download_request_delay_seconds": -0.1}, "download_request_delay_seconds"),
        ({"download_request_delay_seconds": 30.1}, "download_request_delay_seconds"),
    ],
)
def test_app_settings_rejects_invalid_numeric_bounds(
    tmp_path: Path, kwargs: dict[str, int | float], expected_msg: str
) -> None:
    """Verify that boundary violations raise ConfigurationError."""
    paths = WorkspacePaths.default(tmp_path)

    with pytest.raises(ConfigurationError, match=expected_msg):
        AppSettings(paths=paths, **kwargs)


def test_app_settings_coerces_and_validates_enums(tmp_path: Path) -> None:
    """Verify enum coercion and error handling for unknown enum variants."""
    paths = WorkspacePaths.default(tmp_path)

    settings = AppSettings(
        paths=paths,
        theme="light",  # type: ignore[arg-type]
        scan_mode="long",  # type: ignore[arg-type]
    )

    assert settings.theme == ThemeMode.LIGHT
    assert settings.scan_mode == ScanMode.LONG

    with pytest.raises(ConfigurationError, match="Invalid theme mode"):
        AppSettings(paths=paths, theme="invalid_theme")  # type: ignore[arg-type]

    with pytest.raises(ConfigurationError, match="Invalid scan mode"):
        AppSettings(paths=paths, scan_mode="invalid_scan")  # type: ignore[arg-type]


def test_secret_credentials_masks_repr_and_str() -> None:
    """Verify that credentials are never exposed through repr or str representations."""
    creds = SecretCredentials(
        acoustid_api_key="  secret_acoustid_123  ",
        audiotag_api_key="secret_audiotag_456",
        discord_webhook_url="https://discord.com/api/webhooks/123/xyz",
    )

    repr_str = repr(creds)
    str_val = str(creds)

    assert creds.acoustid_api_key == "secret_acoustid_123"
    assert creds.has_acoustid is True
    assert creds.has_audiotag is True
    assert creds.has_discord_webhook is True
    assert "secret_acoustid_123" not in repr_str
    assert "secret_audiotag_456" not in repr_str
    assert "https://discord.com" not in repr_str
    assert REDACTED_SECRET_PLACEHOLDER in repr_str
    assert repr_str == str_val


def test_secrets_store_returns_empty_when_file_missing(tmp_path: Path) -> None:
    """Verify that a missing secrets file returns empty SecretCredentials."""
    secrets_file = tmp_path / "non_existent_secrets.json"
    store = SecretsStore(secrets_file)

    creds = store.load()

    assert creds.acoustid_api_key == ""
    assert creds.audiotag_api_key == ""
    assert creds.discord_webhook_url == ""
    assert creds.has_acoustid is False


def test_secrets_store_atomic_save_and_load(tmp_path: Path) -> None:
    """Verify atomic persistence and subsequent loading of SecretCredentials."""
    secrets_file = tmp_path / "subfolder" / ".secrets.json"
    store = SecretsStore(secrets_file)
    creds = SecretCredentials(
        acoustid_api_key="acoustid_token",
        audiotag_api_key="audiotag_token",
        discord_webhook_url="https://discord.com/api/webhook/test",
    )

    store.save(creds)
    loaded = store.load()

    assert secrets_file.is_file()
    assert list(secrets_file.parent.glob("*.tmp")) == []
    assert loaded.acoustid_api_key == "acoustid_token"
    assert loaded.audiotag_api_key == "audiotag_token"
    assert loaded.discord_webhook_url == "https://discord.com/api/webhook/test"


def test_scan_candidate_record_validation(tmp_path: Path) -> None:
    """Verify validation and attributes of ScanCandidateRecord."""
    valid_path = tmp_path / "song.mp3"
    rec = ScanCandidateRecord(
        file_path=valid_path,
        file_name="song.mp3",
        relative_path="lostwave/song.mp3",
        file_size_bytes=1024,
        duration_seconds=180.5,
        status=ScanCandidateStatus.PENDING,
    )
    assert rec.file_name == "song.mp3"
    assert rec.status == ScanCandidateStatus.PENDING
    assert rec.duration_seconds == 180.5

    with pytest.raises(ConfigurationError, match="file_path cannot be empty"):
        ScanCandidateRecord(
            file_path=Path(""),
            file_name="s.mp3",
            relative_path="s.mp3",
            file_size_bytes=10,
        )

    with pytest.raises(ConfigurationError, match="file_size_bytes must be >= 0"):
        ScanCandidateRecord(
            file_path=valid_path,
            file_name="s.mp3",
            relative_path="s.mp3",
            file_size_bytes=-1,
        )

    with pytest.raises(ConfigurationError, match="duration_seconds must be >= 0"):
        ScanCandidateRecord(
            file_path=valid_path,
            file_name="s.mp3",
            relative_path="s.mp3",
            file_size_bytes=10,
            duration_seconds=-5.0,
        )


def test_scan_match_record_validation() -> None:
    """Verify validation and attributes of ScanMatchRecord."""
    match = ScanMatchRecord(
        candidate_id=1,
        matched_track="Lost Track 1984",
        matched_database="commercials.pklz",
        aligned_hashes=12,
        raw_hashes=45,
        offset_seconds=14.2,
        confidence=0.85,
    )
    assert match.candidate_id == 1
    assert match.aligned_hashes == 12
    assert match.matched_track == "Lost Track 1984"

    with pytest.raises(ConfigurationError, match="candidate_id must be >= 1"):
        ScanMatchRecord(
            candidate_id=0,
            matched_track="Test",
            matched_database="db.pklz",
        )

    with pytest.raises(ConfigurationError, match="matched_track cannot be empty"):
        ScanMatchRecord(
            candidate_id=1,
            matched_track="",
            matched_database="db.pklz",
        )

    with pytest.raises(ConfigurationError, match="aligned_hashes must be >= 0"):
        ScanMatchRecord(
            candidate_id=1,
            matched_track="Test",
            matched_database="db.pklz",
            aligned_hashes=-1,
        )


def test_local_match_result_and_options(tmp_path: Path) -> None:
    """Verify LocalMatchResult and MatchOptions validation."""
    audio_path = tmp_path / "query.mp3"
    db_path = tmp_path / "reference.pklz"

    options = MatchOptions(
        target_databases=(db_path,),
        stop_on_first_match=True,
        min_aligned_hashes=5,
        early_stop_threshold=15,
        enabled_engines=(ENGINE_NAME_AUDFPRINT, ENGINE_NAME_SHAZAM),
    )
    assert options.stop_on_first_match is True
    assert len(options.target_databases) == 1
    assert options.enabled_engines == (ENGINE_NAME_AUDFPRINT, ENGINE_NAME_SHAZAM)

    with pytest.raises(ConfigurationError, match="min_aligned_hashes must be >= 1"):
        MatchOptions(min_aligned_hashes=0)

    with pytest.raises(ConfigurationError, match="early_stop_threshold"):
        MatchOptions(min_aligned_hashes=20, early_stop_threshold=10)

    with pytest.raises(ConfigurationError, match="Invalid engine in enabled_engines"):
        MatchOptions(enabled_engines=("unsupported_engine",))

    result = LocalMatchResult(
        candidate_path=audio_path,
        candidate_id=5,
        databases_searched=3,
        elapsed_seconds=1.25,
        early_stopped=True,
    )
    assert result.candidate_id == 5
    assert result.early_stopped is True


def test_app_settings_long_scan_configuration(tmp_path: Path) -> None:
    """Verify AppSettings handling of long scan parameters."""
    base_dir = tmp_path / "app_root"
    settings = AppSettings.default(base_dir)

    assert settings.long_scan_semitones == DEFAULT_LONG_SCAN_SEMITONE_STEPS
    assert settings.long_scan_speed_drifts == DEFAULT_LONG_SCAN_SPEED_DRIFT_STEPS
    assert settings.allow_cloud_long_scan is DEFAULT_ALLOW_CLOUD_LONG_SCAN

    custom_dict = settings.to_dict()
    custom_dict["long_scan_semitones"] = [-1.5, 1.5]
    custom_dict["long_scan_speed_drifts"] = [-3.0, 3.0]
    custom_dict["allow_cloud_long_scan"] = True

    restored = AppSettings.from_dict(custom_dict, base_dir=base_dir)
    assert restored.long_scan_semitones == (-1.5, 1.5)
    assert restored.long_scan_speed_drifts == (-3.0, 3.0)
    assert restored.allow_cloud_long_scan is True

    with pytest.raises(ConfigurationError, match="Invalid long_scan_semitones"):
        AppSettings(
            paths=settings.paths,
            long_scan_semitones=["invalid_num"],  # type: ignore[arg-type]
        )

    with pytest.raises(ConfigurationError, match="Invalid long_scan_speed_drifts"):
        AppSettings(
            paths=settings.paths,
            long_scan_speed_drifts=["invalid_num"],  # type: ignore[arg-type]
        )


def test_match_options_long_scan_fields() -> None:
    """Verify MatchOptions long scan parameter validation."""
    options = MatchOptions(
        scan_mode=ScanMode.LONG,
        semitone_steps=(-1.0, 1.0),
        speed_drift_steps=(-2.0, 2.0),
        allow_cloud_long_scan=True,
    )
    assert options.scan_mode == ScanMode.LONG
    assert options.semitone_steps == (-1.0, 1.0)
    assert options.speed_drift_steps == (-2.0, 2.0)
    assert options.allow_cloud_long_scan is True

    coerced = MatchOptions(scan_mode="both")  # type: ignore[arg-type]
    assert coerced.scan_mode == ScanMode.BOTH

    with pytest.raises(ConfigurationError, match="Invalid scan mode in MatchOptions"):
        MatchOptions(scan_mode="invalid")  # type: ignore[arg-type]

    with pytest.raises(ConfigurationError, match="Invalid semitone_steps"):
        MatchOptions(semitone_steps=["bad_value"])  # type: ignore[arg-type]

    with pytest.raises(ConfigurationError, match="Invalid speed_drift_steps"):
        MatchOptions(speed_drift_steps=["bad_value"])  # type: ignore[arg-type]


def test_secrets_store_error_paths_and_atomic_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify SecretsStore raises ConfigurationError on malformed/unreadable data and cleans temp files."""
    store_path = tmp_path / "nested" / "secrets.json"
    store = SecretsStore(store_path)
    assert store.path == store_path.resolve()

    store_path.parent.mkdir(parents=True, exist_ok=True)
    store_path.write_text("{broken json", encoding="utf-8")
    with pytest.raises(ConfigurationError, match="Invalid JSON in secrets file"):
        store.load()

    store_path.write_text('["not", "a", "mapping"]', encoding="utf-8")
    with pytest.raises(ConfigurationError, match="expected JSON object"):
        store.load()

    # Unreadable file OSError -> ConfigurationError (scoped context avoids monkeypatch.undo())
    original_read_text = Path.read_text

    def _fail_read_text(self: Path, *args: object, **kwargs: object) -> str:
        if self == store.path:
            raise OSError("permission denied")
        return original_read_text(self, *args, **kwargs)  # type: ignore[arg-type]

    with monkeypatch.context() as mp:
        mp.setattr(Path, "read_text", _fail_read_text)
        with pytest.raises(ConfigurationError):
            store.load()

    # Save failure (os.replace OSError) -> ConfigurationError and no leftover .tmp files
    def _fail_replace(src: object, dst: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("src.core.config.secrets_store.os.replace", _fail_replace)
    with pytest.raises(ConfigurationError):
        store.save(SecretCredentials(acoustid_api_key="k", audiotag_api_key="a"))

    assert list(store_path.parent.glob("*.tmp")) == []
