"""Offline MiniCPM routing audit on real local evidence. No ground-truth planet labels."""

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path


def cases(db):
    from kepler.local_models import diagnostic_prompt

    seen = {423127506, 100097717, 34637610, 146559015, 128465330}
    counts = Counter()
    examples = []
    for table, states in (
        ("deep_reviews", ("caution", "inspect")),
        ("split_reviews", ("caution", "weak")),
    ):
        for tic, raw in db.execute(
            f"SELECT tic,data FROM {table} WHERE state IN (?,?) ORDER BY tic, rowid",
            states,
        ):
            if tic in seen:
                continue
            item = json.loads(raw)
            test = item["holdout"]
            fit = item["fit"]
            warnings = item.get("cautions", [])
            if table == "split_reviews":
                label = "MORE"
                evidence = warnings + ["Only one sector in this evidence"]
            else:
                evidence = warnings + [
                    f"Similar period in S{test['sector']} · {test['state']}"
                ]
                if any(
                    p["state"] == "Repeat to inspect"
                    for p in test.get("field_controls", [])
                ):
                    label = "DETECTOR"
                elif fit["odd_even_z"] is None or fit["odd_even_z"] > 4:
                    label = "BINARY"
                elif any(
                    "stellar period" in w or "Depth differs" in w for w in warnings
                ):
                    label = "ROTATION"
                else:
                    label = "REVIEW"
            if counts[label] >= 6:
                continue
            seen.add(tic)
            counts[label] += 1
            examples.append(
                dict(
                    tic=tic,
                    expected=label,
                    prompt=diagnostic_prompt(". ".join(evidence)),
                )
            )
            if table == "split_reviews" and counts["MORE"] >= 6:
                break
    return examples


def score(rows):
    counts = Counter((row["expected"], row["response"]) for row in rows)
    return dict(
        total=len(rows),
        agreed=sum(n for (ref, answer), n in counts.items() if ref == answer),
        confusion={f"{a} -> {b}": n for (a, b), n in sorted(counts.items())},
    )


def evaluate():
    import subprocess

    from mlx_lm import generate, load

    model, tok = load(str(Path.home() / "Models" / "MiniCPM5-2B-MLX"))
    for line in sys.stdin:
        if (
            sys.platform == "darwin"
            and int(
                subprocess.check_output(
                    ["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"]
                )
            )
            > 1
        ):
            break
        case = json.loads(line)
        prompt = tok.apply_chat_template(
            [dict(role="user", content=case["prompt"])],
            tokenize=False,
            add_generation_prompt=True,
            enable_thinking=False,
        )
        case["response"] = generate(
            model, tok, prompt=prompt, max_tokens=8, verbose=False
        ).strip()
        print(json.dumps(case), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["cases", "evaluate", "score"])
    task = parser.parse_args().action
    if task == "cases":
        from kepler import autonomy

        for case in cases(autonomy.reader()):
            print(json.dumps(case))
    if task == "evaluate":
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TOKENIZERS_PARALLELISM"] = "false"
        os.nice(10)
        evaluate()
    if task == "score":
        print(json.dumps(score([json.loads(line) for line in sys.stdin]), indent=2))
