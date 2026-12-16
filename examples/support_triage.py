"""Support ticket urgency triage — full chipsocket loop, runnable offline.

    uv run python examples/support_triage.py
    uv run chipsocket report /tmp/support-receipts.jsonl
    uv run chipsocket cuts /tmp/support-receipts.jsonl \\
        --truth /tmp/support-labels.json --key input.id \\
        --scorer is_urgent --positive true --min-n 20 --min-bucket 5

Demonstrates:
1. A code member that answers clear low/high urgency tickets in <1ms and
   returns Abstain("band", score=s) on ambiguous ones.
2. A model member answering the abstention band, plus a sampled gold shadow
   with a noise-floor re-run (noise=True).
3. Learning tighter cutoffs directly from labelled receipts via ``cuts()``
   and minting a receipted ``cut_member()`` carrying the evidence digest.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path

from chipsocket import (
    Abstain,
    Answer,
    GatewayResult,
    contract,
    cut_member,
    cuts,
    load_receipts,
    model,
    summarize,
)

RECEIPTS = "/tmp/support-receipts.jsonl"
LABELS = "/tmp/support-labels.json"


@dataclass(frozen=True)
class Ticket:
    id: str
    subject: str
    score: float  # heuristic urgency score in [0, 1]


def parse_urgent(d: dict | bool) -> bool:
    if isinstance(d, bool):
        return d
    val = d.get("urgent")
    if not isinstance(val, bool):
        raise ValueError(f"expected bool 'urgent', got {val!r}")
    return val


@contract(
    id="support.is_urgent",
    input=Ticket,
    output=bool,
    sink=RECEIPTS,
    rng=random.Random(42),
)
def is_urgent(ticket: Ticket) -> Answer | Abstain:
    """Initial conservative rules: only close the very edges, abstain in the middle."""
    if ticket.score < 0.10:
        return Answer(False, score=ticket.score)
    if ticket.score >= 0.90:
        return Answer(True, score=ticket.score)
    return Abstain("ambiguous-band", score=ticket.score)


def render(ticket: Ticket) -> dict:
    return {
        "prompt": f"Ticket {ticket.id}: {ticket.subject} (heuristic={ticket.score:.2f})",
        "score": ticket.score,
    }


def canned_gateway(profile: str, rng: random.Random):
    """Offline stand-in for SommGateway / TypeSafeGateway."""

    def gateway(request: dict) -> GatewayResult:
        score = float(request["score"])
        # Mid model is slightly noisier than gold near the boundary.
        noise_rate = 0.06 if profile == "mid" else 0.02
        pred = score >= 0.55
        if rng.random() < noise_rate:
            pred = not pred
        return GatewayResult(
            data={"urgent": pred},
            cost_usd=0.00015 if profile == "mid" else 0.0028,
            tuple_key=f"canned/{profile}",
        )

    return gateway


_rng = random.Random(11)
is_urgent.member(
    model(canned_gateway("mid", _rng), prompt=render, result=parse_urgent, profile="triage-mid")
)
is_urgent.shadow(
    model(canned_gateway("gold", _rng), prompt=render, result=parse_urgent, profile="triage-gold"),
    sample=0.25,
    budget_usd_daily=0.50,
    noise=True,
)


def synthetic_tickets(n: int = 120) -> tuple[list[Ticket], dict[str, bool]]:
    rng = random.Random(99)
    tickets: list[Ticket] = []
    truth: dict[str, bool] = {}
    subjects = {
        "low": "Requesting PDF copy of last month's invoice",
        "mid": "Webhook delivery delayed after workspace upgrade",
        "high": "Production API returning 503 for all enterprise tenants",
    }
    for i in range(n):
        bucket = i % 3
        if bucket == 0:
            s = round(rng.uniform(0.02, 0.28), 3)
            label = False
            subj = subjects["low"]
        elif bucket == 1:
            s = round(rng.uniform(0.30, 0.70), 3)
            # Ambiguous middle band: heuristic score alone cannot separate urgent vs non-urgent.
            label = rng.random() < (0.35 if s < 0.50 else 0.65)
            subj = subjects["mid"]
        else:
            s = round(rng.uniform(0.72, 0.98), 3)
            label = True
            subj = subjects["high"]
        tid = f"tkt-{i:04d}"
        tickets.append(Ticket(id=tid, subject=subj, score=s))
        truth[tid] = label
    return tickets, truth


def main() -> None:
    Path(RECEIPTS).unlink(missing_ok=True)
    tickets, truth = synthetic_tickets(120)
    Path(LABELS).write_text(json.dumps(truth, indent=2) + "\n", encoding="utf-8")

    for t in tickets:
        is_urgent(t)

    receipts = load_receipts(RECEIPTS)
    report = summarize(receipts)["support.is_urgent"]
    learned = cuts(
        receipts,
        truth,
        key=lambda r: r["input"]["id"],
        scorer="is_urgent",
        positive=True,
        precision=0.95,
        min_n=20,
        min_bucket=5,
    )
    promoted = cut_member(
        lambda t: t.score,
        learned,
        negative=False,
        positive=True,
        id="triage-learned-cuts",
    )

    print("=== Live socket report (before learning cuts) ===")
    print(f"Calls:          {report['calls']}")
    print(f"Closed by code: {report['closedByCodeShare']:.1%}")
    print(f"Escalations:    {report['escalations']}")
    print()
    print("=== Learned cuts from labelled receipts (precision >= 95%) ===")
    print(f"lo={learned.lo}  hi={learned.hi}  closes={learned.closes:.1%}")
    print(f"evidence:       {learned.evidence}")
    print(f"new member:     {promoted.ref}")
    print()
    print("Inspect via CLI:")
    print(f"  chipsocket report {RECEIPTS}")
    print(
        f"  chipsocket cuts {RECEIPTS} --truth {LABELS} "
        "--key input.id --scorer is_urgent --positive true --min-n 20 --min-bucket 5"
    )


if __name__ == "__main__":
    main()
