"""Compare local models on logged decisions: same facts and options, would the model choose what was chosen?

Does not touch the microscope. Loads the model on the given host, so do not run it on the lab PC during a session.
    .venv/bin/python -m tests.replay_models DECISIONS.jsonl --host http://<box>:11434 --model gemma4:31b-it-q8_0
Each case is asked twice, the second time with the options reversed; a changed choice counts as unsure.
Prints one line per case and the share of: same choice / other choice / unsure."""
import argparse
import json
import time

from copilot_agent.model_router import ask_local


def prompt(d, rev=False):
    """Prompt of one case (without choice and outcome).

    Args:
        d (dict): logged decision with "facts" and "options".
        rev (bool, optional): options in reverse order, to see a position bias. Defaults to False.

    Returns:
        str: prompt.
    """
    o = d["options"][::-1] if rev else d["options"]
    return ("You advise an operator of a low-temperature STM / AFM with a CO tip. Choose the best next step.\n\nFacts: "
            + d["facts"] + "\n\nOptions:\n" + "\n".join(f"- {x}" for x in o)
            + '\n\nAnswer with one JSON object: {"choice": "the option text", "why": "one sentence", "confidence": 0 to 1}')


def main():
    """Run all cases."""
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("file")
    a.add_argument("--host", required=True)
    a.add_argument("--model", required=True)
    a = a.parse_args()
    with open(a.file) as f:
        D = [d for d in map(json.loads, f) if d.get("choice") in (d.get("options") or [])]
    n, t0 = {"same": 0, "other": 0, "unsure": 0}, time.time()
    for d in D:
        c = [ask_local({"model": a.model, "host": a.host}, prompt(d, r)).get("choice") for r in (False, True)]
        k = "unsure" if c[0] != c[1] or c[0] not in d["options"] else "same" if c[0] == d["choice"] else "other"
        n[k] += 1
        print(f"{d.get('n')}: {k:7s} chosen then: {d['choice']} | model: {c[0]}", flush=True)
    print(f"{a.model}: {n} of {len(D)} cases, {(time.time() - t0) / max(1, 2 * len(D)):.0f} s per answer")


if __name__ == "__main__":
    main()
