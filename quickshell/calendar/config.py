"""User preferences. Calendar visibility and switched-off accounts belong to the database."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import tempfile
import tomllib
from locks import FileLock

LOCK_SECONDS = 5


class ConfigError(ValueError):
    pass


class ConfigChanged(ConfigError):
    pass


def config_path():
    return Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "quickshell-calendar/config.toml"


@dataclass(frozen=True)
class Settings:
    default_calendar: str | None = None
    first_weekday: str = "monday"
    background_sync: bool = True
    reminders: bool = True

    def validated(self):
        if self.default_calendar is not None and (not isinstance(self.default_calendar, str) or not self.default_calendar):
            raise ConfigError("default_calendar must be a calendar ID")
        if self.first_weekday not in ("monday", "sunday"):
            raise ConfigError("first_weekday must be monday or sunday")
        for name in ("background_sync", "reminders"):
            if type(getattr(self, name)) is not bool:
                raise ConfigError(f"{name} must be true or false")
        return self

    def as_dict(self):
        return dict(vars(self))

    def toml(self):
        self.validated()
        lines = ["schema_version = 1"]
        if self.default_calendar is not None:
            lines.append(f"default_calendar = {json.dumps(self.default_calendar)}")
        lines += [f'first_weekday = "{self.first_weekday}"', f"background_sync = {str(self.background_sync).lower()}",
                  f"reminders = {str(self.reminders).lower()}"]
        return "\n".join(lines) + "\n"


def from_dict(values):
    if not isinstance(values, dict) or set(values) != set(vars(Settings())):
        raise ConfigError("Settings need default_calendar, first_weekday, background_sync and reminders")
    return Settings(**values).validated()


def _read():
    try:
        return config_path().read_bytes()
    except FileNotFoundError:
        return b""


def _revision(raw):
    return hashlib.sha256(raw).hexdigest()[:16]


def load():
    """Return the settings, the file revision, and a problem when the file is unusable."""
    raw = _read()
    if not raw:
        return Settings(), _revision(raw), None
    try:
        data = tomllib.loads(raw.decode())
        if type(data.get("schema_version")) is not int or data.pop("schema_version") != 1:
            raise ConfigError("unsupported schema_version, expected 1")
        return from_dict({"default_calendar": None, "reminders": True, **data}), _revision(raw), None
    except (tomllib.TOMLDecodeError, UnicodeError, ConfigError) as exc:
        return Settings(), _revision(raw), {"code": "settings_broken", "message": f"Cannot use {config_path()}: {exc}"}


def save(settings, revision):
    """Replace exactly the file the caller read, or fail when it changed. Return the new revision."""
    content = settings.toml().encode()
    target = config_path()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with FileLock(target.parent / ".config.lock", LOCK_SECONDS):
        if _revision(_read()) != revision:
            raise ConfigChanged("The settings file changed. Check the current settings and save again.")
        staged = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
                staged = Path(stream.name)
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(staged, target)
            staged = None
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)
    return _revision(content)
