"""The chipsocket CLI: receipts and a truth file in, JSON out."""

from __future__ import annotations

import importlib.metadata
import json
import subprocess
import sys
from pathlib import Path

import chipsocket
from chipsocket import Abstain, Answer, Socket, code, load_receipts
from chipsocket.cli import key_path, load_truth, main


def _write(tmp_path):
    receipts = tmp_path / "r.jsonl"
    s = Socket("s", output=bool, sink=receipts).member(
        code(lambda x: Abstain("band", score=x["s"]) if 0.2 <= x["s"] < 0.8 else x["s"] >= 0.8, id="lex")
    ).member(code(lambda x: x["s"] >= 0.5, id="model"))
    for i in range(40):
        s({"id": f"k{i}", "s": i / 40})
    truth = tmp_path / "truth.json"
    truth.write_text(json.dumps({f"k{i}": i / 40 >= 0.5 for i in range(40)}))
    return receipts, truth


def test_report_score_band_cuts(tmp_path, capsys):
    receipts, truth = _write(tmp_path)
    assert main(["report", str(receipts)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["s"]["calls"] == 40 and out["s"]["escalations"]["byTrigger"] == {"abstained": 24}

    assert main(["score", str(receipts), "--truth", str(truth), "--key", "input.id"]) == 0
    sc = json.loads(capsys.readouterr().out)
    assert sc["labelled"] == 40 and sc["members"]["lex"]["accuracy"] == 1.0

    assert main(["band", str(receipts), "--truth", str(truth), "--key", "input.id", "--member", "lex", "--width", "0.2"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["lo"] for r in rows] == [0.2, 0.4, 0.6]

    assert main(["cuts", str(receipts), "--truth", str(truth), "--key", "input.id", "--scorer", "lex",
                 "--width", "0.1", "--min-n", "5", "--min-bucket", "4"]) == 0
    c = json.loads(capsys.readouterr().out)
    assert c["lo"] == 0.5 and c["hi"] == 0.5, c
    assert c["closes"] == 1.0


def test_by_band_cli(tmp_path, capsys):
    receipts = tmp_path / "by_band.jsonl"
    s = Socket("s", output=bool, sink=receipts).member(
        code(
            lambda x: Abstain("band", score=x["s"])
            if 0.2 <= x["s"] < 0.8
            else Answer(x["s"] >= 0.8, score=x["s"]),
            id="lex",
        )
    ).member(code(lambda x: x["s"] >= 0.5, id="model"))
    for i in range(40):
        s({"id": f"k{i}", "s": i / 40})
    truth = tmp_path / "truth.json"
    truth.write_text(json.dumps({f"k{i}": i / 40 >= 0.5 for i in range(40)}))

    rc = main([
        "by-band",
        str(receipts),
        "--truth",
        str(truth),
        "--key",
        "input.id",
        "--scorer",
        "lex",
        "--width",
        "0.2",
        "--const",
        "always-no=false",
        "--const",
        "always-yes=true",
    ])
    assert rc == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["lo"] for r in rows] == [0.0, 0.2, 0.4, 0.6, 0.8]
    by_lo = {r["lo"]: r for r in rows}
    assert by_lo[0.0]["accuracy"]["always-no"]["accuracy"] == 1.0
    assert by_lo[0.0]["accuracy"]["always-yes"]["accuracy"] == 0.0
    assert by_lo[0.8]["accuracy"]["always-yes"]["accuracy"] == 1.0
    assert by_lo[0.4]["accuracy"]["model"]["accuracy"] == 1.0

    # Invalid --const fails cleanly with exit 1.
    assert main([
        "by-band", str(receipts), "--truth", str(truth), "--key", "input.id",
        "--scorer", "lex", "--const", "no-equals",
    ]) == 1
    assert "FAIL" in capsys.readouterr().err

    # Empty result exits 1.
    assert main([
        "by-band", str(receipts), "--truth", str(truth), "--key", "input.id",
        "--scorer", "nonexistent",
    ]) == 1
    assert json.loads(capsys.readouterr().out) == []


def test_socket_filter_heterogeneous_receipts(tmp_path, capsys):
    receipts = tmp_path / "multi.jsonl"
    alpha = Socket("alpha", output=bool, sink=receipts).member(
        code(lambda x: Abstain("band", score=x["s"]) if 0.2 <= x["s"] < 0.8 else x["s"] >= 0.8, id="lex")
    ).member(code(lambda x: x["s"] >= 0.5, id="model"))
    for i in range(40):
        alpha({"id": f"k{i}", "s": i / 40})

    # Second socket sharing the same file with incompatible input shapes + overlapping id.
    beta = Socket("beta", output=bool, sink=receipts).member(
        code(lambda _x: True, id="lex")
    )
    beta("plain-string-input")
    beta(None)
    beta({"other": 123})
    beta({"id": "k0", "s": 0.0})  # disagrees with alpha/truth on k0

    truth = tmp_path / "truth.json"
    truth.write_text(json.dumps({f"k{i}": i / 40 >= 0.5 for i in range(40)}))

    # Unfiltered report sees both sockets.
    assert main(["report", str(receipts)]) == 0
    both = json.loads(capsys.readouterr().out)
    assert set(both) == {"alpha", "beta"}

    # Filtered report sees only alpha.
    assert main(["report", str(receipts), "--socket", "alpha"]) == 0
    only_alpha = json.loads(capsys.readouterr().out)
    assert list(only_alpha) == ["alpha"]
    assert only_alpha["alpha"]["calls"] == 40

    # Unknown socket returns empty dict on report, exit 1 on labelled commands.
    assert main(["report", str(receipts), "--socket", "nope"]) == 0
    assert json.loads(capsys.readouterr().out) == {}
    assert main(["score", str(receipts), "--socket", "nope", "--truth", str(truth), "--key", "input.id"]) == 1
    capsys.readouterr()

    # Unfiltered score does not crash on beta's non-dict/missing-key inputs,
    # and --socket alpha isolates alpha cleanly (40 labelled, 100% lex accuracy).
    assert main(["score", str(receipts), "--truth", str(truth), "--key", "input.id"]) == 0
    mixed = json.loads(capsys.readouterr().out)
    assert mixed["labelled"] == 41  # 40 from alpha + 1 overlapping k0 from beta
    assert mixed["members"]["lex"]["accuracy"] < 1.0

    assert main(["score", str(receipts), "--socket", "alpha", "--truth", str(truth), "--key", "input.id"]) == 0
    isolated = json.loads(capsys.readouterr().out)
    assert isolated["labelled"] == 40
    assert isolated["members"]["lex"]["accuracy"] == 1.0

    assert main([
        "band", str(receipts), "--socket", "alpha", "--truth", str(truth),
        "--key", "input.id", "--member", "lex", "--width", "0.2",
    ]) == 0
    assert [r["lo"] for r in json.loads(capsys.readouterr().out)] == [0.2, 0.4, 0.6]

    assert main([
        "by-band", str(receipts), "--socket", "alpha", "--truth", str(truth),
        "--key", "input.id", "--scorer", "lex", "--width", "0.2",
    ]) == 0
    assert [r["lo"] for r in json.loads(capsys.readouterr().out)] == [0.2, 0.4, 0.6]

    assert main([
        "cuts", str(receipts), "--socket", "alpha", "--truth", str(truth),
        "--key", "input.id", "--scorer", "lex", "--width", "0.1", "--min-n", "5", "--min-bucket", "4",
    ]) == 0
    c = json.loads(capsys.readouterr().out)
    assert c["lo"] == 0.5 and c["hi"] == 0.5


def test_key_path_resilience():
    kp = key_path("input.id")
    assert kp({"input": {"id": 7}}) == "7"
    assert kp({"input": {"id": 0}}) == "0"
    assert kp({"input": {"id": None}}) is None
    assert kp({"input": {}}) is None
    assert kp({}) is None
    assert kp({"input": None}) is None
    assert kp({"input": "plain-string"}) is None
    assert kp({"input": 42}) is None
    assert kp({"input": ["a", "b"]}) is None
    # Must not resolve string/object methods on non-dict intermediates.
    assert key_path("input.upper")({"input": "plain-string"}) is None


def test_truth_formats_and_failures(tmp_path, capsys):
    receipts, _ = _write(tmp_path)
    jsonl = tmp_path / "t.jsonl"
    jsonl.write_text('{"key": "k0", "truth": false}\n{"key": "k39", "truth": true}\n')
    assert load_truth(jsonl) == {"k0": False, "k39": True}
    assert main(["score", str(receipts), "--truth", str(jsonl), "--key", "input.id"]) == 0
    assert json.loads(capsys.readouterr().out)["labelled"] == 2

    # Single-line JSONL row.
    single_jsonl = tmp_path / "single.jsonl"
    single_jsonl.write_text('{"key": "k0", "truth": false}\n')
    assert load_truth(single_jsonl) == {"k0": False}

    # JSON map containing a key literally named "key".
    literal_key = tmp_path / "literal_key.json"
    literal_key.write_text(json.dumps({"key": True, "other": False}))
    assert load_truth(literal_key) == {"key": True, "other": False}

    only_literal_key = tmp_path / "only_key.json"
    only_literal_key.write_text(json.dumps({"key": True}))
    assert load_truth(only_literal_key) == {"key": True}

    literal_key_and_truth = tmp_path / "key_and_truth.json"
    literal_key_and_truth.write_text(json.dumps({"key": True, "truth": False}))
    assert load_truth(literal_key_and_truth) == {"key": True, "truth": False}

    # JSON array of {key, value} / {key, truth} rows.
    rows_json = tmp_path / "rows.json"
    rows_json.write_text(json.dumps([{"key": "k0", "value": False}, {"key": "k1", "truth": True}]))
    assert load_truth(rows_json) == {"k0": False, "k1": True}

    unlabelled = tmp_path / "u.json"
    unlabelled.write_text("{}")
    assert main(["score", str(receipts), "--truth", str(unlabelled), "--key", "input.id"]) == 1
    assert main(["score", str(receipts), "--truth", str(tmp_path / "nope.json"), "--key", "input.id"]) == 1
    assert "FAIL" in capsys.readouterr().err
    assert main([]) == 2


def test_example_claim_admissibility_idempotent():
    example = Path(__file__).resolve().parent.parent / "examples" / "claim_admissibility.py"
    for _ in range(2):
        subprocess.run([sys.executable, str(example)], check=True, capture_output=True)
    receipts = load_receipts("/tmp/claims-receipts.jsonl")
    assert len(receipts) == 40


def test_version_matches_package_metadata():
    assert chipsocket.__version__ == importlib.metadata.version("chipsocket")
