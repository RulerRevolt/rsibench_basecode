import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import type { Lang, Localized } from "./data/types";

const STRINGS = {
  en: {
    "nav.tracker": "Tracker",
    "nav.proof": "Proof",
    "nav.method": "Method",
    "nav.maintain": "Maintain",
    "nav.github": "GitHub",
    "nav.blog": "Blog",
    "nav.lang": "Switch language",

    "hero.eyebrow": "Self-evolving benchmarks · Dual-loop RSI",
    "hero.title.a": "The ruler must",
    "hero.title.b": "improve first.",
    "hero.dek":
      "Static benchmarks saturate in months. RSI-Bench evolves its own tasks and deterministic verifiers in an inner loop, rewrites its evolution strategy in an outer loop, and gates every candidate through a 7-stage harness-coupled check, so a harder ruler stays a fair one.",
    "hero.cta.tracker": "Open the tracker",
    "hero.cta.blog": "Read the experiment write-up",
    "hero.honesty": "Every number on this site is read from run artifacts. Queued benchmarks show — on purpose.",

    "kpi.completed": "Completed suites",
    "kpi.completed.sub": "verified tracks, from {runs} runs (exp_v1 → exp_v3)",
    "kpi.tracked": "Benchmarks tracked",
    "kpi.tracked.sub": "across {domains} domains · {verified} verified · {pilot} pilot · {queued} queued",
    "kpi.slope": "Best clean discrimination slope",
    "kpi.slope.sub": "{run}: {g0} at G0 → {final}; exp_v1 Meta-RSI {v1} vs. Static +0.150",
    "kpi.seam": "Zero-seam gate yield",
    "kpi.seam.sub": "{run} · `<answer>` seam {peak} in {peakRun} → {zero}",

    "tracker.kicker": "01 — Benchmark evolution tracker",
    "tracker.title": "Where every vertical stands",
    "tracker.dek":
      "One row per benchmark, driven by a single JSON file. Verified rows show G0 → evolved saturation, discrimination slope and gate yield from real runs; pilot and queued rows stay empty until a run is synced.",
    "tracker.domain": "Domain",
    "tracker.all": "All",
    "tracker.status": "Status",
    "tracker.search": "Search benchmarks, models, verifiers…",
    "tracker.results": "{n} of {total} benchmarks",
    "tracker.empty": "No benchmark matches these filters.",
    "tracker.reset": "Reset filters",
    "col.benchmark": "Benchmark",
    "col.domain": "Domain",
    "col.status": "Status",
    "col.saturation": "Saturation G0 → evolved",
    "col.slope": "Slope lift",
    "col.gate": "Gate yield",
    "col.latency": "Strong-tier latency",
    "sort.by": "Sort by {col}",
    "status.verified": "Verified",
    "status.pilot_ready": "Pilot ready",
    "status.queued": "Portfolio B · queued",
    "filter.verified": "Verified results",
    "filter.pilot_ready": "Pilot ready",
    "filter.queued": "Portfolio B queued",
    "harbor.native": "Harbor Native",
    "harbor.adapter": "Harbor Adapter",
    "harbor.v1": "v1 Pipeline",
    "row.expand": "Show details for {name}",
    "row.collapse": "Hide details for {name}",
    "row.pilot": "Gate {passed}/{seeds} seeds",
    "row.awaiting": "Awaiting run",
    "detail.models": "Models evaluated",
    "detail.evolver": "Evolver",
    "detail.weak": "Weak tier",
    "detail.strong": "Strong tier",
    "detail.heldout": "Held-out",
    "detail.verifier": "Verifier",
    "detail.goodhart": "Anti-Goodhart status",
    "detail.note": "Notes",
    "detail.upstream": "Upstream",
    "detail.runs": "Per-experiment results",
    "detail.run": "Run",
    "detail.sat": "Saturation",
    "detail.slope": "Slope",
    "detail.gate": "Gate",
    "detail.ladder": "Ladder pass rate G0 → final",
    "detail.ho": "Held-out pass",
    "detail.source": "Source",
    "detail.pilotcheck": "Pilot gate check",
    "detail.nometrics": "No metrics yet. This row shows — until `sync_run.py` publishes a real run.",
    "detail.latencyRole.held_out": "held-out",
    "detail.latencyRole.in_loop_strong": "in-loop strong tier",
    "goodhart.zero_seam": "Zero seam (verified)",
    "goodhart.coupled_gate": "Coupled gate (pilot)",
    "goodhart.planned": "Planned",

    "proof.kicker": "02 — Empirical proof",
    "proof.title": "What four runs actually showed",
    "proof.dek":
      "Two charts carry the argument: outer-loop Meta-RSI separates models better than frozen prompts, and an evaluation-harness seam spreads by selection until the gate is coupled to the live evaluator.",
    "chart1.title": "Meta-RSI vs. Static, exp_v1 G0 → G3",
    "chart1.dek": "Same 20 seeds, same initial playbook, same 120-slot budget. Only the outer-loop Meta-Evolver differs.",
    "chart1.raw": "Raw",
    "chart1.clean": "Clean (de-confounded)",
    "chart1.slope": "Discrimination slope (strong − weak)",
    "chart1.sat": "Saturation (share of tasks all models solve)",
    "chart1.cleanNote":
      "Clean values remove the sandbox `_attr` false negatives found by the G3 audit (7 in RSI-G3, 0 in Static-G3). G1–G2 were not re-audited, so clean mode joins G0 to G3 with a dotted line.",
    "chart1.rawNote": "Raw values exactly as logged by the runner. RSI-G3 raw includes 7 sandbox false negatives.",
    "chart1.rawGhost": "raw (context)",
    "chart1.endpoints": "G0 → G3, audited endpoints only",
    "chart1.ladder": "G3 ladder pass rates",
    "chart1.monotonic": "Clean RSI-G3 ladder: {seq}, monotonic. Static-G3 inverts deepseek-v4-pro (55%) below qwen3.8-27b (60%).",
    "chart.table": "Show data table",
    "chart.gen": "Generation",
    "chart2.title": "The Goodhart cascade and the zero-seam fix",
    "chart2.dek": "A gate/evaluator mismatch is a fitness gradient. Selection found it, spread it, and the coupled gate closed it.",
    "chart2.seam": "Non-code tasks whose reference carries `<answer>` tags",
    "chart2.seamNote":
      "In exp_v2 the evaluator stripped `<answer>` tags but the old gate did not, so tag-requiring verifiers scored every model 0 and looked maximally discriminative. exp_v3 runs verify(extract_candidate(wrap(ref))) and stays at 0/6 (0/8 overall).",
    "chart2.latency": "Frontier latency, G0 vs. evolved suite (mean seconds per task)",
    "chart2.latencyNote":
      "Means recomputed from frontier_eval.json and the selected-task eval logs. exp_v3 Codex is in-loop; against exp_v1's tool-free G0 baseline (13.85s) its G2 mean (48.03s) is 3.5×.",
    "chart2.g0": "G0 seeds",
    "chart2.final": "Evolved suite",
    "chart2.unrun": "not run",
    "laws.kicker": "Four laws of fair benchmark RSI",

    "method.kicker": "03 — Method",
    "method.title": "A dual-loop engine with a gate that cannot be gamed by drift",
    "method.dek":
      "The inner loop co-evolves task, reference solver, verifier and decoys. The outer loop rewrites the playbook from telemetry. Between them sits a 7-stage gate that runs the reference through the exact extraction path used at evaluation time.",
    "method.inner": "Inner loop · co-evolution",
    "method.inner.1": "Evolver mutates a parent with a playbook operator: task + reference solver + verifier + ≥2 decoys",
    "method.inner.2": "Candidate must clear the 7-stage gate (repair budget on failure)",
    "method.inner.3": "Feedback ladder: weak vs. strong tiers, deterministic verify()",
    "method.inner.4": "Fitness = 0.45·D + 0.30·S + 0.15·fidelity + 0.10·novelty → select G(t)",
    "method.gate": "7-stage harness-coupled gate",
    "method.gate.1": "Schema validation",
    "method.gate.2": "Static AST safety",
    "method.gate.3": "verify(extract_candidate(wrap(ref)))",
    "method.gate.4": "Solver stdout reproduces reference",
    "method.gate.5": "Rejects trivial strings",
    "method.gate.6": "Rejects every decoy",
    "method.gate.7": "Rejects the parent's reference",
    "method.outer": "Outer loop · Meta-Evolver",
    "method.outer.1": "Reads per-operator yield, saturation and failure traces",
    "method.outer.2": "Reweights winners, prunes dead operators, invents replacements",
    "method.outer.3": "Rewrites guardrails → playbook G(t+1) and a human-readable meta_diff",
    "method.heldout": "Held-out, tool-free cross-family evaluation and per-task audits close the loop.",
    "method.harbor.title": "Why Harbor makes zero-seam coupling native",
    "method.harbor.body":
      "In Harbor every task is a directory, and one tests/test.sh is the only scorer. The gate runs it on the oracle and the decoys; the evaluator runs the same script on each agent. With no second code path, there is no seam for selection to exploit.",
    "method.harbor.contract": "Reward contract: reward.json is numeric only; diagnostics go to diagnostics.json.",
    "method.arms": "Five ablation arms",
    "method.arms.body": "rsi · static · naive (uncoupled gate + shadow gate → Goodhart cascade rate) · perturbation · best_of_n",

    "maintain.kicker": "04 — Maintain & contribute",
    "maintain.title": "Publish a result with a one-file PR",
    "maintain.dek":
      "The tracker, KPIs and filters all read website/src/data/benchmarks.json. Collaborators never edit numbers by hand: run the vertical, then let sync_run.py write the row from your summary.json.",
    "maintain.step1": "Run your vertical",
    "maintain.step1.body": "Follow BENCHMARK_REPORT_TEMPLATE.md. Each arm writes summary.json, g*_eval.json and, with a held-out panel, g3_held_out.json.",
    "maintain.step2": "Sync and open the PR",
    "maintain.step2.body": "sync_run.py validates the files, recomputes the headline metrics and writes atomically. Use --dry-run to preview the diff.",
    "maintain.lifecycle": "Row lifecycle",
    "maintain.lifecycle.body": "queued → pilot_ready (seeds pass the coupled gate) → verified (sync_run.py publishes a run). A row is never promoted by hand-typed numbers.",
    "maintain.schema": "What sync_run.py writes",
    "maintain.copy": "Copy",
    "maintain.copied": "Copied",

    "footer.updated": "Data updated {date}",
    "footer.cite": "Cite",
    "footer.built": "Static site · Vite + React · no tracking",
  },
  zh: {
    "nav.tracker": "进度表",
    "nav.proof": "证据",
    "nav.method": "方法",
    "nav.maintain": "维护",
    "nav.github": "GitHub",
    "nav.blog": "博客",
    "nav.lang": "切换语言",

    "hero.eyebrow": "自演化基准 · 双环 RSI",
    "hero.title.a": "尺子",
    "hero.title.b": "得先变强。",
    "hero.dek":
      "静态基准几个月就会饱和。RSI-Bench 在内环里同时演化题目和确定性验证器，在外环里改写自己的演化策略，并让每个候选通过 7 段与评测 harness 耦合的门控。尺子变难了，也依然公平。",
    "hero.cta.tracker": "打开进度表",
    "hero.cta.blog": "阅读实验长文",
    "hero.honesty": "站上每个数字都读自真实运行产物。排队中的基准刻意显示 —。",

    "kpi.completed": "已完成题集",
    "kpi.completed.sub": "已验证赛道，来自 {runs} 次运行（exp_v1 → exp_v3）",
    "kpi.tracked": "跟踪中的基准",
    "kpi.tracked.sub": "覆盖 {domains} 个领域 · {verified} 已验证 · {pilot} 试点 · {queued} 排队",
    "kpi.slope": "最佳干净区分斜率",
    "kpi.slope.sub": "{run}：G0 {g0} → {final}；exp_v1 Meta-RSI {v1}，Static +0.150",
    "kpi.seam": "零缝隙门控通过率",
    "kpi.seam.sub": "{run} · `<answer>` 缝隙在 {peakRun} 达 {peak} → {zero}",

    "tracker.kicker": "01 — 基准演化进度表",
    "tracker.title": "每个方向走到了哪一步",
    "tracker.dek":
      "每行一个基准，全部由一个 JSON 文件驱动。已验证的行展示真实运行中 G0 → 演化后的饱和度、区分斜率和门控通过率；试点与排队的行在同步运行结果之前保持为空。",
    "tracker.domain": "领域",
    "tracker.all": "全部",
    "tracker.status": "状态",
    "tracker.search": "搜索基准、模型、验证器…",
    "tracker.results": "显示 {n} / {total} 个基准",
    "tracker.empty": "没有符合筛选条件的基准。",
    "tracker.reset": "重置筛选",
    "col.benchmark": "基准",
    "col.domain": "领域",
    "col.status": "状态",
    "col.saturation": "饱和度 G0 → 演化后",
    "col.slope": "斜率提升",
    "col.gate": "门控通过率",
    "col.latency": "强档延迟",
    "sort.by": "按{col}排序",
    "status.verified": "已验证",
    "status.pilot_ready": "试点就绪",
    "status.queued": "Portfolio B · 排队",
    "filter.verified": "已验证结果",
    "filter.pilot_ready": "试点就绪",
    "filter.queued": "Portfolio B 排队",
    "harbor.native": "Harbor 原生",
    "harbor.adapter": "Harbor 适配",
    "harbor.v1": "v1 流水线",
    "row.expand": "展开 {name} 详情",
    "row.collapse": "收起 {name} 详情",
    "row.pilot": "门控 {passed}/{seeds} 种子",
    "row.awaiting": "等待运行",
    "detail.models": "评测模型",
    "detail.evolver": "Evolver",
    "detail.weak": "弱档",
    "detail.strong": "强档",
    "detail.heldout": "Held-out",
    "detail.verifier": "验证器",
    "detail.goodhart": "反 Goodhart 状态",
    "detail.note": "备注",
    "detail.upstream": "上游",
    "detail.runs": "分实验结果",
    "detail.run": "运行",
    "detail.sat": "饱和度",
    "detail.slope": "斜率",
    "detail.gate": "门控",
    "detail.ladder": "梯子通过率 G0 → 最终",
    "detail.ho": "Held-out 通过",
    "detail.source": "来源",
    "detail.pilotcheck": "试点门控检查",
    "detail.nometrics": "暂无指标。在 `sync_run.py` 发布真实运行之前，此行显示 —。",
    "detail.latencyRole.held_out": "held-out",
    "detail.latencyRole.in_loop_strong": "环内强档",
    "goodhart.zero_seam": "零缝隙（已验证）",
    "goodhart.coupled_gate": "耦合门控（试点）",
    "goodhart.planned": "计划中",

    "proof.kicker": "02 — 实证",
    "proof.title": "四次运行实际说明了什么",
    "proof.dek": "两张图撑起论点：外环 Meta-RSI 比冻结提示更能拉开模型差距；评测 harness 的缝隙会被选择放大，直到门控与真实评测器耦合。",
    "chart1.title": "Meta-RSI 对 Static，exp_v1 G0 → G3",
    "chart1.dek": "同样 20 个种子、同样的初始 playbook、同样 120 个候选槽位，只差外环 Meta-Evolver。",
    "chart1.raw": "原始",
    "chart1.clean": "干净（去干扰）",
    "chart1.slope": "区分斜率（强档 − 弱档）",
    "chart1.sat": "饱和度（所有模型都做对的题目占比）",
    "chart1.cleanNote":
      "干净值去掉了 G3 审计发现的沙箱 `_attr` 假阴性（RSI-G3 7 个，Static-G3 0 个）。G1–G2 没有重新审计，所以干净模式只用虚线连接 G0 和 G3。",
    "chart1.rawNote": "原始值即 runner 记录值。RSI-G3 原始值包含 7 个沙箱假阴性。",
    "chart1.rawGhost": "原始（参照）",
    "chart1.endpoints": "G0 → G3，仅审计端点",
    "chart1.ladder": "G3 梯子通过率",
    "chart1.monotonic": "干净的 RSI-G3 梯子：{seq}，单调。Static-G3 把 deepseek-v4-pro（55%）排到 qwen3.8-27b（60%）之下。",
    "chart.table": "查看数据表",
    "chart.gen": "代",
    "chart2.title": "Goodhart 级联与零缝隙修复",
    "chart2.dek": "门控和评测器之间的不一致本身就是一个适应度梯度。选择找到它、放大它，耦合门控把它关掉。",
    "chart2.seam": "参考答案带 `<answer>` 标签的非 code 任务",
    "chart2.seamNote":
      "exp_v2 中评测器会剥掉 `<answer>` 标签，旧门控不会，于是要求标签的验证器给所有模型打 0 分，看起来区分度最高。exp_v3 执行 verify(extract_candidate(wrap(ref)))，保持 0/6（整体 0/8）。",
    "chart2.latency": "前沿模型延迟：G0 对演化后题集（每题平均秒数）",
    "chart2.latencyNote":
      "均值由 frontier_eval.json 和入选任务的评测日志重新计算。exp_v3 的 Codex 在环内；若以 exp_v1 无工具 G0 基线（13.85s）为分母，其 G2 均值（48.03s）为 3.5×。",
    "chart2.g0": "G0 种子",
    "chart2.final": "演化后题集",
    "chart2.unrun": "未运行",
    "laws.kicker": "公平基准 RSI 的四条定律",

    "method.kicker": "03 — 方法",
    "method.title": "双环引擎，加一道不会被漂移钻空子的门控",
    "method.dek":
      "内环同时演化题目、参考求解器、验证器和诱饵答案；外环根据遥测改写 playbook。两者之间是 7 段门控：参考答案要走一遍评测时完全相同的抽取路径。",
    "method.inner": "内环 · 协同演化",
    "method.inner.1": "Evolver 用 playbook 算子变异父题：题目 + 参考求解器 + 验证器 + ≥2 个诱饵",
    "method.inner.2": "候选必须通过 7 段门控（失败时有修复预算）",
    "method.inner.3": "反馈梯子：弱档对强档，确定性 verify()",
    "method.inner.4": "适应度 = 0.45·D + 0.30·S + 0.15·忠实度 + 0.10·新颖度 → 选出 G(t)",
    "method.gate": "7 段 harness 耦合门控",
    "method.gate.1": "Schema 校验",
    "method.gate.2": "静态 AST 安全检查",
    "method.gate.3": "verify(extract_candidate(wrap(ref)))",
    "method.gate.4": "求解器 stdout 复现参考答案",
    "method.gate.5": "拒绝平凡字符串",
    "method.gate.6": "拒绝所有诱饵",
    "method.gate.7": "拒绝父代参考答案",
    "method.outer": "外环 · Meta-Evolver",
    "method.outer.1": "读取每个算子的通过率、饱和度和失败轨迹",
    "method.outer.2": "加权有效算子、剪掉无效算子、发明替代算子",
    "method.outer.3": "改写护栏 → playbook G(t+1)，并输出可读的 meta_diff",
    "method.heldout": "无工具的跨家族 held-out 评测和逐题审计为整个环收尾。",
    "method.harbor.title": "为什么 Harbor 天然做到零缝隙耦合",
    "method.harbor.body":
      "在 Harbor 里每道题是一个目录，唯一的打分器是 tests/test.sh。门控用它跑 oracle 和诱饵，评测器用同一个脚本跑每个 agent。不存在第二条代码路径，选择压力就没有缝隙可钻。",
    "method.harbor.contract": "奖励约定：reward.json 只放数值；诊断信息写到 diagnostics.json。",
    "method.arms": "五个消融臂",
    "method.arms.body": "rsi · static · naive（非耦合门控 + 影子门控 → Goodhart 级联率）· perturbation · best_of_n",

    "maintain.kicker": "04 — 维护与贡献",
    "maintain.title": "一个文件的 PR 就能发布结果",
    "maintain.dek":
      "进度表、KPI 和筛选全部读取 website/src/data/benchmarks.json。协作者从不手改数字：跑完自己的方向，再让 sync_run.py 根据 summary.json 写入这一行。",
    "maintain.step1": "跑你的方向",
    "maintain.step1.body": "按 BENCHMARK_REPORT_TEMPLATE.md 执行。每个臂会写出 summary.json、g*_eval.json，有 held-out 时还有 g3_held_out.json。",
    "maintain.step2": "同步并提 PR",
    "maintain.step2.body": "sync_run.py 校验文件、重算首行指标并原子写入。用 --dry-run 预览 diff。",
    "maintain.lifecycle": "行的生命周期",
    "maintain.lifecycle.body": "queued → pilot_ready（种子通过耦合门控）→ verified（sync_run.py 发布一次运行）。任何一行都不会靠手敲数字升级。",
    "maintain.schema": "sync_run.py 写入的内容",
    "maintain.copy": "复制",
    "maintain.copied": "已复制",

    "footer.updated": "数据更新于 {date}",
    "footer.cite": "引用",
    "footer.built": "静态站点 · Vite + React · 无追踪",
  },
} as const;

export type StringKey = keyof (typeof STRINGS)["en"];

interface LangCtx {
  lang: Lang;
  setLang: (l: Lang) => void;
  t: (key: StringKey, vars?: Record<string, string | number>) => string;
  l: (v: Localized) => string;
}

const Ctx = createContext<LangCtx | null>(null);

function initialLang(): Lang {
  const q = new URLSearchParams(window.location.search).get("lang");
  if (q === "en" || q === "zh") return q;
  const saved = window.localStorage.getItem("rsi-bench-lang");
  if (saved === "en" || saved === "zh") return saved;
  return navigator.language?.toLowerCase().startsWith("zh") ? "zh" : "en";
}

export function LangProvider({ children }: { children: ReactNode }) {
  const [lang, setLangState] = useState<Lang>(initialLang);

  useEffect(() => {
    document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";
    window.localStorage.setItem("rsi-bench-lang", lang);
  }, [lang]);

  const setLang = useCallback((l: Lang) => setLangState(l), []);
  const value = useMemo<LangCtx>(
    () => ({
      lang,
      setLang,
      t: (key, vars) => {
        let s: string = STRINGS[lang][key] ?? STRINGS.en[key];
        if (vars) for (const [k, v] of Object.entries(vars)) s = s.replaceAll(`{${k}}`, String(v));
        return s;
      },
      l: (v) => v[lang] ?? v.en,
    }),
    [lang, setLang],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useLang(): LangCtx {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useLang must be used inside <LangProvider>");
  return ctx;
}
