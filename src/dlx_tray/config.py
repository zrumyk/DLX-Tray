"""Load user preferences and development overrides at application startup."""

from __future__ import annotations

import ipaddress
import json
import locale
import os
import re
import sys
from ntpath import basename
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal, Self

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    Field,
    PrivateAttr,
    SecretStr,
    ValidationError,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    EnvSettingsSource,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from dlx_tray import APP_NAME
from dlx_tray._file_lock import file_lock
from dlx_tray.contracts.ai_models import (
    EXTRACT_TERMS_LEGACY_MAX_UNITS,
    EXTRACT_TERMS_MAX_UNITS,
)
from dlx_tray.core.chunker import DEFAULT_MAX_UNITS, DLX_MAX_UNITS, MIN_MAX_UNITS
from dlx_tray.core.models import (
    Formality,
    Language,
    StylisticRegister,
    TranslationOptions,
)
from dlx_tray.core.retry import DEFAULT_REQUEST_DELAY
from dlx_tray.secrets import GeminiPlan

type UiLanguage = Literal["en", "uk"]
type Theme = Literal["system", "light", "dark"]
type LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]
type DlxMode = Literal["dlx_with_deepl_fallback", "dlx_only", "official_only"]

# The owner accepted its cost and quality on 26 December 2026 (ADR-095). While it is off, the UI
# shows AI as "Coming soon" and no request goes to Gemini. Saved keys, glossaries and notes stay.
AI_AVAILABLE: bool = True
# AI for images is complete but not released (ADR-096). Until then DLX translates them.
IMAGES_AI_AVAILABLE: bool = False

DEFAULT_SELECTION_HOTKEY = "Ctrl+C,C"
DEFAULT_CAPTURE_HOTKEY = "Ctrl+Shift+Y"
_SETTINGS_VERSION = 3
_LEGACY_REQUEST_DELAY = 2.5
MAX_IGNORED_APPS = 100


def program_name(path: str) -> str:
    """The file name of a program as it is compared, or nothing if it is none."""
    name = basename(path.strip()).casefold()
    return name if name.endswith(".exe") and 4 < len(name) <= 255 else ""


# This belongs to one computer.
LOCAL_PREFERENCES = frozenset({"window_geometry"})


class PageStyle(BaseModel):
    """What AI has to know on one page. The careful mode and the check are not kept."""

    style: StylisticRegister = StylisticRegister.NEUTRAL
    style_context: str = ""
    include_notes: bool = False

    @field_validator("style_context")
    @classmethod
    def _normalize_style_context(cls, value: str) -> str:
        return TranslationOptions(style_context=value).style_context

    @classmethod
    def of(cls, options: TranslationOptions) -> Self:
        return cls(
            style=options.register,
            style_context=options.style_context,
            include_notes=options.include_notes,
        )

    @property
    def options(self) -> TranslationOptions:
        return TranslationOptions(
            register=self.style,
            style_context=self.style_context,
            include_notes=self.include_notes,
        )


def is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    normalized = host.strip("[]").lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def app_data_dir() -> Path:
    if appdata := os.getenv("APPDATA"):
        return Path(appdata) / APP_NAME
    return Path.home() / "AppData" / "Roaming" / APP_NAME


def system_ui_language() -> UiLanguage:
    language, _ = locale.getlocale()
    primary = (language or "").lower().replace("-", "_").split("_", 1)[0]
    return "uk" if primary in {"uk", "ukrainian"} else "en"


def _read_preferences(path: Path) -> dict[str, object]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("settings.json must contain a JSON object")
    return data


def _write_preferences(path: Path, data: dict[str, object]) -> None:
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _needs_migration(data: dict[str, object]) -> bool:
    return data.get("settings_version", 1) in (1, 2)


def _migrate_preferences(data: dict[str, object]) -> None:
    if "settings_version" not in data and data.get("request_delay") == _LEGACY_REQUEST_DELAY:
        data["request_delay"] = DEFAULT_REQUEST_DELAY
    if not _needs_migration(data):
        return
    legacy_mode = data.pop("provider_mode", "automatic")
    if "dlx_mode" not in data:
        data["dlx_mode"] = (
            "dlx_with_deepl_fallback" if legacy_mode in ("automatic", "cloud_only") else legacy_mode
        )
    data["settings_version"] = _SETTINGS_VERSION
    data.pop("hybrid_dlx_threshold", None)
    data.pop("cloud_api_token", None)


class NewerSettingsError(ValueError):
    """The settings come from a later version of the app."""


def portable_preferences(data: dict[str, object]) -> dict[str, object]:
    """Return the settings that also make sense on another computer, without what is not valid."""
    data = dict(data)
    if "settings_version" in data or "provider_mode" in data:
        _migrate_preferences(data)
    version = data.get("settings_version", _SETTINGS_VERSION)
    if not isinstance(version, int) or version > _SETTINGS_VERSION:
        raise NewerSettingsError
    # Keys and tokens are excluded fields, so an old file cannot bring them along either.
    known = {name for name, field in Settings.model_fields.items() if not field.exclude}
    data = {name: data[name] for name in (known - LOCAL_PREFERENCES) & data.keys()}
    try:
        Settings.model_validate(data)
    except ValidationError as exc:
        for name in {str(error["loc"][0]) for error in exc.errors() if error["loc"]}:
            data.pop(name, None)
        Settings.model_validate(data)
    return data


class Settings(BaseSettings):
    """Effective preferences, with environment and dotenv taking priority over JSON."""

    model_config = SettingsConfigDict(
        env_prefix="DLX_",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        validate_assignment=True,
        hide_input_in_errors=True,
    )

    settings_version: int = Field(default=_SETTINGS_VERSION, ge=1)
    source_lang: Language = Language.AUTO
    target_lang: Language = Language.UK
    window_geometry: str | None = None
    dlx_mode: DlxMode = "dlx_with_deepl_fallback"
    # Dollars for the paid Gemini key. Zero keeps it unused.
    gemini_daily_limit: float = Field(default=2.0, ge=0, le=1_000)
    gemini_monthly_limit: float = Field(default=10.0, ge=0, le=1_000)
    # Seconds to wait for the free key before the paid one is used.
    gemini_text_pause: int = Field(default=15, ge=0, le=60)
    gemini_file_pause: int = Field(default=60, ge=0, le=60)
    # Half the price for files on the paid key, for answers that can take minutes.
    gemini_flex_files: bool = False
    term_extraction_budget: int = Field(
        default=EXTRACT_TERMS_MAX_UNITS, ge=MIN_MAX_UNITS, le=EXTRACT_TERMS_LEGACY_MAX_UNITS
    )
    chunk_size: int = Field(default=DEFAULT_MAX_UNITS, ge=200, le=DLX_MAX_UNITS)
    request_delay: float = Field(default=DEFAULT_REQUEST_DELAY, ge=0, le=10)
    dlx_concurrency: int = Field(default=2, ge=1, le=2)
    retries: int = Field(default=3, ge=0)
    formality: Formality = Formality.DEFAULT
    # The choices for AI on the Text page.
    stylistic_register: StylisticRegister = StylisticRegister.NEUTRAL
    style_context: str = ""
    include_notes: bool = False
    # Those of the other pages. The first start with them takes the ones of the Text page.
    file_style: PageStyle | None = None
    image_style: PageStyle | None = None
    translate_while_typing: bool = False
    history_enabled: bool = True
    history_limit: int = Field(default=500, ge=1)
    cache_enabled: bool = True
    theme: Theme = "system"
    ui_language: UiLanguage = Field(default_factory=system_ui_language)
    selection_hotkey: str = DEFAULT_SELECTION_HOTKEY
    capture_hotkey: str = DEFAULT_CAPTURE_HOTKEY
    # File names of programs in which no shortcut works.
    ignored_apps: Annotated[tuple[str, ...], NoDecode] = ()
    # The language that the Images page reads.
    image_lang: Language = Language.AUTO
    check_updates: bool = True
    # The target over the screen. Until the first choice there it follows the Text page.
    screen_lang: Language | None = None
    # The target of the popup. Until the first choice there it follows the Text page.
    popup_lang: Language | None = None
    # Where the popup sends a text that is already in the target language. At first English.
    second_lang: Language | None = None
    # The language of the text over the screen. At first it is the one of the Images page.
    screen_source_lang: Language | None = None
    # The saved glossaries in use, one for each pair of languages.
    chosen_glossaries: tuple[int, ...] = ()
    # One switch for all of them. The choice stays.
    glossaries_paused: bool = False

    deepl_api_key: SecretStr | None = Field(default=None, exclude=True, repr=False)
    gemini_free_key: SecretStr | None = Field(default=None, exclude=True, repr=False)
    gemini_paid_key: SecretStr | None = Field(default=None, exclude=True, repr=False)
    deeplx_token: SecretStr | None = Field(default=None, exclude=True, repr=False)
    deeplx_url: AnyHttpUrl | None = Field(default=None, exclude=True, repr=False)
    # Replaces GitHub in tests.
    update_url: AnyHttpUrl | None = Field(default=None, exclude=True, repr=False)
    log_level: LogLevel = Field(default="INFO", exclude=True)

    _overridden_preferences: set[str] = PrivateAttr(default_factory=set)
    _capture_hotkey_cleared: bool = PrivateAttr(default=False)
    _migration_error: str | None = PrivateAttr(default=None)

    @field_validator("term_extraction_budget")
    @classmethod
    def _cap_term_extraction_budget(cls, value: int) -> int:
        # Profiles and environment overrides from v3.0 could request up to 60,000 units.
        return min(value, EXTRACT_TERMS_MAX_UNITS)

    @field_validator("update_url")
    @classmethod
    def _validate_update_url(cls, value: AnyHttpUrl | None) -> AnyHttpUrl | None:
        if value is not None and not is_loopback_host(value.host):
            raise ValueError("The update address can only be on this computer")
        return value

    @model_validator(mode="after")
    def _validate_deeplx_transport(self) -> Self:
        if (
            self.deeplx_url is not None
            and self.deeplx_token is not None
            and self.deeplx_token.get_secret_value().strip()
            and self.deeplx_url.scheme != "https"
            and not is_loopback_host(self.deeplx_url.host)
        ):
            raise ValueError("Authenticated remote DLX URL must use https://")
        return self

    @field_validator("style_context")
    @classmethod
    def _normalize_style_context(cls, value: str) -> str:
        return TranslationOptions(style_context=value).style_context

    @field_validator("selection_hotkey", mode="before")
    @classmethod
    def _validate_selection_hotkey(cls, value: object) -> str:
        if isinstance(value, str):
            shortcut = value.strip().upper()
            if shortcut == DEFAULT_SELECTION_HOTKEY.upper():
                return DEFAULT_SELECTION_HOTKEY
        return cls._letter_shortcut(value)

    @field_validator("capture_hotkey", mode="before")
    @classmethod
    def _validate_capture_hotkey(cls, value: object) -> str:
        return cls._letter_shortcut(value)

    @staticmethod
    def _letter_shortcut(value: object) -> str:
        if isinstance(value, str):
            shortcut = value.strip().upper()
            if re.fullmatch(r"CTRL\+SHIFT\+[A-Z]", shortcut):
                return "Ctrl+Shift+" + shortcut[-1]
            if not shortcut:
                return ""
        raise ValueError("invalid hotkey")

    @property
    def usable_capture_hotkey(self) -> str:
        """The capture shortcut, unless an older profile uses the same keys for the selection."""
        return "" if self.capture_hotkey == self.selection_hotkey else self.capture_hotkey

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # load() reads the ambient sources once to track which fields are temporary.
        return (init_settings,)

    @field_validator(
        "source_lang",
        "target_lang",
        "image_lang",
        "screen_lang",
        "screen_source_lang",
        "popup_lang",
        "second_lang",
        mode="before",
    )
    @classmethod
    def _parse_language(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        try:
            return Language.from_code(value)
        except ValueError:
            raise ValueError("Unknown language code") from None

    @field_validator("source_lang", "image_lang", "screen_source_lang")
    @classmethod
    def _validate_source(cls, value: Language | None) -> Language | None:
        if value is not None and not value.can_be_source:
            raise ValueError("Regional language variants are valid only as targets")
        return value

    @field_validator("target_lang", "screen_lang", "popup_lang", "second_lang")
    @classmethod
    def _validate_target(cls, value: Language | None) -> Language | None:
        if value is not None and not value.can_be_target:
            raise ValueError("The target language must be specified")
        return value

    @property
    def gemini_keys(self) -> dict[GeminiPlan, SecretStr | None]:
        return {"free": self.gemini_free_key, "paid": self.gemini_paid_key}

    @property
    def max_attempts(self) -> int:
        """Convert retries into the total attempt budget expected by RetryPolicy."""
        return 1 + self.retries

    @field_validator("chosen_glossaries", mode="before")
    @classmethod
    def _optional_glossaries(cls, value: object) -> object:
        # A damaged list must not keep the app from starting.
        if not isinstance(value, list | tuple):
            return ()
        return tuple(item for item in value if type(item) is int and item > 0)

    @field_validator("ignored_apps", mode="before")
    @classmethod
    def _optional_apps(cls, value: object) -> object:
        if isinstance(value, str):
            # From the environment, for example "game.exe; other.exe".
            value = re.split(r"[;,]", value)
        # A damaged list must not keep the app from starting.
        if not isinstance(value, list | tuple):
            return ()
        names = [program_name(item) for item in value if isinstance(item, str)]
        return tuple(dict.fromkeys(name for name in names if name))[:MAX_IGNORED_APPS]

    @field_validator("glossaries_paused", mode="wrap")
    @classmethod
    def _optional_pause(cls, value: object, read: ValidatorFunctionWrapHandler) -> bool:
        # A damaged value must not keep the app from starting.
        try:
            return read(value)
        except ValidationError:
            return False

    @field_validator("window_geometry", mode="before")
    @classmethod
    def _optional_geometry(cls, value: object) -> str | None:
        return value if isinstance(value, str) else None

    def is_overridden(self, name: str) -> bool:
        return name in self._overridden_preferences

    @property
    def migration_error(self) -> str | None:
        """Return the error type if startup could not persist a migration."""
        return self._migration_error

    @classmethod
    def load(
        cls,
        path: Path | None = None,
        *,
        env_file: Path | None = Path(".env"),
        migrate: bool = False,
    ) -> Self:
        if path is None:
            path = app_data_dir() / "settings.json"
        dotenv = DotEnvSettingsSource(
            cls, env_file=None if getattr(sys, "frozen", False) else env_file
        )
        # Match declared DLX_* fields only, just as for the process environment.
        overrides = EnvSettingsSource.__call__(dotenv) | EnvSettingsSource(cls)()
        overrides.pop("settings_version", None)
        data = _read_preferences(path)
        if migrate and _needs_migration(data):
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with file_lock(path.with_name(f"{path.name}.lock")):
                    data = _read_preferences(path)
                    if _needs_migration(data):
                        _migrate_preferences(data)
                        settings = cls._with_overrides(data, overrides)
                        _write_preferences(path, data)
                        return settings
            except OSError as exc:
                _migrate_preferences(data)
                settings = cls._with_overrides(data, overrides)
                settings._migration_error = type(exc).__name__
                return settings
        # Reading without a write still understands profiles with legacy provider settings.
        if "settings_version" in data or "provider_mode" in data:
            _migrate_preferences(data)
        return cls._with_overrides(data, overrides)

    @classmethod
    def _with_overrides(cls, data: dict[str, object], overrides: dict[str, object]) -> Self:
        preference_fields = {name for name, field in cls.model_fields.items() if not field.exclude}
        preferences = {name: data[name] for name in preference_fields & data.keys()}
        settings = cls.model_validate(preferences | overrides)
        if "capture_hotkey" not in preferences | overrides and not settings.usable_capture_hotkey:
            # A profile from before 4.3 can use these keys for the selection, which goes first.
            settings.capture_hotkey = ""
            settings._capture_hotkey_cleared = True
        settings._overridden_preferences = preference_fields & overrides.keys()
        return settings

    def save(self, path: Path | None = None, *, changes_from: Settings | None = None) -> None:
        """Atomically save preferences, preserving settings unedited since changes_from."""
        if path is None:
            path = app_data_dir() / "settings.json"
        saved = self.model_dump(mode="json", exclude=self._overridden_preferences)
        path.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(path.with_name(f"{path.name}.lock")):
            preserve = self._overridden_preferences.copy()
            if changes_from is not None:
                before = changes_from.model_dump(mode="json")
                preserve.update(name for name, value in saved.items() if before[name] == value)
                if self._capture_hotkey_cleared:
                    # Otherwise the default would come back after the selection gets other keys.
                    preserve.discard("capture_hotkey")
                saved = {name: value for name, value in saved.items() if name not in preserve}
            if preserve or self._migration_error is not None:
                existing = _read_preferences(path)
                _migrate_preferences(existing)
                if self._migration_error is not None:
                    saved["settings_version"] = existing["settings_version"]
                saved.update({name: existing[name] for name in preserve & existing.keys()})

            _write_preferences(path, saved)
