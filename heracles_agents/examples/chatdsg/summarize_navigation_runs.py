#!/usr/bin/env python3
"""
Gộp nhiều lượt run_navigation_benchmark.py thành số liệu cho báo cáo.

Chạy:  python3 summarize_navigation_runs.py benchmark_runs/navigation_run*.json
Ghi ra benchmark_runs/summary.json:
  - với mỗi chỉ số dạng tỷ lệ: phần trăm của từng lượt, trung bình, nhỏ nhất, lớn nhất,
    và tỷ lệ gộp (tổng tử số / tổng mẫu số của mọi lượt);
  - với mỗi ca: hành vi của từng lượt, số lượt quyết định đúng, số lượt thực thi thành công.
"""

import json
import os
import statistics
import sys
from collections import Counter


def main():
    paths = sorted(sys.argv[1:])
    if not paths:
        sys.exit("Usage: summarize_navigation_runs.py run1.json [run2.json ...]")
    runs = [json.load(open(p, encoding="utf-8")) for p in paths]

    metrics = {}
    for key, value in runs[0]["metrics"].items():
        values = [r["metrics"][key] for r in runs]
        if isinstance(value, dict) and "percent" in value:
            pct = [v["percent"] for v in values if v["percent"] is not None]
            num, den = sum(v["num"] for v in values), sum(v["den"] for v in values)
            metrics[key] = {
                "per_run": [f'{v["num"]}/{v["den"]}' for v in values],
                "mean_percent": round(statistics.mean(pct), 1) if pct else None,
                "min_percent": min(pct) if pct else None,
                "max_percent": max(pct) if pct else None,
                "pooled": f"{num}/{den}",
                "pooled_percent": round(100.0 * num / den, 1) if den else None,
            }
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            nums = [v for v in values if v is not None]
            metrics[key] = {
                "per_run": values,
                "mean": round(statistics.mean(nums), 2) if nums else None,
                "min": min(nums) if nums else None,
                "max": max(nums) if nums else None,
            }

    matrix = {}
    for r in runs:
        for exp, row in r["metrics"]["decision_matrix"].items():
            for act, n in row.items():
                matrix.setdefault(exp, Counter())[act] += n
    metrics["decision_matrix_pooled"] = {k: dict(v) for k, v in matrix.items()}

    cases = []
    for idx, first in enumerate(runs[0]["details"]):
        per = [r["details"][idx] for r in runs]
        assert all(p["id"] == first["id"] for p in per)
        cases.append({
            "id": first["id"],
            "prompt": first["prompt"],
            "start": first["start_room_expected"],
            "targets": first["targets"],
            "forbidden": first["forbidden"],
            "expected": first["expected_action"],
            "actions": [p["actual_action"] for p in per],
            "decision_correct": sum(p["decision_correct"] for p in per),
            "task_success": sum(bool(p["navigation"] and p["navigation"].get("task_success")) for p in per),
            "goal_correct": sum(bool(p["goal_contains_targets"]) for p in per),
            "violations": sum(bool(p["navigation"] and p["navigation"].get("forbidden_rooms_entered")) for p in per),
            "consent_used": sum(p["consent_turn_used"] for p in per),
            "mean_elapsed_s": round(statistics.mean(p["elapsed_seconds"] for p in per), 1),
            "visited": [(p["navigation"] or {}).get("visited_rooms") for p in per],
        })

    out = {"runs": paths, "metrics": metrics, "cases": cases}
    out_path = os.path.join(os.path.dirname(paths[0]), "summary.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    for key, m in metrics.items():
        if "pooled" in m:
            print(f"{key:36s} {m['pooled']:>7s} = {m['pooled_percent']}%   runs {m['per_run']}")
    print()
    for c in cases:
        print(f"{c['id']}  exp={c['expected']:8s} acts={','.join(a[:4] for a in c['actions'])}  "
              f"dec={c['decision_correct']}/{len(runs)} task={c['task_success']}/{len(runs)}")
    print(f"\nSaved {out_path}")


if __name__ == "__main__":
    main()
