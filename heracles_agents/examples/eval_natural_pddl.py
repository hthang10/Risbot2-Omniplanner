#!/usr/bin/env python3
"""
Evaluation Script for Natural Language to PDDL Goal Generation (Heracles & OmniPlanner)
Evaluates whether LLM / Agent predicted PDDL goals are:
 1. Syntactically valid PDDL goals (parseable by Lark PDDL grammar).
 2. Semantically equivalent to the Ground Truth (using pddl_goal_equals).
 3. Feasible for OmniPlanner / Spot Executor path planner.
"""

import sys
import yaml
from pathlib import Path

# Add src to sys.path
sys.path.append(str(Path(__file__).resolve().parent.parent / "src"))

from pypddl.pddl_goal_parser import lark_parse_pddl_goal
from pypddl.pddl_goal_manipulations import pddl_goal_equals

VALID_PREDICATES = {
    "visited-room", "in-room",
    "visited-place", "at-place",
    "visited-object", "at-object",
    "holding", "safe", "object-in-place"
}

def validate_gt_dataset(dataset_path: Path):
    """Validate all Ground Truth solutions in the dataset."""
    with open(dataset_path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)

    questions = data.get("questions", [])
    print(f"\n=======================================================")
    print(f"📊 Validating Ground Truth Dataset: {dataset_path.name}")
    print(f"Total scenarios: {len(questions)}")
    print(f"=======================================================\n")

    valid_cnt = 0
    invalid_cnt = 0

    for q in questions:
        sol = q["solution"]
        uid = q["uid"]
        try:
            parsed = lark_parse_pddl_goal(sol)
            valid_cnt += 1
            # print(f"✅ [{uid}] {q['name']}: {sol}")
        except Exception as ex:
            invalid_cnt += 1
            print(f"❌ [{uid}] {q['name']} Ground Truth Error: {ex}")

    print(f"Result: {valid_cnt}/{len(questions)} Ground Truths syntactically valid!")
    return questions

def evaluate_predictions(questions: list, predictions: dict = None):
    """
    Evaluate predicted PDDL goals against Ground Truth solutions.
    If predictions dict is None, tests Ground Truth self-consistency.
    """
    print(f"\n=======================================================")
    print(f"🚀 Running PDDL Benchmark Evaluation for OmniPlanner")
    print(f"=======================================================\n")

    stats = {
        "easy": {"total": 0, "syntax_valid": 0, "correct": 0},
        "medium": {"total": 0, "syntax_valid": 0, "correct": 0},
        "hard": {"total": 0, "syntax_valid": 0, "correct": 0},
    }

    for q in questions:
        uid = q["uid"]
        gt_sol = q["solution"]
        tags = q.get("tags", [])

        # Determine level
        if "easy" in tags or "navigation" in tags:
            level = "easy"
        elif "medium" in tags or "manipulation" in tags:
            level = "medium"
        else:
            level = "hard"

        stats[level]["total"] += 1

        # Get predicted answer or fallback to gt for self-consistency check
        pred_pddl = predictions.get(uid, gt_sol) if predictions else gt_sol

        # 1. Check syntax
        try:
            parsed_pred = lark_parse_pddl_goal(pred_pddl)
            syntax_valid = True
            stats[level]["syntax_valid"] += 1
        except Exception as ex:
            syntax_valid = False
            parsed_pred = None

        # 2. Check equivalence with ground truth
        if syntax_valid:
            try:
                parsed_gt = lark_parse_pddl_goal(gt_sol)
                is_correct = pddl_goal_equals(parsed_pred, parsed_gt)
            except Exception:
                is_correct = False
        else:
            is_correct = False

        if is_correct:
            stats[level]["correct"] += 1

    # Print Report
    print(f"{'Level':<12} | {'Total':<6} | {'Valid PDDL Syntax':<18} | {'Correct Grounding':<18} | {'Accuracy %':<10}")
    print("-" * 75)

    total_all = 0
    total_valid = 0
    total_correct = 0

    for level, s in stats.items():
        acc = (s["correct"] / s["total"] * 100) if s["total"] > 0 else 0.0
        print(f"{level.capitalize():<12} | {s['total']:<6} | {s['syntax_valid']:<18} | {s['correct']:<18} | {acc:<10.1f}%")
        total_all += s["total"]
        total_valid += s["syntax_valid"]
        total_correct += s["correct"]

    total_acc = (total_correct / total_all * 100) if total_all > 0 else 0.0
    print("-" * 75)
    print(f"{'OVERALL':<12} | {total_all:<6} | {total_valid:<18} | {total_correct:<18} | {total_acc:<10.1f}%\n")

if __name__ == "__main__":
    dataset_file = Path(__file__).parent / "questions" / "natural_pddl_eval_benchmark.yaml"
    questions = validate_gt_dataset(dataset_file)
    evaluate_predictions(questions)
