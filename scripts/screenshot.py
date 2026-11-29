"""Headless integration smoke + screenshot generator.

Enables a set of real hosts (in a THROWAWAY settings file), runs the app on
the Textual headless driver, waits for the first poll round, and exports SVG
screenshots of each view. Never touches the user's real settings.

Usage:
    uv run python scripts/screenshot.py <ssh-alias> [more-aliases...]
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

from gtop.app import GTopApp
from gtop.models import AppSettings, ManualHostOverride
from gtop.settings_store import SettingsStore
from gtop.store import ClusterMonitorStore


async def run(aliases: list[str], out_dir: Path) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="gtop-shot-"))
    settings_store = SettingsStore(tmp / "settings.json")
    settings = AppSettings(refresh_interval_seconds=2.0, ssh_timeout_seconds=15.0)
    settings.manual_overrides = {a: ManualHostOverride.force_enable for a in aliases}
    settings_store.save(settings)

    store = ClusterMonitorStore(settings_store=settings_store)
    app = GTopApp(store=store)

    async with app.run_test(size=(160, 50)) as pilot:
        await asyncio.sleep(8)  # first poll round + refresh
        await pilot.pause()
        for key, name in [("2", "overview"), ("3", "idle"), ("5", "slurm")]:
            await pilot.press(key)
            app._tick()
            await pilot.pause()
            svg = app.export_screenshot(title=f"gtop-tui {name}")
            out = out_dir / f"gtop-{name}.svg"
            out.write_text(svg, encoding="utf-8")
            print(f"saved {out}")
        await pilot.press("q")
    await store.shutdown() if store._poll_task else None


def main() -> int:
    aliases = sys.argv[1:]
    if not aliases:
        raise SystemExit(__doc__ or "usage: screenshot.py <ssh-alias>...")
    out_dir = Path(tempfile.gettempdir()) / "gtop-screenshots"
    out_dir.mkdir(exist_ok=True)
    asyncio.run(run(aliases, out_dir))
    print(f"output dir: {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
