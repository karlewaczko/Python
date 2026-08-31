from plentytour.planning.timeutil import (
    earliest_start,
    intersect_windows,
    merge_windows,
    parse_windows,
    to_hhmm,
    to_minutes,
)


def test_to_minutes_and_back():
    assert to_minutes("08:30") == 510
    assert to_hhmm(510) == "08:30"
    assert to_minutes("", default=60) == 60


def test_parse_windows_merges_overlaps():
    assert parse_windows([["08:00", "12:00"], ["11:00", "17:00"]]) == [(480, 1020)]
    assert parse_windows([["08:00", "12:00"], ["13:00", "17:00"]]) == [(480, 720), (780, 1020)]
    assert parse_windows([["17:00", "08:00"]]) == []


def test_intersect_windows():
    rep = [(480, 1020)]
    customer = [(420, 600), (900, 1200)]
    assert intersect_windows(rep, customer) == [(480, 600), (900, 1020)]
    assert intersect_windows([], customer) == merge_windows(customer)


def test_earliest_start_skips_to_next_window():
    windows = [(480, 720), (780, 1020)]
    assert earliest_start(500, windows, 60) == 500
    # 11:30 + 60 min passt nicht mehr vor die Pause -> naechstes Fenster
    assert earliest_start(690, windows, 60) == 780
    assert earliest_start(990, windows, 60) is None
