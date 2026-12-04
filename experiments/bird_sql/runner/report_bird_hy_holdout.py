"""Export the paired BIRD-SQL evolution curves and a compact run report."""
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
MODELS = {
    "qwen": ("Qwen3.8-Flash-Next", "#0072B2", "o", "--"),
    "hy4-flash": ("Hy4 Flash", "#007D69", "D", "-"),
    "codex": ("GPT-6.2-Sol · held out", "#9A6100", "X", "None"),
}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def validate(root):
    results = read(root / "results.json")
    holdout_path = root / "holdout.json"
    holdout = read(holdout_path)
    audit = read(root / "final-gate-replay.json")
    size = len(results["plan"]["seed_ids"])
    assert results["plan"]["codex_in_ladder"] is False
    assert len(holdout) == 4 * size and all(not row["error"] for row in holdout)
    assert len(audit) == 2 * size and all(row["passed"] for row in audit)
    assert (root / "pre-holdout-lock.json").is_file()
    held_index = {(row["arm"], row["generation"], row["seed_id"]): row for row in holdout}
    assert len(held_index) == len(holdout)
    checked = set()
    for arm in ARMS:
        stages = results["comparison"][arm]
        assert len(stages) == results["plan"]["generations"] + 1
        for generation, summary in enumerate(stages):
            expected = {"qwen": Counter(), "hy4-flash": Counter()}
            if generation in (0, 3):
                expected["codex"] = Counter()
            checkpoint = read(root / f"{arm}/g{generation}_eval.json")
            assert [row["seed_id"] for row in checkpoint["tasks"]] == results["plan"]["seed_ids"]
            for task in checkpoint["tasks"]:
                trials = task["evals"]
                assert len(trials) == 2 and {trial["model"] for trial in trials} == {"qwen", "hy4-flash"}
                for trial in trials:
                    assert not trial["error"]
                    expected[trial["model"]]["pass" if trial["passed"] else "fail"] += 1
                if generation in (0, 3):
                    key = arm, generation, task["seed_id"]
                    held = held_index[key]
                    assert held["task_id"] == task["task_id"]
                    expected["codex"]["pass" if held["passed"] else "fail"] += 1
                    checked.add(key)
            assert summary["generation"] == generation and summary["counts"] == expected
    assert checked == held_index.keys()
    return results, size


def make_figure(root, results, size):
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 11, "pdf.fonttype": 42})
    fig, axes = plt.subplots(1, 2, sharey=True, figsize=(10.5, 4.25))
    fig.subplots_adjust(left=.085, right=.981, top=.865, bottom=.28, wspace=.13)
    color = "#173047"
    for (arm, name), ax in zip(ARMS.items(), axes, strict=True):
        subtitle = "A" if arm == "rsi" else "B"
        ax.text(0, 1.055, f"{subtitle}  {name}", transform=ax.transAxes,
                fontsize=12.5, color=color, fontweight="bold")
        rows = results["comparison"][arm]
        for key, (_, line_color, marker, linestyle) in MODELS.items():
            points = [(row["generation"], row["counts"][key].get("pass", 0) / size)
                      for row in rows if key in row["counts"]]
            xs, ys = zip(*points)
            if key == "codex":
                xs = [x + .1 for x in xs]
            ax.plot(xs, ys, color=line_color, marker=marker, linestyle=linestyle,
                    linewidth=1.9 if key == "qwen" else 2.65, markersize=5 if key == "qwen" else 8.5,
                    markeredgewidth=1.5, zorder=4 if key == "qwen" else 3,
                    markerfacecolor="white" if key in ("hy4-flash", "codex") else line_color)
        ax.set(xlim=(-.17, 3.23), ylim=(-.038, 1.05), xticks=range(4),
               xticklabels=["G0", "G1", "G2", "G3"], yticks=[0, .25, .5, .75, 1])
        ax.tick_params(length=0, colors=color, pad=6)
        ax.yaxis.set_major_formatter(PercentFormatter(1, decimals=0))
        ax.set_axisbelow(True)
        ax.grid(axis="y", color="#d7e2eb", linewidth=1)
        ax.spines[["top", "right", "left", "bottom"]].set_visible(False)
    axes[0].set_ylabel("Task accuracy", color=color, labelpad=8)
    fig.supxlabel("RSI generation", fontsize=11, color=color, y=.177)
    handles = [Line2D([], [], label=name, color=c, marker=m, linestyle=ls, linewidth=2.35,
                      markersize=7.6, markeredgewidth=1.7, markerfacecolor=c if key == "qwen" else "white")
               for key, (name, c, m, ls) in MODELS.items()]
    fig.legend(handles=handles, loc="lower center", bbox_to_anchor=(.53, .095), ncol=3,
               frameon=False, labelcolor=color, handlelength=2.4)
    fig.text(.5, .056, f"{size} BIRD Mini-Dev lineages per point  ·  GPT evaluated at G0 and G3 after both suites were locked",
             ha="center", color="#4c657b", fontsize=9.4)
    for ext in ("png", "pdf"):
        fig.savefig(root / f"bird-meta-rsi.{ext}", facecolor="white", dpi=300)
    plt.close(fig)


def make_report(root, results, size):
    plan = results["plan"]
    text = [
        "# BIRD-SQL Meta-RSI with a DeepSeek author and GPT hold-out", "",
        "- **Owner** Xiao Cui",
        "- **Source** BIRD Mini-Dev SQLite",
        "- **Backend** Network-disabled Docker verifier",
        f"- **Budget** {size} seeds, three evolution rounds, two candidate slots per lineage and round "
        f"(operator seed {plan['seed']}, one trial per model and selected task)", "",
        f"Both arms started from the same {size} BIRD Mini-Dev lineages and ran G0–G3. "
        "DeepSeek V4.1 Flash proposed tasks and updated the adaptive playbook. "
        "The control kept the G0 playbook fixed. Qwen3.8-Flash-Next and Hy4 Flash "
        "provided candidate-selection feedback with Qwen in the strong tier and Hy in the weak tier. "
        "GPT-6.2-Sol scored the locked G0 and G3 "
        "suites after evolution in both arms finished.", "",
        f"Qwen and DeepSeek used {plan['qwen_cap']:,} requested output tokens. The author "
        f"could retry a length stop at {plan['author_retry_cap']:,} on qualified deployments. "
        "WorkBuddy desktop and Codex CLI used provider-set limits. Hy answered each question in a fresh desktop task, with an explicit instruction to return SQL inline. The bridge checked zero credits and the Hy4 Flash model label on every desktop response. "
        "The Qwen G0 responses were reused for exactly matched prompts. Each G0 model response was shared across the arms.", "",
        "Evolved tasks introduce alternative feeds with the same schema and use a business rule "
        "to identify the approved feed. The verifier checks source-swapped, policy-flipped "
        "and data-mutated snapshots. Docker gold and decoy replay passed for every G3 task.", "",
        "| Playbook | Generation | Qwen | Hy4 Flash | GPT hold-out | Hy only | Qwen only | Fallbacks |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    rows = []
    for arm, name in ARMS.items():
        for g, element in enumerate(results["comparison"][arm]):
            checkpoint = read(root / f"{arm}/g{g}_eval.json")
            splits = Counter()
            for task in checkpoint["tasks"]:
                scores = {trial["model"]: trial["passed"] for trial in task["evals"]}
                splits[scores["qwen"], scores["hy4-flash"]] += 1
            counts = element["counts"]
            values = {model: counts[model].get("pass", 0) if model in counts else None for model in MODELS}
            scores = ["—" if val is None else f"{val}/{size}" for val in values.values()]
            parts = [name, f"G{g}", *scores, str(splits[False, True]), str(splits[True, False]),
                     str(element["fallbacks"])]
            text.append("| " + " | ".join(parts) + " |")
            rows.append([arm, g, size, *values.values(), splits[False, True], splits[True, False],
                         element["fallbacks"]])
    text.extend(["", "“Hy only” and “Qwen only” count tasks solved by exactly that model. "
                 "These are descriptive comparisons on one cohort and one operator seed. "
                 "The in-loop scores informed task selection. GPT is the independent solver.", ""])
    scores = {arm: {model: element.get("pass", 0) for model, element in
                    results["comparison"][arm][-1]["counts"].items()} for arm in ARMS}
    adaptive, frozen = scores["rsi"], scores["static"]
    gap = {arm: 100 * (vals["qwen"] - vals["hy4-flash"]) / size for arm, vals in scores.items()}
    proof = read(root / "verification.json")
    text.extend([
        "## G3 comparison", "",
        f"The Qwen–Hy gap at G3 was {gap['rsi']:g} percentage points with the adaptive playbook "
        f"and {gap['static']:g} with the frozen playbook. GPT solved {adaptive['codex']}/{size} "
        f"adaptive tasks and {frozen['codex']}/{size} frozen tasks. Qwen, Hy4 and GPT each passed fewer "
        "adaptive tasks at G3. The single-cohort result leaves open "
        "whether adaptation consistently improves separation while preserving strong-solver success.", "",
        "| G3 | Candidate gate passes | Evolved lineages | Mean fitness | Mean slope | Saturation |",
        "|---|---:|---:|---:|---:|---:|",
        *[f"| {label} | {round(m['gate_yield'] * m['candidates_evaluated'])}/{m['candidates_evaluated']} | "
          f"{size - m['fallbacks']}/{size} | {m['mean_fitness']:.4f} | {m['mean_slope']:+.3f} | "
          f"{m['saturation_rate']:.1%} |" for label, m in (
              (name, results["comparison"][arm][-1]["summary"]) for arm, name in ARMS.items())], "",
        "The [DeepSeek author readout](deepseek-readout/DEEPSEEK_READOUT.md) adds its answers on "
        "the locked G0–G3 suites. The [four-model figure](deepseek-readout/bird-meta-rsi-with-deepseek.png) "
        "plots these scores alongside the original ladder and hold-out scores.", "",
        f"The desktop recorded {proof['workbuddy_unique_completions']} unique Hy completions and "
        f"{proof['workbuddy_credits']} total WorkBuddy credits. GPT produced {proof['gpt_unique_completions']} "
        "unique prompt completions for the 32 scored endpoint rows, with exact prompt reuse "
        "across matching tasks. The audit rechecked all frozen artifact hashes after the run.", "",
    ])
    (root / "REPORT.md").write_text("\n".join(text), encoding="utf-8")
    with (root / "curve.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["arm", "generation", "n", "qwen_correct", "hy_correct", "gpt_correct",
                         "hy_only", "qwen_only", "fallbacks"])
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    results, size = validate(args.root)
    make_figure(args.root, results, size)
    make_report(args.root, results, size)


if __name__ == "__main__":
    main()
