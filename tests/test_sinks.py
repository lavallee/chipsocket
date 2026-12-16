"""Sinks: one file, one file per day, and reading either back."""

from __future__ import annotations

import gzip
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from chipsocket import DailyJsonlSink, JsonlSink, Socket, code, iter_receipts, load_receipts


def test_jsonl_sink_appends(tmp_path):
    p = tmp_path / "nested" / "r.jsonl"
    sink = JsonlSink(p)
    sink({"a": 1})
    sink({"a": 2})
    assert [json.loads(line) for line in p.read_text().splitlines()] == [{"a": 1}, {"a": 2}]
    assert load_receipts(p) == [{"a": 1}, {"a": 2}]


def test_daily_sink_rotates_and_compresses_previous_days(tmp_path):
    now = [1_700_000_000.0]  # 2023-11-14 UTC
    sink = DailyJsonlSink(tmp_path, "same-event", clock=lambda: now[0])
    sink({"n": 1})
    sink({"n": 2})
    day1 = sink.path_for("2023-11-14")
    assert day1.exists() and day1.read_text().count("\n") == 2
    now[0] += 86_400
    sink({"n": 3})
    assert not day1.exists()
    gz = day1.with_suffix(".jsonl.gz")
    with gzip.open(gz, "rt") as fh:
        assert [json.loads(line)["n"] for line in fh] == [1, 2]
    assert sink.path_for("2023-11-15").read_text().strip() == '{"n":3}'
    # a directory reads back in day order, compressed days included
    assert [r["n"] for r in load_receipts(tmp_path)] == [1, 2, 3]
    assert [r["n"] for r in iter_receipts(tmp_path / "same-event-*.jsonl*")] == [1, 2, 3]
    assert load_receipts(tmp_path / "missing.jsonl") == []


def test_daily_sink_can_leave_previous_days_alone(tmp_path):
    now = [1_700_000_000.0]
    sink = DailyJsonlSink(tmp_path, "x", compress_previous=False, clock=lambda: now[0])
    sink({"n": 1})
    now[0] += 86_400
    sink({"n": 2})
    assert sorted(p.name for p in tmp_path.iterdir()) == ["x-2023-11-14.jsonl", "x-2023-11-15.jsonl"]
    assert len(sink.rotate("2023-11-15")) == 1


def test_socket_takes_a_daily_sink(tmp_path):
    s = Socket("s", sink=DailyJsonlSink(tmp_path, "s")).member(code(lambda x: x))
    s(1)
    assert load_receipts(tmp_path)[0]["socket"] == "s"


def test_multi_segment_glob_reads_nested_jsonl_and_gz(tmp_path):
    dir_a = tmp_path / "dir" / "a"
    dir_b = tmp_path / "dir" / "b"
    dir_a.mkdir(parents=True)
    dir_b.mkdir(parents=True)
    (dir_a / "r-2023-11-14.jsonl").write_text('{"n":1}\n{"n":2}\n', encoding="utf-8")
    with gzip.open(dir_b / "r-2023-11-15.jsonl.gz", "wt", encoding="utf-8") as fh:
        fh.write('{"n":3}\n')
    assert [r["n"] for r in load_receipts(tmp_path / "dir" / "*" / "r-*.jsonl*")] == [1, 2, 3]


def test_daily_sink_rerotation_preserves_existing_gz(tmp_path):
    now = [1_700_000_000.0]  # 2023-11-14 UTC
    sink = DailyJsonlSink(tmp_path, "same-event", clock=lambda: now[0])
    sink({"n": 1})
    sink({"n": 2})
    now[0] += 86_400  # 2023-11-15 UTC
    sink({"n": 3})

    day1 = sink.path_for("2023-11-14")
    gz = day1.with_suffix(".jsonl.gz")
    assert gz.exists() and not day1.exists()

    # Late writes land in day1.jsonl after day1.jsonl.gz already exists.
    day1.write_text('{"n":4}\n{"n":5}\n', encoding="utf-8")
    rotated = sink.rotate("2023-11-15")
    assert rotated == [gz]
    assert not day1.exists()
    with gzip.open(gz, "rt", encoding="utf-8") as fh:
        assert [json.loads(line)["n"] for line in fh] == [1, 2, 4, 5]
    assert not list(tmp_path.glob("*.tmp"))


def test_daily_sink_rotate_oserror_keeps_existing_gz(tmp_path, monkeypatch):
    now = [1_700_000_000.0]
    sink = DailyJsonlSink(tmp_path, "same-event", clock=lambda: now[0])
    sink({"n": 1})
    now[0] += 86_400
    sink({"n": 2})

    day1 = sink.path_for("2023-11-14")
    gz = day1.with_suffix(".jsonl.gz")
    day1.write_text('{"n":3}\n', encoding="utf-8")

    def boom(_src, _dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    assert sink.rotate("2023-11-15") == []
    # Existing .gz and unrotated .jsonl are both preserved; temp file is cleaned up.
    assert gz.exists() and day1.exists()
    with gzip.open(gz, "rt", encoding="utf-8") as fh:
        assert [json.loads(line)["n"] for line in fh] == [1]
    assert not list(tmp_path.glob("*.tmp"))


def test_multithreaded_daily_sink_rollover_stress(tmp_path):
    base = 1_700_000_000.0  # 2023-11-14 UTC
    now = [base]
    clock_lock = threading.Lock()

    def clock() -> float:
        with clock_lock:
            return now[0]

    sink = DailyJsonlSink(tmp_path, "stress", clock=clock)
    barrier = threading.Barrier(8)

    def worker(tid: int) -> None:
        barrier.wait()
        for seq in range(100):
            if seq == 50 and tid == 0:
                with clock_lock:
                    now[0] = base + 86_400
            sink({"tid": tid, "seq": seq, "payload": "x" * 64})

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(worker, tid) for tid in range(8)]
        for fut in futures:
            fut.result()

    receipts = load_receipts(tmp_path)
    assert len(receipts) == 800
    assert {(r["tid"], r["seq"]) for r in receipts} == {
        (tid, seq) for tid in range(8) for seq in range(100)
    }


def test_multithreaded_jsonl_sink_stress(tmp_path):
    p = tmp_path / "concurrent.jsonl"
    sink = JsonlSink(p)
    barrier = threading.Barrier(8)

    def worker(tid: int) -> None:
        barrier.wait()
        for seq in range(100):
            sink({"tid": tid, "seq": seq, "payload": "y" * 64})

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(worker, tid) for tid in range(8)]
        for fut in futures:
            fut.result()

    receipts = load_receipts(p)
    assert len(receipts) == 800
    assert {(r["tid"], r["seq"]) for r in receipts} == {
        (tid, seq) for tid in range(8) for seq in range(100)
    }


def test_iter_receipts_malformed_jsonl_reports_path_and_lineno(tmp_path):
    p = tmp_path / "bad.jsonl"
    p.write_text('{"ok":1}\n\n{"broken": \n', encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        list(iter_receipts(p))
    assert f"{p}:3" in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, json.JSONDecodeError)


def test_daily_rotate_survives_truncated_gzip_without_leaking_tmp(tmp_path):
    """Truncated .jsonl.gz raises EOFError; rotation must clean up .tmp and not wedge writes."""
    import gzip

    day = [1_700_000_000.0]  # 2023-11-14
    sink = DailyJsonlSink(tmp_path, "receipts", clock=lambda: day[0])
    sink({"n": 1})
    # Write a valid gzip stream, then truncate it so reading raises EOFError.
    gz = tmp_path / "receipts-2023-11-14.jsonl.gz"
    raw_gz = gzip.compress(b'{"n": 0}\n')
    gz.write_bytes(raw_gz[:-6])

    day[0] += 86400  # 2023-11-15
    sink({"n": 2})  # must not crash or wedge
    assert (tmp_path / "receipts-2023-11-15.jsonl").exists()
    assert list(tmp_path.glob("*.tmp")) == []


def test_recursive_glob_deduplicates_overlapping_matches(tmp_path):
    sub = tmp_path / "a" / "b"
    sub.mkdir(parents=True)
    f = sub / "receipts-2026-01-01.jsonl"
    f.write_text('{"n": 1}\n', encoding="utf-8")
    loaded = load_receipts(str(tmp_path / "**" / "**" / "*.jsonl"))
    assert loaded == [{"n": 1}]
