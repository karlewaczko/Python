"""Hilfsfunktionen fuer Uhrzeiten (Minuten seit Mitternacht)."""

from __future__ import annotations

Window = tuple[int, int]


def to_minutes(value: str | int | None, default: int = 0) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if ":" not in text:
        return int(float(text))
    hh, mm = text.split(":")[:2]
    return int(hh) * 60 + int(mm)


def to_hhmm(minutes: float | int | None) -> str:
    if minutes is None:
        return ""
    total = int(round(minutes))
    total = max(0, total)
    return f"{total // 60 % 48:02d}:{total % 60:02d}"


def parse_windows(raw) -> list[Window]:
    """[["08:00","12:00"], ...] -> [(480, 720), ...] (sortiert, zusammengefasst)."""
    windows: list[Window] = []
    for entry in raw or []:
        if isinstance(entry, dict):
            start, end = entry.get("start"), entry.get("end")
        else:
            if len(entry) < 2:
                continue
            start, end = entry[0], entry[1]
        s, e = to_minutes(start), to_minutes(end)
        if e > s:
            windows.append((s, e))
    return merge_windows(windows)


def merge_windows(windows: list[Window]) -> list[Window]:
    if not windows:
        return []
    merged: list[Window] = []
    for start, end in sorted(windows):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def intersect_windows(a: list[Window], b: list[Window]) -> list[Window]:
    if not a:
        return list(b)
    if not b:
        return list(a)
    out: list[Window] = []
    for s1, e1 in a:
        for s2, e2 in b:
            s, e = max(s1, s2), min(e1, e2)
            if e > s:
                out.append((s, e))
    return merge_windows(out)


def earliest_start(arrival: float, windows: list[Window], service: int) -> float | None:
    """Fruehester Beginn >= arrival, sodass [start, start+service] in ein Fenster passt."""
    if not windows:
        return arrival
    for open_, close_ in windows:
        start = max(arrival, open_)
        if start + service <= close_:
            return start
    return None
