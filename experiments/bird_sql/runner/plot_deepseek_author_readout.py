"""Verify and plot the DeepSeek readout without changing the original scores."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import PercentFormatter

ARMS = {"rsi": "Adaptive playbook", "static": "Frozen playbook"}
STYLES = {
    "qwen": ("Qwen3.8-Flash-Next", "#0072B2", "o", "--"),
    "hy4-flash": ("Hy4 Flash", "#007D69", "D", "-"),
    "deepseek": ("DeepSeek V4.1 Flash · task author", "#90417C", "s", "-."),
    "codex": ("GPT-6.2-Sol · held out", "#9A6100", "X", "None"),
}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def validate(original, supplement):
    previous = read(original / "results.json")
    current = read(supplement / "results-with-deepseek.json")
    receipts = read(supplement / "deepseek-scores.json")
    index = {(r["arm"], r["generation"], r["seed_id"]): r for r in receipts}
    seed_ids = previous["plan"]["seed_ids"]
    assert current["plan"] == previous["plan"]
    assert current["supplement"]["selection_feedback"] is False
    assert len(receipts) == len(index) == 2 * 4 * len(seed_ids)
    for arm in ARMS:
        assert len(current["comparison"][arm]) == len(previous["comparison"][arm]) == 4
        for gen, (new, old) in enumerate(zip(current["comparison"][arm], previous["comparison"][arm])):
            checkpoint = read(original / arm / f"g{gen}_eval.json")
            assert [row["seed_id"] for row in checkpoint["tasks"]] == seed_ids
            observed = Counter()
            for row in checkpoint["tasks"]:
                receipt = index[arm, gen, row["seed_id"]]
                assert receipt["task_id"] == row["task_id"] and not receipt["error"]
                observed["pass" if receipt["passed"] else "fail"] += 1
            assert new["counts"]["deepseek"] == observed
            original_counts = {name: values for name, values in new["counts"].items() if name != "deepseek"}
            assert {**new, "counts": original_counts} == old
    return current, len(seed_ids)


def render(data, n, root):
    color = "#173047"
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10.6, "pdf.fonttype": 42})
    fig, axes = plt.subplots(1, 2, sharey=True, figsize=(10.9, 4.75))
    fig.subplots_adjust(left=.082, right=.978, top=.878, bottom=.307, wspace=.13)
    for label, (arm, title), ax in zip("AB", ARMS.items(), axes, strict=True):
        ax.text(0, 1.059, f"{label}  {title}", transform=ax.transAxes,
                fontsize=12.5, color=color, fontweight="bold")
        rows = data["comparison"][arm]
        for model, (_, line_color, marker, linestyle) in STYLES.items():
            points = [(row["generation"], row["counts"][model].get("pass", 0) / n)
                      for row in rows if model in row["counts"]]
            offsets = {"qwen": 0.0, "hy4-flash": 0.0, "deepseek": -.072, "codex": .096}
            xs, ys = zip(*points)
            ax.plot([x + offsets[model] for x in xs], ys, color=line_color, marker=marker,
                    linestyle=linestyle, linewidth=2.3 if model == "hy4-flash" else 1.8,
                    markersize=7.4 if model != "qwen" else 5.2, markeredgewidth=1.5,
                    markerfacecolor=line_color if model == "qwen" else "white",
                    zorder=4 if model == "qwen" else 3)
        ax.set(xlim=(-.22, 3.22), ylim=(-.038, 1.045), xticks=range(4),
               xticklabels=["G0", "G1", "G2", "G3"], yticks=[0, .25, .5, .75, 1])
        ax.tick_params(length=0, colors=color, pad=6)
        ax.yaxis.set_major_formatter(PercentFormatter(1, decimals=0))
        ax.set_axisbelow(True)
        ax.grid(axis="y", color="#d7e2eb", linewidth=1)
        ax.spines[["top", "right", "left", "bottom"]].set_visible(False)
    axes[0].set_ylabel("Task accuracy", color=color, labelpad=8)
    fig.supxlabel("RSI generation", fontsize=10.7, color=color, y=.218)
    handles = [Line2D([], [], label=name, color=c, marker=m, linestyle=ls, linewidth=1.9,
                      markersize=6.5, markeredgewidth=1.4, markerfacecolor=c if model == "qwen" else "white")
               for model, (name, c, m, ls) in STYLES.items()]
    fig.legend(handles=handles, loc="lower center", bbox_to_anchor=(.53, .083), ncol=2,
               frameon=False, labelcolor=color, handlelength=2.3, columnspacing=3)
    fig.text(.5, .045, f"{n} lineages per point  ·  DeepSeek measured after task selection  ·  GPT measured at G0 and G3",
             ha="center", color="#4c657b", fontsize=9.1)
    for ext in ("png", "pdf"):
        fig.savefig(root / f"bird-meta-rsi-with-deepseek.{ext}", facecolor="white", dpi=300)
    plt.close(fig)


def report(data, n, root):
    meta = data["supplement"]
    rows = []
    notes = [
        "# DeepSeek author readout on selected BIRD-SQL tasks", "",
        "DeepSeek V4.1 Flash authored both task suites and updated the adaptive playbook. "
        "This readout scores the selected tasks after both suites were locked. "
        "The original Qwen and Hy4 model feedback and GPT's independent scores were retained.", "",
        f"The solver used high reasoning and a {meta['max_tokens']:,}-token output cap. "
        f"The verifier scored {meta['score_rows']} rows across the two arms. "
        f"There were {meta['unique_completions']} distinct model completions, including "
        f"{meta['g0_reused']} exact G0 replies from the earlier 120k reference. "
        f"The runner checked {meta['locked_files']} task and verifier file hashes before and after scoring.", "",
        "| Playbook | Generation | Qwen | Hy4 Flash | DeepSeek author | GPT hold-out |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for arm, label in ARMS.items():
        for row in data["comparison"][arm]:
            counts = row["counts"]
            values = [counts[model].get("pass", 0) if model in counts else None for model in STYLES]
            cells = ["—" if v is None else f"{v}/{n}" for v in values]
            notes.append(f"| {label} | G{row['generation']} | " + " | ".join(cells) + " |")
            rows.append([arm, row["generation"], n, *values])
    (root / "DEEPSEEK_READOUT.md").write_text("\n".join(notes) + "\n", encoding="utf-8")
    with (root / "curve-with-deepseek.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["arm", "generation", "n", "qwen_correct", "hy4_correct", "deepseek_correct", "gpt_correct"])
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original", type=Path, required=True)
    parser.add_argument("--supplement", type=Path, required=True)
    args = parser.parse_args()
    data, n = validate(args.original, args.supplement)
    render(data, n, args.supplement)
    report(data, n, args.supplement)


if __name__ == "__main__":
    main()
