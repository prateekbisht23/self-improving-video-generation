"""Self-improvement loop from the command line.

    uv run python -m improvement.cli analyze                 # failures -> clusters only (no model calls)
    uv run python -m improvement.cli start [--max-clusters 3] # full loop; stops at the approval interrupt
    uv run python -m improvement.cli resume <thread>          # continue after an error (e.g. daily quota)
    uv run python -m improvement.cli retest <experiment-id> --reason "..."   # re-test a candidate after a code fix
    uv run python -m improvement.cli rescore <experiment-id> --check technical.frozen_frames --reason "..."
                                                              # re-score stored renders after a check fix
    uv run python -m improvement.cli submit --by <name> --set knob=value ... --target <check> --hypothesis "..."
                                                              # a human-written candidate, same experiment path
    uv run python -m improvement.cli register --set knob=value ... --rationale "..."
                                                              # register a candidate (active config + knobs) so it
                                                              # can be TRIED in the app; no experiment, no promotion
    uv run python -m improvement.cli approve <thread> --by <name> [--note ...]
    uv run python -m improvement.cli decline <thread> --by <name> [--note ...]
    uv run python -m improvement.cli status                   # versions, experiments, promotions
"""

import argparse
import json

from sqlalchemy import select

from config.settings import get_settings


def analyze() -> None:
    from db.session import session_scope
    from improvement import registry
    from improvement.clustering.cluster import cluster
    from improvement.collection import collect

    with session_scope() as s:
        base = registry.active(s)
        fs = collect(s, base.version)
        print(f"{base.version}: {len(fs.records)} failures, {fs.renders} renders, {fs.sessions} sessions\n")
        print(f"{'impact':>6}  {'rate':>5}  {'n':>3}  severity  cluster")
        for c in cluster(fs):
            print(f"{c.impact:6.2f}  {c.rate:5.0%}  {len(c.records):3d}  {c.severity:8s}  {c.label[:90]}")


def status() -> None:
    from db.models import AgentVersion, Experiment, Promotion
    from db.session import session_scope
    from improvement import registry

    with session_scope() as s:
        registry.ensure_seed(s)
        print("agent versions:")
        for v in s.scalars(select(AgentVersion).order_by(AgentVersion.created_at)):
            print(f"  {v.status:9s} {v.version}  ({v.origin}) {(v.rationale or '')[:80]}")
        print("experiments:")
        for e in s.scalars(select(Experiment).order_by(Experiment.created_at)):
            print(f"  {str(e.id)[:8]} {e.status:17s} {e.candidate_version}  thread={e.thread_id}  "
                  f"{e.report_path or ''}")
        print("promotions:")
        for p in s.scalars(select(Promotion).order_by(Promotion.created_at)):
            print(f"  {p.created_at:%Y-%m-%d %H:%M} {p.from_version} -> {p.to_version} by {p.approved_by}")


def _knobs(pairs: list[str]) -> dict:
    out = {}
    for kv in pairs:
        k, v = kv.split("=", 1)
        out[k] = {"true": True, "false": False}.get(v.lower(), v)
    return out


def register(pairs: list[str], rationale: str) -> dict:
    """Active config + the given knobs -> a registered `candidate` version (idempotent). It can be run in
    the app or via the API (edits take an optional agent_version); promotion still needs an experiment."""
    from agent.config import AgentPolicy
    from db.session import session_scope
    from improvement import registry

    with session_scope() as s:
        base = registry.active(s)
        policy = AgentPolicy.model_validate({**base.policy.model_dump(), **_knobs(pairs)})
        cfg = base.model_copy(update={"policy": policy})
        if cfg.version == base.version:
            raise SystemExit("no change: those knob values are already the active configuration")
        row = registry.register(s, cfg, parent=base.version, origin="human", rationale=rationale)
        return {"version": row.version, "status": row.status, "parent": base.version,
                "policy_changes": {k: v for k, v in cfg.policy_delta().items()
                                   if base.policy_delta().get(k) != v}}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("analyze")
    sub.add_parser("status")
    st = sub.add_parser("start")
    st.add_argument("--max-clusters", type=int, default=3)
    r = sub.add_parser("resume")
    r.add_argument("thread")
    rt = sub.add_parser("retest")
    rt.add_argument("experiment")
    rt.add_argument("--reason", required=True)
    rs = sub.add_parser("rescore")
    rs.add_argument("experiment")
    rs.add_argument("--check", action="append", required=True)
    rs.add_argument("--reason", required=True)
    sb = sub.add_parser("submit")
    sb.add_argument("--by", required=True)
    sb.add_argument("--set", action="append", required=True, help="knob=value")
    sb.add_argument("--target", action="append", required=True)
    sb.add_argument("--hypothesis", required=True)
    sb.add_argument("--expected", default="")
    sb.add_argument("--risks", default="")
    rg = sub.add_parser("register")
    rg.add_argument("--set", action="append", required=True, help="knob=value")
    rg.add_argument("--rationale", required=True)
    for name in ("approve", "decline"):
        d = sub.add_parser(name)
        d.add_argument("thread")
        d.add_argument("--by", required=True)
        d.add_argument("--note", default="")
    a = ap.parse_args()
    get_settings()
    import os

    os.environ["AUTO_EVALUATE"] = "false"  # benchmark runs evaluate inline
    get_settings.cache_clear()
    from improvement import graph as ig

    if a.cmd == "analyze":
        analyze()
    elif a.cmd == "status":
        status()
    elif a.cmd == "start":
        print(json.dumps(ig.start(a.max_clusters), indent=2, default=str))
    elif a.cmd == "retest":
        print(json.dumps(ig.retest(a.experiment, a.reason), indent=2, default=str))
    elif a.cmd == "submit":
        from improvement.candidates.generate import CandidateProposal, PolicyChanges

        knobs = _knobs(a.set)
        p = CandidateProposal(hypothesis=a.hypothesis, target_checks=a.target, policy_changes=PolicyChanges(**knobs),
                              expected_effect=a.expected, risks=a.risks)
        print(json.dumps(ig.submit(p, a.by), indent=2, default=str))
    elif a.cmd == "register":
        print(json.dumps(register(a.set, a.rationale), indent=2))
    elif a.cmd == "rescore":
        print(json.dumps(ig.rescore(a.experiment, a.reason, a.check), indent=2, default=str))
    elif a.cmd == "resume":
        print(json.dumps(ig.resume(a.thread), indent=2, default=str))
    else:
        print(json.dumps(ig.decide(a.thread, "approve" if a.cmd == "approve" else "decline", a.by, a.note),
                         indent=2, default=str))


if __name__ == "__main__":
    main()
