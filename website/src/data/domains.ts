import type { Localized } from "./types";

/**
 * Presentation metadata for the research directions. Keys are the exact domain
 * ids in benchmarks.json; every number shown on the site is still computed from
 * the JSON files, never written here.
 */

export interface Emblem {
  strokes: string[];
  fills?: { d: string; opacity: number }[];
  dots?: { cx: number; cy: number; r: number; solid?: boolean }[];
  /** Drawn heavier, for the one line that carries the idea. */
  lead?: string;
}

export interface DomainMeta {
  id: string;
  slug: string;
  title: Localized;
  tagline: Localized;
  why: Localized;
  thesis: Localized;
  verifier: Localized;
  harbor: Localized;
  /** Short verifier contract, shown on directions that have not been run yet. */
  contract: Localized;
  accent: string;
  wash: string;
  emblem: Emblem;
}

export const DOMAIN_META: Record<string, DomainMeta> = {
  core: {
    id: "core",
    slug: "core-verified",
    title: { en: "Core Verified Suite", zh: "核心验证套件" },
    tagline: {
      en: "Where the dual loop was proven: code, math, logic and agent-ops tracks evolved end to end.",
      zh: "双环机制在这里得到验证：code、math、logic、agent-ops 四条赛道完整跑通演化。",
    },
    why: {
      en: "Classic-style seeds that every model already aces: the cleanest place to show a ruler can get harder without getting unfair.",
      zh: "经典风格的种子题，所有模型都能做对：最适合证明尺子可以变难而不失公平。",
    },
    thesis: {
      en: "Four curated tracks start from seeds that every model on the ladder already solves. The inner loop co-evolves each task with its reference solver, deterministic verifier and decoys; the outer loop rewrites the evolution playbook from telemetry. Every number on this page is read from the exp_v1 → exp_v3 run artifacts.",
      zh: "四条精选赛道从梯子上所有模型都能做对的种子题出发。内环把每道题与它的参考求解器、确定性验证器和诱饵答案一起演化；外环根据遥测改写演化 playbook。本页每个数字都读自 exp_v1 → exp_v3 的运行产物。",
    },
    verifier: {
      en: "Deterministic Python oracles · Solve-First references · subprocess sandbox",
      zh: "确定性 Python oracle · 先解后判参考答案 · 子进程沙箱",
    },
    harbor: {
      en: "Runs on the v1 runner. The Harbor-native engine (rsi_harbor) carries the same 7-stage coupled gate.",
      zh: "运行在 v1 runner 上。Harbor 原生引擎（rsi_harbor）沿用同一套 7 段耦合门控。",
    },
    contract: { en: "Deterministic Python oracle", zh: "确定性 Python oracle" },
    accent: "#355C9E",
    wash: "#E9EEF7",
    emblem: {
      strokes: ["M6 38h36", "M10 38v-4", "M16 38v-6", "M22 38v-4", "M28 38v-6", "M34 38v-4", "M40 38v-6", "M8 15c10 4 20 12 32 15"],
      fills: [{ d: "M8 14c10 0 20 0 32-2v18C28 27 18 19 8 15z", opacity: 0.14 }],
      lead: "M8 14c10 0 20 0 32-2",
    },
  },
  swe: {
    id: "swe",
    slug: "swe-systems",
    title: { en: "SWE & Systems", zh: "软件工程与系统" },
    tagline: {
      en: "Terminal sessions and real repositories, scored by the tests that ship with them.",
      zh: "终端操作与真实代码仓库，用仓库自带的测试来打分。",
    },
    why: {
      en: "SWE leaderboards saturate and leak fastest. Evolving tasks inside containers keeps the bar moving while unit tests stay the only judge.",
      zh: "SWE 榜单饱和与泄漏最快。在容器里演化题目，标准持续抬高，单元测试始终是唯一的裁判。",
    },
    thesis: {
      en: "Software engineering already ships with the most honest verifier there is: executable tests. RSI-Bench keeps that test as the single scorer and evolves the task around it, from Terminal-Bench sessions to real SWE-bench repositories.",
      zh: "软件工程自带最诚实的验证器：可执行的测试。RSI-Bench 把测试保留为唯一的打分器，只演化测试周围的题目，从 Terminal-Bench 的终端会话到 SWE-bench 的真实仓库。",
    },
    verifier: {
      en: "Containerised test.sh · FAIL_TO_PASS / PASS_TO_PASS unit tests",
      zh: "容器内 test.sh · FAIL_TO_PASS / PASS_TO_PASS 单元测试",
    },
    harbor: {
      en: "Terminal-Bench and SWE-bench are Harbor-native: their tasks import directly.",
      zh: "Terminal-Bench 与 SWE-bench 是 Harbor 原生格式，题目可直接导入。",
    },
    contract: { en: "Executable tests, no LLM judge", zh: "可执行测试，无 LLM 裁判" },
    accent: "#2F6F73",
    wash: "#E5F0F0",
    emblem: {
      strokes: ["M9 10h30a3 3 0 0 1 3 3v22a3 3 0 0 1-3 3H9a3 3 0 0 1-3-3V13a3 3 0 0 1 3-3z", "M6 17h36"],
      fills: [{ d: "M9 10h30a3 3 0 0 1 3 3v4H6v-4a3 3 0 0 1 3-3z", opacity: 0.14 }],
      dots: [
        { cx: 10.5, cy: 13.5, r: 1.1, solid: true },
        { cx: 14, cy: 13.5, r: 1.1, solid: true },
        { cx: 17.5, cy: 13.5, r: 1.1, solid: true },
      ],
      lead: "M13 23l5 4-5 4M22 31h10",
    },
  },
  data: {
    id: "data",
    slug: "data-spreadsheets",
    title: { en: "Data & Spreadsheets", zh: "数据与表格" },
    tagline: {
      en: "SQL, analytics, pipelines and spreadsheets, checked against executed outputs.",
      zh: "SQL、数据分析、数据管道与电子表格，按执行结果核对。",
    },
    why: {
      en: "Analytics answers are easy to check and just as easy to memorise. Mutation-tested databases let tasks evolve while answers stay exact.",
      zh: "分析题的答案好核对，也好背。用变异数据库做验证，题目可以演化，答案依然精确。",
    },
    thesis: {
      en: "Data work is judged by what the query or pipeline actually produces. BIRD-SQL verifies against mutated SQLite databases, so a memorised answer cannot pass; DABstep, DE-Bench and SpreadsheetBench extend the same contract to multi-step analysis, Airflow + dbt pipelines and spreadsheets.",
      zh: "数据工作看的是查询或管道真正产出了什么。BIRD-SQL 在变异过的 SQLite 数据库上验证，背下来的答案过不了；DABstep、DE-Bench 和 SpreadsheetBench 把同一约定扩展到多步分析、Airflow + dbt 管道和电子表格。",
    },
    verifier: {
      en: "Executed-output comparison · mutation-DB checks · numeric reward.json",
      zh: "执行结果比对 · 变异数据库检查 · 数值型 reward.json",
    },
    harbor: {
      en: "BIRD-SQL runs on a built-in adapter; DABstep and SpreadsheetBench are Harbor-native; DE-Bench needs an adapter.",
      zh: "BIRD-SQL 走内置适配器；DABstep 与 SpreadsheetBench 是 Harbor 原生；DE-Bench 需要适配器。",
    },
    contract: { en: "Executed-output match", zh: "执行结果比对" },
    accent: "#8A5A2B",
    wash: "#F4ECE2",
    emblem: {
      strokes: ["M8 9h32v30H8z", "M8 16.5h32", "M8 24h32", "M8 31.5h32", "M18 9v30", "M29 9v30"],
      fills: [
        { d: "M8 9h32v7.5H8z", opacity: 0.12 },
        { d: "M18 24h11v7.5H18z", opacity: 0.5 },
      ],
    },
  },
  tool: {
    id: "tool",
    slug: "tool-use-mcp",
    title: { en: "Tool-Use & MCP", zh: "工具调用与 MCP" },
    tagline: {
      en: "Stateful APIs and MCP servers, scored on the final state and on policy.",
      zh: "有状态 API 与 MCP 服务，按最终状态和策略合规打分。",
    },
    why: {
      en: "Agents that call tools can look right while breaking policy. Checking final state, not transcripts, keeps evolved tasks honest.",
      zh: "调用工具的 agent 可能看着做对了，实际却违反了策略。检查最终状态而不是对话记录，演化出的题目才可信。",
    },
    thesis: {
      en: "Tool-use tasks are graded by what the agent leaves behind: order, inventory and refund state, plus policy compliance. Tool-Policy follows the τ²-bench / BFCL multi-turn style; MCPMark's local Docker split brings programmatic checks of MCP task state.",
      zh: "工具调用题看 agent 最后留下了什么：订单、库存与退款状态，以及是否遵守策略。Tool-Policy 沿用 τ²-bench / BFCL 的多轮风格；MCPMark 的本地 Docker 子集带来对 MCP 任务状态的程序化检查。",
    },
    verifier: {
      en: "Final-state + policy checks · programmatic task-state scripts",
      zh: "最终状态 + 策略检查 · 程序化任务状态脚本",
    },
    harbor: {
      en: "Tool-Policy runs on a built-in adapter; MCPMark needs an adapter for its local Docker split.",
      zh: "Tool-Policy 走内置适配器；MCPMark 的本地 Docker 子集需要适配器。",
    },
    contract: { en: "Final-state verification", zh: "最终状态验证" },
    accent: "#6B4FA0",
    wash: "#EFEAF6",
    emblem: {
      strokes: ["M15 24h5", "M27.4 21.4l7-5.6", "M27.4 26.6l7 5.6"],
      dots: [
        { cx: 24, cy: 24, r: 4.2 },
        { cx: 11, cy: 24, r: 3.6 },
        { cx: 37.5, cy: 13.5, r: 3.6 },
        { cx: 37.5, cy: 34.5, r: 3.6 },
        { cx: 24, cy: 24, r: 1.6, solid: true },
      ],
    },
  },
  formal: {
    id: "formal",
    slug: "formal-verification",
    title: { en: "Formal Verification", zh: "形式化验证" },
    tagline: {
      en: "Lean 4 proofs, checked by the kernel: the strictest judge there is.",
      zh: "Lean 4 证明，由内核检查：最严格的裁判。",
    },
    why: {
      en: "A proof either type-checks or it does not. That makes formal verification the cleanest arena to evolve harder tasks with zero judge drift.",
      zh: "证明要么通过类型检查，要么不通过。这让形式化验证成为演化更难题目、裁判零漂移的最干净场景。",
    },
    thesis: {
      en: "VERINA and VeriSoftBench pair specifications with Lean 4 proofs. The Lean kernel is a deterministic verifier by construction, so the coupled gate only has to confirm that the reference proof checks and that every decoy fails.",
      zh: "VERINA 与 VeriSoftBench 把规格说明和 Lean 4 证明配成对。Lean 内核天生就是确定性验证器，耦合门控只需确认参考证明能通过、每个诱饵都失败。",
    },
    verifier: { en: "Lean 4 kernel check · no LLM judge", zh: "Lean 4 内核检查 · 无 LLM 裁判" },
    harbor: {
      en: "Both benchmarks need a Harbor adapter with a Lean 4 toolchain in the task environment.",
      zh: "两个基准都需要 Harbor 适配器，并在任务环境里装好 Lean 4 工具链。",
    },
    contract: { en: "Lean 4 kernel-checked", zh: "Lean 4 内核判定" },
    accent: "#16704C",
    wash: "#E4F1EA",
    emblem: {
      strokes: ["M28 16h12", "M28 24h12", "M28 32h4"],
      fills: [{ d: "M35 29h5.5v5.5H35z", opacity: 0.9 }],
      lead: "M11 11v26M11 24h11",
    },
  },
  optim: {
    id: "optim",
    slug: "optimization-kernels",
    title: { en: "Optimization & Kernels", zh: "优化与算子" },
    tagline: {
      en: "Make it correct, then make it fast: measured, not judged.",
      zh: "先做对，再做快：靠测量，不靠打分模型。",
    },
    why: {
      en: "Speedup is a continuous, verifiable signal: correctness first, then wall-clock. Evolution can keep raising the bar without a ceiling.",
      zh: "加速比是连续且可验证的信号：先过正确性，再比耗时。演化可以持续抬高标准，没有天花板。",
    },
    thesis: {
      en: "AlgoTune measures CPU speedup over a reference solver; KernelBench-Verified checks CUDA / Triton kernels for numerical correctness against PyTorch before timing them. Both give RSI-Bench a graded reward instead of a bare pass / fail.",
      zh: "AlgoTune 测量相对参考求解器的 CPU 加速比；KernelBench-Verified 先对照 PyTorch 检查 CUDA / Triton 算子的数值正确性，再计时。两者都给 RSI-Bench 一个连续的奖励，而不只是通过 / 失败。",
    },
    verifier: {
      en: "Correctness check → measured speedup over the reference",
      zh: "正确性检查 → 相对参考实现的实测加速比",
    },
    harbor: {
      en: "AlgoTune is Harbor-native; KernelBench-Verified needs an adapter and GPU workers.",
      zh: "AlgoTune 是 Harbor 原生；KernelBench-Verified 需要适配器和 GPU worker。",
    },
    contract: { en: "Correct, then timed", zh: "先验正确，再计时" },
    accent: "#B5492A",
    wash: "#F8E9E3",
    emblem: {
      strokes: ["M9 33a15 15 0 0 1 30 0", "M12.6 23.4l2.2 1.4", "M24 18v2.6", "M35.4 23.4l-2.2 1.4", "M9 38.5h30"],
      dots: [{ cx: 24, cy: 33, r: 2.2, solid: true }],
      lead: "M24 33l8-9",
    },
  },
  interactive: {
    id: "interactive",
    slug: "interactive-reasoning",
    title: { en: "Interactive Reasoning", zh: "交互式推理" },
    tagline: {
      en: "Grid puzzles, hidden-rule worlds, and executable reasoning tasks.",
      zh: "网格谜题、隐藏规则世界与可执行判分的推理任务。",
    },
    why: {
      en: "Rule induction, exploration and multi-step planning, scored only by exact grids, hidden layouts and executable checkers.",
      zh: "规则归纳、探索与多步规划，只由精确网格、隐藏布局和可执行判分器打分。",
    },
    thesis: {
      en: "Three locally evolvable domains: ARC-AGI-2 grid induction, Interactive World black-box environments in the style of ARC-AGI-3, and Reasoning Gym executable tasks. Together they ran five multi-generation experiments over 18 seeds, six per domain: the G0 → G3 RSI arm, static and naive ablations, a cross-family evolver swap and the Frontier-Break calibration, graded by a six-family model panel.",
      zh: "三个可在本地演化的领域：ARC-AGI-2 网格归纳、ARC-AGI-3 风格的 Interactive World 黑盒环境，以及 Reasoning Gym 可执行推理题。三个领域共 18 个种子（每域 6 个），完整跑完五组多代实验：G0 → G3 的 RSI 主臂、static 与 naive 消融、跨家族 evolver 互换，以及 Frontier-Break 校准，由六个模型家族组成的评测面板判分。",
    },
    verifier: { en: "Exact grids, hidden layouts, and executable scorers", zh: "精确网格比对、隐藏布局与程序化评分" },
    harbor: {
      en: "Each domain ships a Harbor adapter; one test.sh scores oracle, decoys and agents alike.",
      zh: "每个领域都有 Harbor 适配器；oracle、诱饵与被测 agent 共用同一个 test.sh 打分。",
    },
    contract: { en: "Deterministic task scoring", zh: "确定性任务判分" },
    accent: "#A23E6B",
    wash: "#F6E8EF",
    emblem: {
      strokes: ["M9 9h30v30H9z", "M19 9v30", "M29 9v30", "M9 19h30", "M9 29h30"],
      fills: [
        { d: "M9 9h10v10H9z", opacity: 0.16 },
        { d: "M29 29h10v10H29z", opacity: 0.55 },
      ],
      lead: "M14 14v10h10v10h10",
    },
  },
};

const FALLBACK_ACCENT = { accent: "#6B6A64", wash: "#F1EFEA" };

/** Metadata for any id in benchmarks.json; unknown ids still render with neutral styling. */
export function metaFor(id: string, label: Localized): DomainMeta {
  const known = DOMAIN_META[id];
  if (known) return known;
  return {
    id,
    slug: id,
    title: label,
    tagline: label,
    why: label,
    thesis: label,
    verifier: { en: "—", zh: "—" },
    harbor: { en: "—", zh: "—" },
    contract: { en: "—", zh: "—" },
    ...FALLBACK_ACCENT,
    emblem: { strokes: ["M10 24h28", "M24 10v28"] },
  };
}
