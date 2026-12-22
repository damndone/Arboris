"""Lay out saved event-time estimates on common axes for the offline HTML report."""
from math import isfinite


def _numeric(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def event_figure_axes(tables):
    selected = [table for table in tables if table.get("kind") == "event_study"]
    scopes = [tuple((table.get("specification") or {}).get(key)
                    for key in ("outcome", "entity_col", "time_col", "cohort_col")) for table in selected]
    if selected and all(scopes[0]) and all(scope == scopes[0] for scope in scopes):
        return [_panel_extent(selected)] * len(selected)
    return [_panel_extent([table]) for table in selected]


def _panel_extent(tables):
    times = set()
    bounds = [0]
    for table in tables:
        for row in table["rows"]:
            period, estimate, _, *remaining = row
            if _numeric(period) and _numeric(estimate):
                times.add(period)
                bounds.append(estimate)
                bounds.extend(value for value in remaining[:4] if _numeric(value))
    if not times:
        return None
    ticks = sorted(times)
    if len(ticks) > 8:
        ticks = [ticks[round(i * (len(ticks) - 1) / 6)] for i in range(7)]
    if min(times) < 0 < max(times):
        ticks = sorted({*ticks, 0})
    left, right = min(times), max(times)
    low, high = min(bounds), max(bounds)
    return {"left": left if left < right else left - 1, "right": right if left < right else right + 1,
            "low": low if low < high else -1, "high": high if low < high else 1, "ticks": ticks}
