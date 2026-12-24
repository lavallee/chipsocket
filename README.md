# chipsocket

**Stop guessing where deterministic code ends and the LLM begins.** The socket
runner for [chip](https://github.com/lavallee/chip), and chip's minimal second host.

[![Docs & Interactive Explorer](https://img.shields.io/badge/docs-lavallee.github.io%2Fchip-0f2a4a.svg)](https://lavallee.github.io/chip/#socket)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](./LICENSE)

A socket is a typed Python function contract with several live implementations
seated behind it: deterministic code, a model at some tier, a model at a higher
tier, or a recorded incumbent. A strategy picks among them per call. Every call
writes a receipt saying which member answered, why earlier ones did not, and
what any shadow (plus a noise-floor re-run) said. Over enough calls the receipts
are the evidence for where the code-vs-model boundary belongs—and
`chipsocket cuts` learns the exact score cutoffs from labelled receipts without
leaving the program the call lives in.

## Five places a socket pays off

See the [interactive use-case explorer](https://lavallee.github.io/chip/#use-cases)
and [side-by-side comparison vs. routers & DSPy](https://lavallee.github.io/chip/vs-routers.html).

- **Same-event headline dedup *(production, ~18k calls/day)*:** `chipsocket cuts` learned lexical score cuts `0.15` and `0.75` on a 7B local judge; code now closes **49%** of traffic at 96.8% / 99.2% accuracy (beating the model's 90.6% / 98.8%).
- **Support ticket triage *(run `examples/support_triage.py`)*:** Rules close obvious P1 outages and billing lookups in `<2ms` at `$0`; ambiguous tickets abstain with a score to a mid-tier model while a 3% gold shadow + noise floor watches for drift.
- **Zero-risk Phase 0 migration (`recorded()`):** Seat an incumbent LLM's existing decision at `$0` extra cost; shadow it with free rules and a `banded()` cheaper model until receipts prove the safe cutoffs.
- **Claim admissibility *(run `examples/claim_admissibility.py`)*:** Concrete entity/number rules close clear cases; ambiguous claims escalate to a model with a short-reason invariant and weighted harvest for evals.
- **Graduating to a `chip`:** Stateless per-call decisions stay a `chipsocket`. Standing feed watchers or PR risk gates that own a cursor and authority ceiling graduate to a [`chip`](https://lavallee.github.io/chip/#chip).

The design is
[`chip/docs/socket.md`](https://github.com/lavallee/chip/blob/main/docs/socket.md);
the ladder it serves is
[`chip/docs/skill-to-chip.md`](https://github.com/lavallee/chip/blob/main/docs/skill-to-chip.md).
This package depends on `chipspec` and nothing else, and it never imports fab.

## Install

```bash
pip install chipsocket            # the runner (PyPI publication pending; until then:)
pip install git+https://github.com/lavallee/chip git+https://github.com/lavallee/chipsocket
pip install "chipsocket[somm]"    # + somm as the gateway and the meter
pip install "chipsocket[typesafe]"  # + TypeSafe Jev as a gateway
```

Requires Python 3.12+.

## Quickstart (offline)

Run either bundled offline example (no API keys or network required) and inspect
the resulting receipt stream and learned cutoffs:

```bash
python examples/support_triage.py
chipsocket report /tmp/support-receipts.jsonl
chipsocket cuts /tmp/support-receipts.jsonl --truth /tmp/support-labels.json \
  --key input.id --scorer is_urgent --positive true --min-n 20 --min-bucket 5

# Or the claim-admissibility example:
python examples/claim_admissibility.py
chipsocket report /tmp/claims-receipts.jsonl
```

## Non-goals

- **Not an LLM gateway or provider SDK.** `chipsocket` routes across members
  and emits receipts; provider calls and metering belong to a gateway adapter
  such as [somm](https://github.com/lavallee/somm) (`chipsocket[somm]`).
- **Not a workflow engine or multi-agent orchestrator.** A socket wraps a
  single typed decision boundary inside an existing Python program.
- **Not a full chip host.** It implements the socket runner and receipt
  analytics without a standing scheduler, binding daemon, or authority server.

## Two-minute version

You have a function that decides something, and somewhere in it a model gets
asked. Declare the contract on the function. It keeps answering exactly as it
did; what changes is that every call is receipted, and other members can be
seated behind it.

```python
from chipsocket import Abstain, contract, model
from chipsocket.somm import SommGateway

@contract(input=str, output=Verdict, invariants=[reason_is_short],
          sink="receipts.jsonl", harvest="harvest.jsonl")
def admissible(claim: str) -> Verdict | Abstain:
    ...                                   # your existing code, unchanged;
                                          # return Abstain("band", score=s) where it cannot decide

gateway = SommGateway(project="myproj", workload="claims")
admissible.member(model(gateway, prompt=render, result=Verdict, profile="claims-mid"))
admissible.shadow(model(gateway, prompt=render, result=Verdict, profile="claims-gold"),
                  sample=0.03, budget_usd_daily=2.0, noise=True)

verdict = admissible(claim)               # code first; model on abstain; gold shadows 3%
```

Then:

```bash
chipsocket report receipts.jsonl
```

gives the closed-by-code share, the escalation triggers split into boundary
causes (`abstained`, `invariant`) and operations causes (`schema`,
`transport`, `error`, `budget`), and each shadow's agreement with the
answering member net of that member's own noise floor.

## Three shapes that recur

These came out of the first two production sockets and are now part of the
package rather than copied between projects.

**Phase 0: observe, change nothing.** The incumbent's verdict is read off the
row it already wrote and seated as primary at zero extra cost; candidates
shadow it.

```python
from chipsocket import Socket, code, model, recorded

s = Socket("lane.verdict", output=Verdict, sink="receipts.jsonl", clean=redact)
s.member(recorded(lambda row: row.incumbent, id="incumbent", digest=TREATMENT_SHA, kind="model"))
s.shadow(code(rules), sample=1.0)                                     # free, every row
s.shadow(model(gold_gateway, prompt=render, result=Verdict, profile="gold"),
         sample=0.03, budget_usd_daily=0.5)
```

**Keep a paid member inside the band.** A member that asks about inputs a
cheaper member already closes is spending on calls nothing will route to it.

```python
from chipsocket import banded

s.shadow(banded(jev_member, score=lambda p: p.lexical, lo=0.15, hi=0.75), sample=1.0,
         budget_usd_daily=0.5)
```

**Learn the band, then receipt what was learned.** Given labelled receipts,
`cuts` finds the widest band at each end where a constant answer meets a
precision bar, and `cut_member` turns that into a `code` member whose digest
includes the evidence it was learned from. Seat it as a shadow first.

```python
from chipsocket import cut_member, cuts, load_receipts

c = cuts(load_receipts("receipts/"), truth, key=lambda r: r["input"]["id"],
         scorer="prefilter", positive=True, precision=0.95, min_n=200)
print(c.lo, c.hi, c.closes, c.evidence)   # e.g. 0.15 0.75 0.49 sha256:…
s.shadow(cut_member(lambda p: p.lexical, c, negative=False, positive=True, id="lexical-cuts"))
```

```bash
chipsocket cuts receipts/ --truth labels.json --key input.id --scorer prefilter --min-n 200
```

A receipt for every call adds up. `DailyJsonlSink(directory, prefix)` writes
one file per UTC day and gzips finished days; `load_receipts` reads a file, a
directory, or a glob, compressed or not.

## What a member may return

- a **value**, checked against the contract's output type and invariants;
- an **abstention** with a reason and an optional score, which is a first-class
  answer and the normal way a code member hands an input to a model;
- a **typed failure**: `SchemaFailure` or `TransportFailure`. Anything else a
  member raises is recorded as `error` and the chain moves on.

A `model` member's parser may also decide, not just decode: it can return an
`Abstain` when the distribution is flat, or an `Answer` carrying a score.

## Strategies

`first-success` runs the chain in order and escalates on abstention, invariant
failure, schema failure, transport failure, or error. `shadow` members run on a
sample with a daily budget, are recorded against the answer, and never reach
the caller. A `canary` member is placed first on a fraction of calls. The
`noise` flag on a shadow re-runs the answering member so a disagreement has a
floor to clear.

## Gateways

`chipsocket.somm.SommGateway` makes every model call an ordinary somm call
under the socket's workload, with the socket's run id as the session id and
shadow runs marked as observations. `chipsocket.somm.bind` registers the
socket as a somm workload handler: its code members serve what they can and
decline the rest. `chipsocket.typesafe.TypeSafeGateway` asks Jev typed
questions about a state and returns probabilities a parser can abstain on.
Any `gateway(request) -> GatewayResult | dict` works.

## CLI

```
chipsocket report  <receipts>                                   live measures per socket
chipsocket score   <receipts> --truth F --key P [--positive J]  every member vs. a labelled truth
chipsocket band    <receipts> --truth F --key P --member M      truth by score where M abstained
chipsocket by-band <receipts> --truth F --key P --scorer M      member accuracy by score bucket
chipsocket cuts    <receipts> --truth F --key P --scorer M      the learned cut points
```

`<receipts>` is a `.jsonl`, a `.jsonl.gz`, a directory, or a glob. Pass
`--socket ID` to any command to filter a multi-socket stream to one socket;
`by-band` accepts repeatable `--const NAME=JSON` baselines. `--truth` is a JSON
object `{key: value}`, a JSON list of `{"key": …, "truth": …}` rows, or JSONL
`{"key": …, "truth": …}` lines. `--key` is a dotted path into the receipt.
Output is JSON; exit 0/1/2.

## Layout

| Path | What it is |
| --- | --- |
| `src/chipsocket/socket.py` | The runner: `Socket`, `contract`, strategies, receipts, harvest |
| `src/chipsocket/members.py` | `code`, `model`, `baseline`; `banded`, `recorded`; `Abstain`, `Answer`, typed failures |
| `src/chipsocket/sinks.py` | `JsonlSink`, `DailyJsonlSink`, `load_receipts` |
| `src/chipsocket/report.py` | Receipts to placement measures; `score`, `band`, `by_band` |
| `src/chipsocket/learn.py` | `cuts`, `cut_member`: the learned band and the member that carries it |
| `src/chipsocket/cli.py` | The `chipsocket` command |
| `src/chipsocket/somm.py` | The somm gateway and workload handler |
| `src/chipsocket/typesafe.py` | The TypeSafe Jev gateway |
| `examples/claim_admissibility.py` | The first socket, runnable offline |
| `AGENTS.md` | What a coding agent should know before reaching for this |
| `llms.txt` | Concise machine-readable overview for coding agents |

## Status

v0.2, one runner, no host. Two production sockets feed it: a same-event judge
at ~18,000 receipts a day on a local 7B model, and a phase-0 claim
admissibility pilot. The receipt schema is `chip.socket-receipt/v0alpha1` and
will change.

## Credits

Two mechanisms of the socket come from tools that compared old code with new in production. The noise floor, running the
answering member a second time to see how often it disagrees with itself, follows
[Diffy](https://github.com/opendiffy/diffy), first built at Twitter. The `clean` hook, which declares what a receipt may hold before it
is written, follows GitHub's [Scientist](https://github.com/github/scientist) (MIT). The ideas are theirs; the code here is
its own.

## License

MIT.
