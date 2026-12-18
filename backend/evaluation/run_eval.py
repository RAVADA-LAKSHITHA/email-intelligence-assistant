"""Measures how accurate the AI email analysis is on a hand-labeled set of emails.

Run from the backend folder, with the venv active:

    python -m evaluation.run_eval --prompt current --limit 5   (quick trial)
    python -m evaluation.run_eval --prompt current
    python -m evaluation.run_eval --prompt baseline
    python -m evaluation.run_eval --prompt current --resume    (continue after an interruption)
    python -m evaluation.run_eval --prompt current --rescore   (re-score saved answers, no AI calls)
"""
import argparse
import json
from pathlib import Path

from app.services import gemini_service

HERE = Path(__file__).parent
DATASET_FILE = HERE / "dataset.json"
RESULTS_DIR = HERE / "results"

# The very first, simple prompt: no category definitions and no rules.
BASELINE_PROMPT = """You are an email triage assistant. Return ONLY a JSON object with these fields:
"category": one of {categories}
"summary": a 1-2 sentence summary
"has_action_item": true or false (true if the recipient needs to do something)
"action_item_description": a short phrase, or null
"deadline": a date as YYYY-MM-DD, or null

Email sent: {sent}
Subject: {subject}
From: {sender}
Body:
{body}
"""


def load_dataset():
    data = json.loads(DATASET_FILE.read_text(encoding="utf-8"))
    return data["sent"], data["emails"]


def results_path(prompt_name):
    return RESULTS_DIR / f"{prompt_name}.json"


def load_predictions(prompt_name):
    path = results_path(prompt_name)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))["predictions"]
    return {}


def save_predictions(prompt_name, predictions):
    RESULTS_DIR.mkdir(exist_ok=True)
    results_path(prompt_name).write_text(
        json.dumps({"prompt": prompt_name, "predictions": predictions}, indent=2),
        encoding="utf-8",
    )


def run_predictions(prompt_name, sent, items, predictions):
    if prompt_name == "baseline":
        gemini_service.ANALYSIS_PROMPT = BASELINE_PROMPT

    todo = [item for item in items if predictions.get(item["id"]) is None]
    print(f"Asking Gemini about {len(todo)} emails (about 13 seconds each)...")
    for number, item in enumerate(todo, start=1):
        print(f"[{number}/{len(todo)}] {item['subject'][:60]}")
        predictions[item["id"]] = gemini_service.analyze_email(
            subject=item["subject"],
            sender=item["sender"],
            body=item["body"],
            snippet="",
            received_at=sent,
        )
        save_predictions(prompt_name, predictions)  # saved after every email
    return predictions


def pct(part, whole):
    return f"{100 * part / whole:.1f}%" if whole else "n/a"


def score(items, predictions):
    scored = failed = category_right = 0
    tp = fp = fn = tn = 0
    deadlines_expected = deadlines_right = invented_deadlines = 0
    mistakes = []

    for item in items:
        pred = predictions.get(item["id"])
        if pred is None:
            failed += 1
            continue
        scored += 1
        label = f'{item["id"]} "{item["subject"][:38]}"'

        if pred.get("category") == item["category"]:
            category_right += 1
        else:
            mistakes.append(f'{label}: category expected {item["category"]}, got {pred.get("category")}')

        predicted_action = bool(pred.get("has_action_item"))
        if item["action"] and predicted_action:
            tp += 1
        elif item["action"]:
            fn += 1
            mistakes.append(f"{label}: missed an action item")
        elif predicted_action:
            fp += 1
            mistakes.append(f"{label}: flagged an action item that is not one")
        else:
            tn += 1

        expected_deadline = item["deadline"]
        predicted_deadline = pred.get("deadline")
        if expected_deadline:
            deadlines_expected += 1
            if predicted_deadline == expected_deadline:
                deadlines_right += 1
            else:
                mistakes.append(f"{label}: deadline expected {expected_deadline}, got {predicted_deadline}")
        elif predicted_deadline:
            invented_deadlines += 1
            mistakes.append(f"{label}: invented a deadline ({predicted_deadline})")

    return {
        "scored": scored,
        "failed": failed,
        "category_right": category_right,
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "deadlines_expected": deadlines_expected,
        "deadlines_right": deadlines_right,
        "invented_deadlines": invented_deadlines,
        "mistakes": mistakes,
    }


def print_report(prompt_name, r):
    precision = r["tp"] / (r["tp"] + r["fp"]) if (r["tp"] + r["fp"]) else 0
    recall = r["tp"] / (r["tp"] + r["fn"]) if (r["tp"] + r["fn"]) else 0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0

    print()
    print("=" * 60)
    print(f"Prompt: {prompt_name} | Emails scored: {r['scored']} | Failed calls: {r['failed']}")
    print(f"Category accuracy: {pct(r['category_right'], r['scored'])} ({r['category_right']}/{r['scored']})")
    print(
        f"Action items: precision {precision:.1%}, recall {recall:.1%}, F1 {f1:.1%} "
        f"(correct {r['tp']}, false alarms {r['fp']}, missed {r['fn']}, correctly ignored {r['tn']})"
    )
    print(
        f"Deadlines: {r['deadlines_right']}/{r['deadlines_expected']} correct "
        f"({pct(r['deadlines_right'], r['deadlines_expected'])}), invented: {r['invented_deadlines']}"
    )
    if r["mistakes"]:
        print("\nMistakes:")
        for line in r["mistakes"]:
            print("  -", line)
    print("=" * 60)


def main():
    parser = argparse.ArgumentParser(description="Score the AI email analysis.")
    parser.add_argument("--prompt", choices=["current", "baseline"], required=True)
    parser.add_argument("--limit", type=int, help="only use the first N emails")
    parser.add_argument("--resume", action="store_true", help="continue from saved answers")
    parser.add_argument("--rescore", action="store_true", help="score saved answers, no AI calls")
    args = parser.parse_args()

    sent, items = load_dataset()
    if args.limit:
        items = items[: args.limit]

    if args.rescore:
        predictions = load_predictions(args.prompt)
    else:
        predictions = load_predictions(args.prompt) if args.resume else {}
        predictions = run_predictions(args.prompt, sent, items, predictions)

    print_report(args.prompt, score(items, predictions))


if __name__ == "__main__":
    main()