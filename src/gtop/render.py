"""Rich/TUI rendering helpers: bars, sparklines, coloring rules shared by all views."""
from __future__ import annotations

from rich.text import Text

BAR_BLOCKS = " ▏▎▍▌▋▊▉"
FULL_BLOCK = "█"
DIM_DOT = "·"


def util_style(pct: float) -> str:
    if pct >= 80:
        return "red"
    if pct >= 50:
        return "yellow"
    return "green"


def temp_style(temp: float | None) -> str:
    if temp is None:
        return "dim"
    if temp >= 75:
        return "red"
    if temp >= 60:
        return "yellow"
    return "green"


def make_bar(frac: float, width: int = 14, color: str | None = None, show_pct: bool = True) -> Text:
    """A horizontal block bar like `██▊····   73%`."""
    frac = max(0.0, min(1.0, frac / 100.0 if frac > 1.0001 else frac))
    filled = frac * width
    whole = int(filled)
    remainder = filled - whole
    if color is None:
        color = util_style(frac * 100 if frac <= 1 else frac)
    parts = Text()
    if whole > 0:
        parts.append(FULL_BLOCK * whole, style=color)
    if whole < width and remainder > 0.0:
        idx = int(remainder * (len(BAR_BLOCKS) - 1)) + 1
        parts.append(BAR_BLOCKS[min(idx, len(BAR_BLOCKS) - 1)], style=color)
        filled_cells = whole + 1
    else:
        filled_cells = whole
    if filled_cells < width:
        parts.append(DIM_DOT * (width - filled_cells), style="dim")
    if show_pct:
        parts.append(f" {frac * 100:3.0f}%", style=color)
    return parts


def sparkline(values: list[float], width: int = 12, vmax: float = 100.0) -> Text:
    """Unicode sparkline of recent samples, e.g. `▁▃▅█▆`."""
    if not values:
        return Text("", style="dim")
    recent = values[-width:]
    chars = "▁▂▃▄▅▆▇█"
    levels = []
    for v in recent:
        frac = max(0.0, min(1.0, (v / vmax) if vmax > 0 else 0))
        levels.append(chars[min(int(frac * (len(chars) - 1) + 0.5), len(chars) - 1)])
    avg = sum(recent) / len(recent)
    return Text("".join(levels), style=util_style(avg))


def fmt_pct(v: float | None) -> str:
    return "—" if v is None else f"{v:.0f}%"


def fmt_gib(mib: float | None) -> str:
    if mib is None:
        return "—"
    if abs(mib) >= 1024:
        return f"{mib / 1024:.1f}G"
    return f"{mib:.0f}M"


def fmt_mem_pair(used: float | None, total: float | None) -> str:
    if used is None or total is None or total <= 0:
        return "—"
    return f"{fmt_gib(used)} / {fmt_gib(total)}"


def fmt_power(draw: float | None, limit: float | None) -> str:
    if draw is None:
        return "—"
    if limit is not None and limit > 0:
        return f"{draw:.0f} / {limit:.0f}W"
    return f"{draw:.0f}W"


def fmt_temp(t: float | None) -> str:
    return "—" if t is None else f"{t:.0f}°C"


def fmt_ago(ts: float | None, now: float) -> str:
    """Compact `age of last sample`, mirroring `x x x` stale marking."""
    if ts is None:
        return ""
    age = max(0.0, now - ts)
    if age < 1:
        return "刚刚"
    if age < 60:
        return f"{int(age)}s 前"
    if age < 3600:
        return f"{int(age // 60)}m 前"
    return f"{int(age // 3600)}h 前"
