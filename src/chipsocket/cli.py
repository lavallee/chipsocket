"""The ``chipsocket`` command: receipts in, measures out.

    chipsocket report  <receipts>                                   live placement measures per socket
    chipsocket score   <receipts> --truth F --key P                 every member against a labelled truth
    chipsocket band    <receipts> --truth F --key P --member M      truth by score where M abstained
    chipsocket by-band <receipts> --truth F --key P --scorer M      member accuracy by score bucket
    chipsocket cuts    <receipts> --truth F --key P --scorer M      the learned cut points

``<receipts>`` is a ``.jsonl``, a ``.jsonl.gz``, a directory of either, or a
glob. Pass ``--socket ID`` to any command to filter to one socket. ``--truth``
is a JSON object ``{key: value}``, a JSON array of ``{"key": ..., "truth": ...}``
rows, or a JSONL file of ``{"key": ..., "truth": ...}`` lines. ``--key`` is a
dotted path into the receipt, usually under ``input`` (``input.id``). Output is
always JSON, so a skill or a CI step can consume it without parsing prose. Exit
0 on success, 1 when a labelled command found no labelled receipts, 2 on usage.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from chipsocket import __version__, learn, report
from chipsocket.sinks import load_receipts


def _row_value(row: dict[str, Any]) -> Any:
    if "truth" in row:
        return row["truth"]
    if "value" in row:
        return row["value"]
    raise KeyError("truth")


def load_truth(path: str | Path) -> dict[str, Any]:
    text = Path(path).read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None

    if isinstance(data, dict):
        if set(data) == {"key", "truth"} and isinstance(data["key"], str):
            return {data["key"]: data["truth"]}
        return {str(k): v for k, v in data.items()}
    if isinstance(data, list):
        out: dict[str, Any] = {}
        for row in data:
            if not isinstance(row, dict) or "key" not in row:
                raise ValueError("truth JSON list must contain {key, truth} objects")
            out[str(row["key"])] = _row_value(row)
        return out
    if data is not None:
        raise ValueError(f"truth file must be a JSON object or JSONL rows, got {type(data).__name__}")

    out = {}
    for line in text.splitlines():
        if line.strip():
            row = json.loads(line)
            if not isinstance(row, dict) or "key" not in row:
                raise ValueError("truth JSONL lines must be {key, truth} objects")
            out[str(row["key"])] = _row_value(row)
    return out


def key_path(path: str):
    parts = path.split(".")

    def key(r: dict[str, Any]) -> str | None:
        cur: Any = r
        for p in parts:
            if not isinstance(cur, dict) or p not in cur:
                return None
            cur = cur[p]
        return None if cur is None else str(cur)

    return key


def _json_or_str(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _positive(raw: str | None) -> Any:
    return True if raw is None else _json_or_str(raw)


def _constants(items: list[str]) -> dict[str, Any] | None:
    if not items:
        return None
    out: dict[str, Any] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"--const must be NAME=JSON, got {item!r}")
        name, raw_val = item.split("=", 1)
        if not name:
            raise ValueError(f"--const name must be non-empty, got {item!r}")
        out[name] = _json_or_str(raw_val)
    return out


def _emit(payload: Any) -> int:
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


def _receipts(args: argparse.Namespace) -> list[dict[str, Any]]:
    rs = load_receipts(args.receipts)
    if args.socket is not None:
        rs = [r for r in rs if r.get("socket") == args.socket]
    return rs


def cmd_report(args: argparse.Namespace) -> int:
    return _emit(report.summarize(_receipts(args)))


def _labelled(args: argparse.Namespace):
    return _receipts(args), load_truth(args.truth), key_path(args.key)


def cmd_score(args: argparse.Namespace) -> int:
    rs, truth, key = _labelled(args)
    out = report.score(rs, truth, key, positive=_positive(args.positive))
    _emit(out)
    return 0 if out["labelled"] else 1


def cmd_band(args: argparse.Namespace) -> int:
    rs, truth, key = _labelled(args)
    rows = report.band(rs, truth, key, member=args.member, width=args.width, positive=_positive(args.positive))
    _emit(rows)
    return 0 if rows else 1


def cmd_by_band(args: argparse.Namespace) -> int:
    rs, truth, key = _labelled(args)
    rows = report.by_band(
        rs, truth, key, scorer=args.scorer, width=args.width, constants=_constants(args.const)
    )
    _emit(rows)
    return 0 if rows else 1


def cmd_cuts(args: argparse.Namespace) -> int:
    rs, truth, key = _labelled(args)
    c = learn.cuts(rs, truth, key, scorer=args.scorer, positive=_positive(args.positive),
                   precision=args.precision, width=args.width, min_n=args.min_n, min_bucket=args.min_bucket)
    _emit({**c.to_dict(), "closes": c.closes})
    return 0 if c.scored else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="chipsocket", description="Receipts in, placement measures out.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(
        name: str,
        help_: str,
        func,
        labelled: bool = False,
        with_positive: bool = True,
    ) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("receipts", help="receipts: .jsonl, .jsonl.gz, a directory of them, or a glob")
        sp.add_argument("--socket", help="filter receipts to a single socket id")
        if labelled:
            sp.add_argument("--truth", required=True, help="JSON {key: value} or JSONL {key, truth} lines")
            sp.add_argument("--key", required=True, help="dotted path into the receipt, e.g. input.id")
            if with_positive:
                sp.add_argument("--positive", help="the positive value as JSON (default: true)")
        sp.set_defaults(func=func)
        return sp

    add("report", "live placement measures per socket", cmd_report)
    add("score", "score every member against a labelled truth", cmd_score, labelled=True)
    p = add("band", "truth by score bucket where a member abstained", cmd_band, labelled=True)
    p.add_argument("--member", required=True, help="the abstaining, scoring member id")
    p.add_argument("--width", type=float, default=0.05)
    p = add(
        "by-band",
        "member accuracy by score bucket, with optional constant baselines",
        cmd_by_band,
        labelled=True,
        with_positive=False,
    )
    p.add_argument("--scorer", required=True, help="the scoring member id")
    p.add_argument("--width", type=float, default=0.05)
    p.add_argument(
        "--const",
        action="append",
        default=[],
        metavar="NAME=JSON",
        help="constant baseline as NAME=JSON (repeatable)",
    )
    p = add("cuts", "learn the cut points where a constant beats asking", cmd_cuts, labelled=True)
    p.add_argument("--scorer", required=True, help="the scoring member id")
    p.add_argument("--precision", type=float, default=0.95)
    p.add_argument("--width", type=float, default=0.05)
    p.add_argument("--min-n", type=int, default=30, dest="min_n", help="inputs a cut needs on its side")
    p.add_argument("--min-bucket", type=int, default=10, dest="min_bucket", help="inputs a bucket needs to be judged")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0) if exc.code != 2 else 2
    try:
        return int(args.func(args))
    except (OSError, KeyError, ValueError, json.JSONDecodeError) as exc:
        print(f"FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
