"""Settings persistence — ~/.config/gtop-tui/settings.json (XDG)."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .models import AppSettings


def default_settings_path() -> Path:
    if (os.environ.get("XDG_CONFIG_HOME") or "").strip():
        base = Path(os.environ["XDG_CONFIG_HOME"])
    else:
        base = Path(os.path.expanduser("~")) / ".config"
    return base / "gtop-tui" / "settings.json"


class SettingsStore:
    def __init__(self, file_path: Path | None = None):
        if file_path is None:
            file_path = default_settings_path()
        self.file_path = file_path

    def load(self) -> AppSettings:
        try:
            with open(self.file_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return AppSettings.from_dict(data)
        except (OSError, ValueError, KeyError):
            return AppSettings()

    def save(self, settings: AppSettings) -> None:
        try:
            self.file_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.file_path.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(settings.to_dict(), fh, ensure_ascii=False, indent=2, sort_keys=True)
            os.replace(tmp, self.file_path)
        except OSError:
            pass
