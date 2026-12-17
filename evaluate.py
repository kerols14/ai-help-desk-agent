"""
Measures how well the offline triage engine sorts tickets.

    python evaluate.py            # both sets
    python evaluate.py --details  # also list every miss
    python evaluate.py --claude   # also score Claude on the same cases (needs ANTHROPIC_API_KEY)

eval/triage_cases.csv holds 70 hand-written help desk messages with the category and priority a
technician would choose. "dev" cases were used while building the rules. "holdout" cases were
written at the same time but never used for tuning, so they show how the rules do on new wording.
"""
import csv
import os
import sys
from collections import Counter, defaultdict

from agent.knowledge_base import KnowledgeBase
from agent.triage import CATEGORIES, PRIORITIES, triage

HERE = os.path.dirname(os.path.abspath(__file__))


CASES = os.path.join(HERE, "eval", "triage_cases.csv")


def load_cases(path=CASES):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def run(cases, kb):
    rows = []
    for case in cases:
        t = triage(case["message"], kb.search(case["message"]))
        rows.append({**case, "got_category": t.category, "got_priority": t.priority})
    return rows


def run_claude(cases):
    import anthropic

    from agent.claude_agent import classify_with_claude
    client = anthropic.Anthropic()
    rows = []
    for case in cases:
        got = classify_with_claude(client, case["message"]) or {"category": "-", "priority": "Low"}
        rows.append({**case, "got_category": got["category"], "got_priority": got["priority"]})
    return rows


def score(rows):
    n = len(rows)
    cat = sum(r["got_category"] == r["category"] for r in rows)
    pri = sum(r["got_priority"] == r["priority"] for r in rows)
    # "Within one level" counts Medium vs High as close; Low vs Critical is not.
    near = sum(abs(PRIORITIES.index(r["got_priority"]) - PRIORITIES.index(r["priority"])) <= 1 for r in rows)
    return {"cases": n, "category": cat / n, "priority": pri / n, "priority_within_one": near / n}


def print_scores(title, rows):
    by_split = defaultdict(list)
    for r in rows:
        by_split[r["split"]].append(r)
    print(title)
    print(f"{'set':<9}{'cases':>6}{'category':>10}{'priority':>10}{'±1 level':>10}")
    for split in ("dev", "holdout"):
        s = score(by_split[split])
        print(f"{split:<9}{s['cases']:>6}{s['category']:>10.0%}{s['priority']:>10.0%}{s['priority_within_one']:>10.0%}")


def main():
    kb = KnowledgeBase(os.path.join(HERE, "knowledge-base"))
    cases = load_cases()
    rows = run(cases, kb)
    print_scores("Rules engine (offline mode)", rows)
    if "--claude" in sys.argv:
        print()
        print_scores("Claude", run_claude(cases))

    print("\nCategory confusion (all cases): rows = expected, columns = predicted")
    short = {c: c.split()[0][:8] for c in CATEGORIES}
    print(" " * 20 + "".join(f"{short[c]:>9}" for c in CATEGORIES))
    grid = Counter((r["category"], r["got_category"]) for r in rows)
    for c in CATEGORIES:
        print(f"{c[:19]:<20}" + "".join(f"{grid[(c, p)] or '.':>9}" for p in CATEGORIES))

    if "--details" in sys.argv:
        print("\nMisses:")
        for r in rows:
            if r["got_category"] != r["category"] or r["got_priority"] != r["priority"]:
                print(f"  [{r['split']}] {r['message']}\n      expected {r['category']} / {r['priority']}, "
                      f"got {r['got_category']} / {r['got_priority']}")


if __name__ == "__main__":
    main()
