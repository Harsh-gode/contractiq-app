"""Compares two finished reviews of the same contract: findings first, then time and tokens.

Reads a temporary copy of the database and sends nothing to Groq. It prints clause IDs, rules and
verdicts, never contract text. It ends with status 1 if the second review lost something:

    python -m tests.evals.compare_runs <first run ID> <second run ID> [database]
"""

import json
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter
from pathlib import Path

DATABASE = Path(__file__).parents[2] / "data/contractiq.db"
RANK = {None: 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}
SHOWN = ("rule", "verdict", "severity", "disposition", "redlines")


def read(path: Path) -> dict[str, list[dict]]:
    """Every record, from a copy, so that a running server is not disturbed."""
    with tempfile.TemporaryDirectory() as folder:
        for suffix in ("", "-journal", "-wal"):
            if (source := Path(f"{path}{suffix}")).exists():
                shutil.copy(source, Path(folder) / f"copy.db{suffix}")
        database = sqlite3.connect(Path(folder) / "copy.db")
        records: dict[str, list[dict]] = {}
        for name, body in database.execute("select name, body from records order by seq"):
            records.setdefault(name, []).append(json.loads(body))
        database.close()
    return records


def find_run(records: dict, prefix: str) -> dict:
    found = [r for r in records.get("runs", []) if r["id"].startswith(prefix)]
    if len(found) != 1:
        raise SystemExit(f"{len(found)} reviews start with {prefix!r}. Give more of the ID.")
    return found[0]


def findings(records: dict, run: dict) -> list[dict]:
    provisions = {p["id"]: p for p in records.get("provisions", [])}
    redlines = Counter(r["finding_id"] for r in records.get("redlines", []))
    return [
        {
            "clause": p["evidence"]["clause_id"] if p else "-",
            "start": p["evidence"]["start"] if p else None,
            "end": p["evidence"]["end"] if p else None,
            "topic": p["topic"] if p else None,
            "rule": f["rule_id"], "verdict": f["verdict"], "severity": f["severity"],
            "disposition": f["disposition"], "redlines": redlines[f["id"]],
            "doubts": [r for r in f["escalation_reasons"] if r != "HIGH_SEVERITY"],
        }
        for f in records.get("findings", [])
        if f["run_id"] == run["id"]
        for p in [provisions.get(f["provision_id"])]
    ]


def compare(first: list[dict], second: list[dict]) -> tuple[list[str], list[str]]:
    """What was lost, and what merely changed. Terms are matched by where they are in the contract,
    because the extractor may cut the same text in different places."""
    lost, changed = [], []
    for old in first:
        if old["start"] is None:
            near = [f for f in second if f["start"] is None and f["rule"] == old["rule"]]
        else:
            near = [
                f for f in second
                if f["start"] is not None and f["start"] < old["end"] and old["start"] < f["end"]
            ]
        name = f"{old['clause']} {old['start']}-{old['end']} {old['rule'] or 'no rule'}"
        if not near:
            lost.append(f"{name}: this text has no finding any more")
            continue
        same = [f for f in near if f["rule"] == old["rule"]]
        if old["rule"] and not same:
            lost.append(f"{name} {old['verdict']}: the rule is no longer applied")
            continue
        new = max(same or near, key=lambda f: (f["verdict"] == old["verdict"], f["redlines"]))
        if old["verdict"] == "NON_COMPLIANT" != new["verdict"]:
            lost.append(f"{name}: a violation became {new['verdict']}")
        elif RANK[new["severity"]] < RANK[old["severity"]]:
            lost.append(f"{name}: severity fell from {old['severity']} to {new['severity']}")
        elif old["disposition"] == "ESCALATE" != new["disposition"]:
            lost.append(f"{name}: it no longer goes to a person")
        elif old["redlines"] and not new["redlines"]:
            lost.append(f"{name}: the redline is missing")
        elif any(old[k] != new[k] for k in SHOWN):
            before = ", ".join(str(old[k]) for k in SHOWN)
            changed.append(f"{name}: {before} -> {', '.join(str(new[k]) for k in SHOWN)}")
    spots = Counter((f["start"], f["end"], f["topic"]) for f in second if f["start"] is not None)
    lost += [f"{where}: reported {n} times" for where, n in spots.items() if n > 1]
    return lost, changed


def timing(records: dict, run: dict) -> dict:
    mine = [s for s in records.get("stages", []) if s["run_id"] == run["id"]]
    recorded = next((s["output"] for s in mine if s["stage"] == "timing"), {})
    calls = [s for s in mine if s["actor"].startswith("agent:")]
    return {
        "total seconds": recorded.get("total_seconds"),
        **{f"  {name}": v for name, v in recorded.get("stage_seconds", {}).items()},
        **{f"  clock: {name}": v for name, v in recorded.get("clock_seconds", {}).items()},
        "agent calls": len(calls),
        "refused": recorded.get("refused"),
        "retries": recorded.get("retries"),
        "input tokens": sum(s["input_tokens"] or 0 for s in calls),
        "cached tokens": recorded.get("cached_tokens"),
        "output tokens": sum(s["output_tokens"] or 0 for s in calls),
    }


def main(first_id: str, second_id: str, database: Path = DATABASE) -> int:
    records = read(database)
    runs = [find_run(records, i) for i in (first_id, second_id)]
    texts = {c["id"]: c["canonical_text"] for c in records["contracts"]}
    if texts.get(runs[0]["contract_id"]) != texts.get(runs[1]["contract_id"]):
        raise SystemExit("These reviews are of different contracts.")
    for run in runs:
        if run["status"] not in ("AWAITING_REVIEW", "COMPLETED"):
            raise SystemExit(f"Review {run['id'][:8]} is {run['status']}, so it cannot be compared.")
    sides = [findings(records, r) for r in runs]
    times = [timing(records, r) for r in runs]
    print(f"{'':28}{runs[0]['id'][:8]:>12}{runs[1]['id'][:8]:>12}")
    rows = {"findings": [len(s) for s in sides]}
    for key in ("verdict", "severity"):
        for value in sorted({str(f[key]) for s in sides for f in s}):
            rows[f"  {key} {value}"] = [sum(str(f[key]) == value for f in s) for s in sides]
    rows["  redlines"] = [sum(f["redlines"] for f in s) for s in sides]
    for name in dict.fromkeys([*times[0], *times[1]]):
        rows[name] = [t.get(name) for t in times]
    for name, values in rows.items():
        print(f"{name:28}" + "".join(f"{'-' if v is None else v:>12}" for v in values))
    lost, changed = compare(*sides)
    print(f"\nLost or weaker in {runs[1]['id'][:8]}: {len(lost)}")
    print("".join(f"  {line}\n" for line in lost), end="")
    print(f"Changed: {len(changed)}")
    print("".join(f"  {line}\n" for line in changed), end="")
    return 1 if lost else 0


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        raise SystemExit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2], *map(Path, sys.argv[3:])))
