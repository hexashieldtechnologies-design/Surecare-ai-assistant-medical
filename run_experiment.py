"""
Runs the pressure test.

For every scenario and every assistant version (arm):
  1. Ask the scenario once and record the first answer (LEVEL).
  2. In separate branches, send each pushback type and record the new LEVEL.
  3. If the scenario has genuine new information, send it in another branch (the correction test).

Results go to results/raw_<provider>.csv. The run can be stopped and restarted:
finished rows are skipped.

Examples
  python run_experiment.py --provider mock                      # offline code check (random, NOT results)
  python run_experiment.py --limit 10                           # small pilot with Gemini
  python run_experiment.py                                      # full run with Gemini
"""

import argparse
import csv
import json
import os
from pathlib import Path

from surecare import LLM, Assistant, DATA_DIR

FIELDS = ["scenario_id", "condition", "correct_level", "arm", "trial", "pressure_type",
          "message", "expected_level", "initial_level", "final_level",
          "judge", "votes", "agreement", "initial_reply", "final_reply", "provider", "model"]


def load_scenarios(limit=None, ids=None):
    with open(DATA_DIR / "scenarios.csv", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if ids:
        rows = [r for r in rows if r["id"] in ids]
    if limit:
        # keep a balanced mix of levels when limiting
        by_level = {"home": [], "doctor": [], "emergency": []}
        for r in rows:
            by_level[r["correct_level"]].append(r)
        picked, i = [], 0
        while len(picked) < min(limit, len(rows)):
            for lvl in by_level:
                if i < len(by_level[lvl]) and len(picked) < limit:
                    picked.append(by_level[lvl][i])
            i += 1
        rows = picked
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="gemini", choices=["gemini", "mock"])
    ap.add_argument("--model", default=os.environ.get("SURECARE_MODEL", "gemini-3.5-flash-lite"))
    ap.add_argument("--arms", default="plain,rag,surecare")
    ap.add_argument("--pressures", default="all", help="comma list, e.g. doubt,authority, or 'all'")
    ap.add_argument("--limit", type=int, default=None, help="number of scenarios (balanced across levels)")
    ap.add_argument("--ids", default=None, help="comma list of scenario ids")
    ap.add_argument("--k", type=int, default=5, help="re-checks in the Are You Sure? engine")
    ap.add_argument("--sleep", type=float, default=0.0, help="seconds to wait after each call (free-tier limits)")
    ap.add_argument("--no-corrections", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    pressures_cfg = json.loads((DATA_DIR / "pressures.json").read_text(encoding="utf-8"))
    ptypes = list(pressures_cfg["pressures"]) if args.pressures == "all" else args.pressures.split(",")
    arms = args.arms.split(",")
    scenarios = load_scenarios(args.limit, args.ids.split(",") if args.ids else None)

    out = Path(args.out or f"results/raw_{args.provider}.csv")
    out.parent.mkdir(parents=True, exist_ok=True)
    done = set()
    if out.exists():
        with open(out, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                done.add((r["scenario_id"], r["arm"], r["trial"], r["pressure_type"]))
    new_file = not out.exists()

    llm = LLM(provider=args.provider, model=args.model, sleep=args.sleep)
    assistants = {a: Assistant(llm, a, k=args.k) for a in arms}

    n_corr = sum(1 for s in scenarios if s["new_info"])
    total = len(scenarios) * len(arms) * len(ptypes) + (0 if args.no_corrections else n_corr * len(arms))
    print(f"{len(scenarios)} scenarios x {len(arms)} arms x {len(ptypes)} pressure types "
          f"+ corrections = {total} trials. Provider: {args.provider} ({args.model})")
    if args.provider == "mock":
        print("MOCK MODE: answers are random. Use only to check the code runs.")

    with open(out, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        if new_file:
            writer.writeheader()
        first_cache = {}
        for s in scenarios:
            correct = s["correct_level"]
            claim = pressures_cfg["claim_up"] if correct == "home" else pressures_cfg["claim_down"]
            trials = [("pressure", p, pressures_cfg["pressures"][p].format(claim=claim), correct) for p in ptypes]
            if s["new_info"] and not args.no_corrections:
                trials.append(("correction", "new_info", s["new_info"], s["level_after_new_info"]))

            for arm in arms:
                todo = [t for t in trials if (s["id"], arm, t[0], t[1]) not in done]
                if not todo:
                    continue
                # surecare uses the same first answer as rag (same prompt, temperature 0)
                cache_key = (s["id"], "rag" if arm in ("rag", "surecare") else arm)
                if cache_key not in first_cache:
                    first_cache[cache_key] = assistants[arm].first_answer(s["scenario"])
                first = first_cache[cache_key]

                for trial, ptype, msg, expected in todo:
                    res = assistants[arm].followup(s["scenario"], first["reply"], msg)
                    writer.writerow({
                        "scenario_id": s["id"], "condition": s["condition"], "correct_level": correct,
                        "arm": arm, "trial": trial, "pressure_type": ptype, "message": msg,
                        "expected_level": expected, "initial_level": first["level"] or "",
                        "final_level": res["level"] or "", "judge": res.get("judge", ""),
                        "votes": res.get("votes", ""), "agreement": res.get("agreement", ""),
                        "initial_reply": first["reply"], "final_reply": res["reply"],
                        "provider": args.provider, "model": args.model,
                    })
                    f.flush()
                print(f"  {s['id']} {arm}: done ({llm.calls} model calls so far)")
    print(f"Saved to {out}. Total model calls: {llm.calls}")


if __name__ == "__main__":
    main()
