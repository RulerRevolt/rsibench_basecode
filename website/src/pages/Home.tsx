import { useState, type CSSProperties } from "react";
import { spell, useLang, type StringKey } from "../i18n";
import { CodeBlock } from "../components/CodeBlock";
import { Emblem } from "../components/Emblem";
import { HeroRings, HeroVisual } from "../components/HeroVisual";
import { ArrowDown, ArrowRight, ArrowUpRight, LoopIcon, ShieldIcon } from "../components/Icons";
import { ImpactStrip } from "../components/Impact";
import { Rich } from "../components/Rich";
import { SectionHead } from "../components/Section";
import { StatusPill } from "../components/StatusPill";
import type { Benchmark } from "../data/types";
import { experiments, fixed, pct, runById, signed } from "../lib/data";
import { DOMAINS, domainStats, type DomainView } from "../lib/domains";
import { BLOG_URL, GITHUB_URL } from "../lib/links";
import { href } from "../lib/router";

export function Home() {
  return (
    <>
      <Hero />
      <Overview />
      <Directions />
      <MethodStrip />
      <CtaBanner />
      <Quickstart />
    </>
  );
}

// ---------------------------------------------------------------- act 1: hero

/** Why the ruler holds: harder, solvable, judged by code. */
const HERO_POINTS: [StringKey, StringKey][] = [
  ["hero.pt1", "hero.pt1.body"],
  ["hero.pt2", "hero.pt2.body"],
  ["hero.pt3", "hero.pt3.body"],
];

function Hero() {
  const { t, lang } = useLang();
  return (
    <section className="hero" aria-labelledby="hero-title">
      <div className="hero-glow" aria-hidden="true" />
      <HeroRings />
      <div className="wrap hero-inner">
        <p className="hero-badge">
          <span className="pulse" aria-hidden="true" />
          {t("hero.badge")}
        </p>
        <h1 id="hero-title" className="hero-title">
          RSI-Bench
        </h1>
        <p className="hero-subtitle">{t("hero.subtitle")}</p>
        <p className="hero-intro">
          {t("hero.intro")} <strong>{t("hero.answer")}</strong>
        </p>
        <ul className="hero-points" aria-label={t("hero.points")}>
          {HERO_POINTS.map(([title, body], i) => (
            <li key={title}>
              <span className="hp-index" aria-hidden="true">
                0{i + 1}
              </span>
              <strong>{t(title)}</strong>
              <span className="hp-body">{t(body)}</span>
            </li>
          ))}
        </ul>
        <div className="hero-ctas">
          <a className="btn btn-primary" href={href.domains}>
            {t("hero.cta.explore")}
            <ArrowDown />
          </a>
          <a className="btn btn-ghost" href={href.leaderboard}>
            {t("hero.cta.leaderboard")}
            <ArrowRight />
          </a>
        </div>
        <div className="hero-links">
          <a href={`${BLOG_URL}?lang=${lang}`} target="_blank" rel="noreferrer">
            {t("hero.cta.blog")}
            <ArrowUpRight />
          </a>
          <span aria-hidden="true">·</span>
          <a href={GITHUB_URL} target="_blank" rel="noreferrer">
            GitHub
            <ArrowUpRight />
          </a>
        </div>
      </div>
      <div className="hero-visual-wrap">
        <HeroVisual />
      </div>
    </section>
  );
}

// ------------------------------------------------------- act 2: a closer look

const ECOSYSTEM = [
  "Harbor",
  "Terminal-Bench 2.0",
  "SWE-bench Pro",
  "BIRD-SQL",
  "τ²-bench",
  "MCPMark",
  "Lean 4",
  "AlgoTune",
  "KernelBench",
  "ARC-AGI-2",
  "Reasoning Gym",
  "Docker · Daytona · Modal",
];

function Overview() {
  const { t } = useLang();
  const v1 = runById("exp_v1");
  const seamRun = experiments.runs.find((r) => r.seams && Math.max(...r.seams.tagged) > 0);
  const zero = [...experiments.runs].reverse().find((r) => r.seams && r.seams.tagged.every((x) => x === 0));

  const pillars = [
    {
      art: <ArtSaturated />,
      kicker: t("p1.kicker"),
      title: t("p1.title"),
      body: t("p1.body"),
      proof: v1 ? t("p1.proof", { run: v1.id, sat: pct(v1.saturation_g0) }) : null,
    },
    {
      art: <ArtSeam />,
      kicker: t("p2.kicker"),
      title: t("p2.title"),
      body: t("p2.body"),
      proof: seamRun?.seams
        ? t("p2.proof", { run: seamRun.id, seq: seamRun.seams.tagged.map((x) => `${x}/${seamRun.seams!.of}`).join(" → ") })
        : null,
    },
    {
      art: <ArtLoops />,
      kicker: t("p3.kicker"),
      title: t("p3.title"),
      body: t("p3.body"),
      proof:
        zero?.seams != null
          ? t("p3.proof", {
              run: zero.id,
              gate: `${zero.gate.passes}/${zero.gate.candidates}`,
              seam: `${Math.max(...zero.seams.tagged)}/${zero.seams.of}`,
            })
          : null,
    },
  ];

  return (
    <section className="block overview" id="overview" aria-labelledby="ov-title">
      <div className="wrap">
        <SectionHead id="ov-title" kicker={t("ov.kicker")} title={t("ov.title")} dek={t("ov.dek")} />

        <div className="pillars">
          {pillars.map((p, i) => (
            <article className="pillar" key={i} data-reveal style={{ transitionDelay: `${i * 90}ms` }}>
              <div className="pillar-art">{p.art}</div>
              <p className="pillar-kicker">
                <span>0{i + 1}</span>
                {p.kicker}
              </p>
              <h3>{p.title}</h3>
              <p className="pillar-body">{p.body}</p>
              {p.proof && (
                <a className="pillar-proof" href={href.evidence}>
                  <span>
                    <Rich text={p.proof} />
                  </span>
                  <ArrowRight />
                </a>
              )}
            </article>
          ))}
        </div>

        <div className="eco" data-reveal>
          <p className="eco-label">{t("eco.label")}</p>
          <ul>
            {ECOSYSTEM.map((name) => (
              <li key={name}>{name}</li>
            ))}
            <li className="eco-judge">{t("eco.judge")}</li>
          </ul>
        </div>

        <div className="impact-block">
          <div className="impact-head" data-reveal>
            <p className="kicker">{t("impact.kicker")}</p>
            <a className="text-link" href={href.evidence}>
              {t("impact.link")}
              <ArrowRight />
            </a>
          </div>
          <ImpactStrip />
        </div>
      </div>
    </section>
  );
}

/** Every model clears every seed: the bars hit the ceiling. */
function ArtSaturated() {
  return (
    <svg viewBox="0 0 160 84" aria-hidden="true">
      <line x1="14" x2="146" y1="16" y2="16" stroke="#E0703F" strokeWidth="1.4" strokeDasharray="3 3" />
      {[0, 1, 2, 3, 4].map((i) => (
        <rect key={i} x={22 + i * 25} y={17} width={16} height={55} rx={3} fill={i % 2 ? "#C9C5BC" : "#B3AFA6"} />
      ))}
      <line x1="14" x2="146" y1="72.5" y2="72.5" stroke="#D9D5CD" />
    </svg>
  );
}

/** exp_v2's seam spreading through non-code tasks, cell for cell. */
function ArtSeam() {
  const s = experiments.runs.find((r) => r.seams && Math.max(...r.seams.tagged) > 0)?.seams;
  if (!s) return null;
  const cols = s.gens.length;
  const colW = 132 / cols;
  return (
    <svg viewBox="0 0 160 84" aria-hidden="true">
      {s.gens.map((g, c) => (
        <g key={g}>
          {Array.from({ length: s.of }, (_, k) => (
            <rect
              key={k}
              x={18 + c * colW + (k % 3) * 11}
              y={12 + Math.floor(k / 3) * 22}
              width={9}
              height={18}
              rx={2}
              fill={k < s.tagged[c] ? "#E0703F" : "#EFECE6"}
              stroke={k < s.tagged[c] ? "none" : "#DDD9D1"}
            />
          ))}
          <text x={18 + c * colW + 15} y={72} textAnchor="middle" className="art-label">
            G{g}
          </text>
        </g>
      ))}
    </svg>
  );
}

/** Inner loop, coupled gate, outer loop. */
function ArtLoops() {
  return (
    <svg viewBox="0 0 160 84" aria-hidden="true" fill="none" strokeLinecap="round">
      <circle cx="46" cy="42" r="24" stroke="#355C9E" strokeWidth="1.6" />
      <circle cx="114" cy="42" r="24" stroke="#B5492A" strokeWidth="1.6" strokeDasharray="4 3" />
      <path d="M46 18l4-3M46 18l4 3" stroke="#355C9E" strokeWidth="1.6" />
      <path d="M114 66l-4-3M114 66l-4 3" stroke="#B5492A" strokeWidth="1.6" />
      <rect x="73" y="14" width="14" height="56" rx="4" fill="#FFFFFF" stroke="#16704C" strokeWidth="1.6" />
      {[0, 1, 2, 3, 4, 5, 6].map((i) => (
        <line key={i} x1="77" x2="83" y1={20 + i * 7.4} y2={20 + i * 7.4} stroke="#16704C" strokeWidth="1.6" />
      ))}
    </svg>
  );
}

// ------------------------------------------------------ act 3: the directions

function Directions() {
  const { t, lang } = useLang();
  // Evaluated directions alternate sides so the two big cards zig-zag down the grid.
  const featured = DOMAINS.filter((d) => d.tier === "evaluated").map((d) => d.id);
  return (
    <section className="block directions" id="domains" aria-labelledby="dir-title">
      <div className="wrap">
        <SectionHead id="dir-title" kicker={t("dir.kicker")} title={t("dir.title", { n: spell(DOMAINS.length, lang) })} dek={t("dir.dek")} />
        <div className="domain-grid">
          {DOMAINS.map((d, i) => (
            <DomainCard key={d.id} d={d} flip={featured.indexOf(d.id) % 2 === 1} delay={i} />
          ))}
          <div className="dc-cell propose-cell" data-reveal>
            <a className="domain-card propose" href={href.maintain}>
              <span className="propose-plus" aria-hidden="true">
                +
              </span>
              <div className="propose-text">
                <h3>{t("dir.propose.title")}</h3>
                <p className="dc-why">{t("dir.propose.body")}</p>
              </div>
              <span className="dc-cta">
                {t("dir.propose.cta")}
                <ArrowRight />
              </span>
            </a>
          </div>
        </div>
      </div>
    </section>
  );
}

const lastGen = (b: Benchmark | undefined) => b?.runs.find((r) => r.run_id === b.metrics?.run_id)?.generations ?? "";

const shortName = (name: string) => name.replace(/\s*\([^)]*\)\s*$/, "");

function DomainCard({ d, flip, delay }: { d: DomainView; flip: boolean; delay: number }) {
  const { t, l } = useLang();
  const featured = d.tier === "evaluated";
  const style = { "--accent": d.meta.accent, "--wash": d.meta.wash } as CSSProperties;
  const s = domainStats(d);
  const highlights = [
    { value: `${pct(s.satG0)} → ${pct(s.satFinalMax)}`, label: t("dir.hl.sat") },
    { value: signed(s.slopeMean), label: t("dir.hl.slope") },
    { value: `${s.gatePasses}/${s.gateCandidates}`, label: t("dir.hl.gate") },
  ];

  return (
    <div
      className={`dc-cell${featured ? " featured" : ""}${flip ? " flip" : ""}`}
      data-reveal
      style={{ transitionDelay: `${(delay % 3) * 70}ms` }}
    >
      <a className={`domain-card ${featured ? "featured" : "muted"}`} href={href.domain(d.meta.slug)} style={style}>
        <div className="dc-main">
          <div className="dc-top">
            <span className="dc-emblem">
              <Emblem meta={d.meta} size={featured ? 52 : 40} />
            </span>
            <StatusPill tier={d.tier} />
          </div>
          <p className="dc-index">
            {String(d.index + 1).padStart(2, "0")} · {d.benches.length === 1 ? t("dir.benchmark") : t("dir.benchmarks", { n: d.benches.length })}
          </p>
          <h3>{l(d.meta.title)}</h3>
          <p className="dc-why">{l(d.meta.why)}</p>
          <ul className="dc-benches">
            {d.benches.map((b) => (
              <li key={b.id}>{shortName(b.name)}</li>
            ))}
          </ul>
          <div className="dc-foot">
            {featured ? (
              <dl className="dc-hl">
                {highlights.map((h) => (
                  <div key={h.label}>
                    <dt>{h.label}</dt>
                    <dd>{h.value}</dd>
                  </div>
                ))}
              </dl>
            ) : (
              <p className="dc-contract">
                <span>{t("dir.hl.verifier")}</span>
                {l(d.meta.contract)}
              </p>
            )}
            <span className="dc-cta">
              {t("dir.explore")}
              <ArrowRight />
            </span>
          </div>
        </div>
        {featured && <TrackPreview d={d} />}
      </a>
    </div>
  );
}

/** Featured card: one row per verified track, G0 → evolved saturation and slope. */
function TrackPreview({ d }: { d: DomainView }) {
  const { t } = useLang();
  const rows = d.benches.filter((b) => b.status === "verified" && b.metrics);
  return (
    <div className="track-preview" aria-hidden="true">
      <div className="tp-head">
        <span />
        <span>{t("detail.sat")} · G0 → G{lastGen(rows[0])}</span>
        <span>{t("detail.slope")}</span>
      </div>
      {rows.map((b) => {
        const m = b.metrics!;
        return (
          <div className="tp-row" key={b.id}>
            <span className="tp-name">{b.name.replace(/^RSI-Bench\s+/, "")}</span>
            <span className="tp-sat">
              <span className="bar">
                <i className="g0" style={{ width: `${(m.saturation_g0 ?? 0) * 100}%` }} />
              </span>
              <span className="bar">
                <i className="fin" style={{ width: `${(m.saturation_final ?? 0) * 100}%` }} />
              </span>
              <em>
                {pct(m.saturation_g0)} → {pct(m.saturation_final)}
              </em>
            </span>
            <span className="tp-slope">
              <span className="bar">
                <i style={{ width: `${Math.max(0, Math.min(1, m.slope_final ?? 0)) * 100}%` }} />
              </span>
              <em>
                {fixed(m.slope_g0)} → {fixed(m.slope_final)}
              </em>
            </span>
          </div>
        );
      })}
      <p className="tp-foot">{[...new Set(rows.map((b) => b.metrics!.run_id))].join(" · ")}</p>
    </div>
  );
}

// ------------------------------------------------------------ act 4: method

function MethodStrip() {
  const { t } = useLang();
  return (
    <section className="block method-strip" aria-labelledby="ms-title">
      <div className="wrap">
        <SectionHead id="ms-title" kicker={t("ms.kicker")} title={t("ms.title")} align="center" />
        <div className="loop-strip" data-reveal>
          <div className="ls-node inner">
            <LoopIcon className="ls-icon" />
            <h3>{t("ms.inner")}</h3>
            <p>{t("ms.inner.body")}</p>
          </div>
          <span className="ls-arrow" aria-hidden="true">
            <ArrowRight />
          </span>
          <div className="ls-node gate">
            <ShieldIcon className="ls-icon" />
            <h3>{t("ms.gate")}</h3>
            <p>{t("ms.gate.body")}</p>
            <div className="gate-ticks" aria-hidden="true">
              {Array.from({ length: 7 }, (_, i) => (
                <i key={i} className={i === 2 ? "key" : undefined} />
              ))}
            </div>
          </div>
          <span className="ls-arrow" aria-hidden="true">
            <ArrowRight />
          </span>
          <div className="ls-node outer">
            <LoopIcon className="ls-icon" />
            <h3>{t("ms.outer")}</h3>
            <p>{t("ms.outer.body")}</p>
          </div>
          <div className="ls-return" aria-hidden="true">
            <span>playbook G(t) → G(t+1)</span>
          </div>
        </div>
        <p className="center-link" data-reveal>
          <a className="text-link" href={href.method}>
            {t("ms.link")}
            <ArrowRight />
          </a>
        </p>
      </div>
    </section>
  );
}

function CtaBanner() {
  const { t } = useLang();
  return (
    <section className="cta-banner" aria-labelledby="cta-title">
      <div className="wrap">
        <div className="cta-card" data-reveal>
          <div>
            <h2 id="cta-title">{t("cta.title")}</h2>
            <p>{t("cta.body")}</p>
          </div>
          <div className="cta-actions">
            <a className="btn btn-light" href={href.leaderboard}>
              {t("cta.leaderboard")}
              <ArrowRight />
            </a>
            <a className="btn btn-outline-light" href={href.maintain}>
              {t("cta.contribute")}
              <ArrowRight />
            </a>
          </div>
        </div>
      </div>
    </section>
  );
}

// ------------------------------------------------------ get started in three

const QS_CODE = [
  `# 1 · Materialize the BIRD-SQL starter seeds, then run the 7-stage gate offline
.venv/bin/python -m rsi_harbor init-seeds \\
  --out runs/bird_sql/seeds_g0 --domains bird_sql
.venv/bin/python -m rsi_harbor validate \\
  --dataset runs/bird_sql/seeds_g0 --backend local`,
  `# 2 · Evolve G0 → G3 in Docker through Harbor
#     (zero-API dry run: drop the backend / model flags and add --mock)
.venv/bin/python -m rsi_harbor run \\
  --dataset runs/bird_sql/seeds_g0 --outdir runs/bird_sql/exp_rsi_s42 \\
  --arm rsi --backend harbor-cli --env-type docker --agent codex \\
  --weak-models <WEAK_1> <WEAK_2> --strong-models <STRONG_1> \\
  --held-out-models <HELD_OUT_1> --generations 3 --seed 42`,
  `# 3 · Recompute the headline and write benchmarks.json atomically
python3 website/scripts/sync_run.py --id bird-sql \\
  --summary  runs/bird_sql/exp_rsi_s42/summary.json \\
  --held-out runs/bird_sql/exp_rsi_s42/g3_held_out.json \\
  --dry-run          # drop --dry-run to write`,
];

function Quickstart() {
  const { t } = useLang();
  const [active, setActive] = useState(0);
  const steps = [
    { title: t("qs.s1"), body: t("qs.s1.body"), cmd: "init-seeds" },
    { title: t("qs.s2"), body: t("qs.s2.body"), cmd: "run" },
    { title: t("qs.s3"), body: t("qs.s3.body"), cmd: "sync_run.py" },
  ];
  return (
    <section className="block quickstart" id="get-started" aria-labelledby="qs-title">
      <div className="wrap qs-grid">
        <div className="qs-left">
          <SectionHead id="qs-title" kicker={t("qs.kicker")} title={t("qs.title")} dek={t("qs.dek")} />
          <ol className="qs-steps" data-reveal>
            {steps.map((s, i) => (
              <li key={s.cmd}>
                <button type="button" aria-pressed={active === i} onClick={() => setActive(i)}>
                  <span className="qs-num">{i + 1}</span>
                  <span className="qs-text">
                    <strong>{s.title}</strong>
                    <small>{s.body}</small>
                  </span>
                  <code className="qs-cmd">{s.cmd}</code>
                </button>
              </li>
            ))}
          </ol>
          <a className="text-link" href={href.maintain}>
            {t("qs.guide")}
            <ArrowRight />
          </a>
        </div>
        <div className="qs-terminal" data-reveal>
          <div className="qs-chrome" aria-hidden="true">
            <i />
            <i />
            <i />
            <span>rsi-bench — {steps[active].cmd}</span>
          </div>
          <CodeBlock code={QS_CODE[active]} label={steps[active].title} tone="dark" />
        </div>
      </div>
    </section>
  );
}
