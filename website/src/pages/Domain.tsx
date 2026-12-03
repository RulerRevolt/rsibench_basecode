import { useEffect, useRef, type CSSProperties } from "react";
import { useLang } from "../i18n";
import type { Benchmark } from "../data/types";
import { CodeBlock } from "../components/CodeBlock";
import { Emblem } from "../components/Emblem";
import { GoodhartChart } from "../components/GoodhartChart";
import { ArrowLeft, ArrowRight } from "../components/Icons";
import { Rich } from "../components/Rich";
import { SectionHead } from "../components/Section";
import { StatusPill } from "../components/StatusPill";
import { RunsTable } from "../components/Tracker";
import { TrajectoryChart } from "../components/TrajectoryChart";
import { experiments, fixed, pct, registry, runById, secs, shortModel, signed } from "../lib/data";
import { DOMAINS, domainBySlug, domainStats, harborMix, type DomainView } from "../lib/domains";
import { href } from "../lib/router";
import { NotFound } from "./NotFound";

export function DomainPage({ slug }: { slug: string }) {
  const { t, l } = useLang();
  const d = domainBySlug(slug);

  useEffect(() => {
    document.title = d ? `${l(d.meta.title)} · RSI-Bench` : "404 · RSI-Bench";
  }, [d, l]);

  if (!d) return <NotFound />;

  const style = { "--accent": d.meta.accent, "--wash": d.meta.wash } as CSSProperties;
  const hasCoreEvidence = d.benches.some((b) => b.runs.some((r) => experiments.runs.some((e) => e.id === r.run_id)));
  const unrun = d.benches.filter((b) => b.status !== "verified");

  return (
    <div className="domain-page" style={style}>
      <DomainBar current={d} />
      <DomainHeader d={d} />
      <Highlights d={d} />

      <section className="block tight" aria-labelledby="dp-list">
        <div className="wrap">
          <SectionHead id="dp-list" kicker={t("dp.list.kicker")} title={t("dp.list.title")} />
          <div className="bench-list">
            {d.benches.map((b) => (
              <BenchmarkCard key={b.id} b={b} openRunbook={b.id === unrun[0]?.id} />
            ))}
          </div>
        </div>
      </section>

      {hasCoreEvidence && <CoreEvidence />}
      {unrun.length > 0 && <RunDirection />}

      <SiblingNav d={d} />
    </div>
  );
}

// --------------------------------------------------------------------- chrome

function DomainBar({ current }: { current: DomainView }) {
  const { t, l } = useLang();
  const strip = useRef<HTMLElement>(null);

  // Keep the current direction visible in the horizontally scrolling switcher.
  useEffect(() => {
    const el = strip.current?.querySelector<HTMLElement>("[aria-current='page']");
    if (strip.current && el) strip.current.scrollLeft = el.offsetLeft - (strip.current.clientWidth - el.offsetWidth) / 2;
  }, [current.id]);

  return (
    <div className="dp-bar">
      <div className="wrap dp-bar-inner">
        <a className="dp-back" href={href.domains}>
          <ArrowLeft />
          {t("dp.back")}
        </a>
        <nav className="dp-siblings" aria-label={t("dp.switch")} ref={strip}>
          {DOMAINS.map((x) => (
            <a
              key={x.id}
              href={href.domain(x.meta.slug)}
              aria-current={x.id === current.id ? "page" : undefined}
              style={{ "--accent": x.meta.accent } as CSSProperties}
            >
              <i aria-hidden="true" />
              {l(x.meta.title)}
            </a>
          ))}
        </nav>
      </div>
    </div>
  );
}

function DomainHeader({ d }: { d: DomainView }) {
  const { t, l } = useLang();
  const mix = harborMix(d);
  return (
    <header className="dp-hero">
      <div className="dp-hero-glow" aria-hidden="true" />
      <div className="wrap dp-hero-grid">
        <div className="dp-hero-main">
          <div className="dp-emblem">
            <Emblem meta={d.meta} size={64} />
          </div>
          <p className="kicker">{t("dp.direction", { i: d.index + 1, n: DOMAINS.length })}</p>
          <h1>{l(d.meta.title)}</h1>
          <p className="dp-tagline">{l(d.meta.tagline)}</p>
          <div className="dp-pills">
            <StatusPill status={d.status} variant="domain" />
          </div>
          <p className="dp-thesis">{l(d.meta.thesis)}</p>
        </div>
        <aside className="dp-facts">
          <dl>
            <div>
              <dt>{t("dp.verifier")}</dt>
              <dd>{l(d.meta.verifier)}</dd>
            </div>
            <div>
              <dt>{t("dp.harbor")}</dt>
              <dd>
                {l(d.meta.harbor)}
                <span className="sub">{t("dp.harborMix", mix)}</span>
              </dd>
            </div>
            <div>
              <dt>{t("dp.benchmarks")}</dt>
              <dd>
                <span className="big">{d.benches.length}</span>
                <span className="sub">
                  {t("dp.mix", { verified: d.counts.verified, pilot: d.counts.pilot_ready, queued: d.counts.queued })}
                </span>
              </dd>
            </div>
            <div>
              <dt>{t("dp.updated")}</dt>
              <dd className="mono">{registry.updated}</dd>
            </div>
          </dl>
        </aside>
      </div>
    </header>
  );
}

function Highlights({ d }: { d: DomainView }) {
  const { t, l } = useLang();
  const s = domainStats(d);
  const items: { value: string; label: string; sub: string }[] = [];

  if (s.verified > 0) {
    items.push(
      { value: String(s.verified), label: t("dp.hl.tracks"), sub: t("dp.hl.tracks.sub", { runs: s.runIds.join(", ") }) },
      { value: `${pct(s.satG0)} → ${pct(s.satFinalMax)}`, label: t("dp.hl.sat"), sub: t("dp.hl.sat.sub") },
      { value: signed(s.slopeMean), label: t("dp.hl.slope"), sub: t("dp.hl.slope.sub") },
      { value: `${s.gatePasses}/${s.gateCandidates}`, label: t("dp.hl.gate"), sub: t("dp.hl.gate.sub") },
    );
    if (s.peakLatency?.ratio != null)
      items.push({
        value: `${s.peakLatency.ratio.toFixed(1)}×`,
        label: t("dp.hl.lat"),
        sub: t("dp.hl.lat.sub", { model: shortModel(s.peakLatency.model), role: t(`detail.latencyRole.${s.peakLatency.role}`) }),
      });
  } else if (s.pilotSeeds > 0) {
    items.push({ value: `${s.pilotPassed}/${s.pilotSeeds}`, label: t("dp.hl.seeds"), sub: t("dp.hl.seeds.sub", { backend: s.pilotBackend ?? "—" }) });
    if (s.pilotStages) items.push({ value: s.pilotStages, label: t("dp.hl.stages"), sub: t("dp.hl.stages.sub") });
  }
  if (d.counts.queued > 0) items.push({ value: String(d.counts.queued), label: t("dp.hl.queued"), sub: t("dp.hl.queued.sub") });
  if (s.verified === 0) items.push({ value: l(d.meta.contract), label: t("dp.hl.contract"), sub: l(d.meta.verifier) });

  return (
    <div className="wrap">
      <ul className={`dp-highlights n${Math.min(items.length, 5)}`}>
        {items.map((it, i) => (
          <li key={it.label} data-reveal style={{ transitionDelay: `${i * 60}ms` }}>
            <span className={`hl-value${it.value.length > 12 ? " text" : ""}`}>{it.value}</span>
            <span className="hl-label">{it.label}</span>
            <span className="hl-sub">{it.sub}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

// ------------------------------------------------------------------ benchmark

function BenchmarkCard({ b, openRunbook }: { b: Benchmark; openRunbook: boolean }) {
  const { t, l } = useLang();
  const headline = b.runs.find((r) => r.run_id === b.metrics?.run_id) ?? b.runs[b.runs.length - 1];
  const exp = headline ? runById(headline.run_id) : undefined;
  const heldOut = headline?.held_out?.models.map((m) => m.model) ?? exp?.held_out ?? [];
  const adapterNeeded = b.status === "queued" && b.harbor === "adapter";

  return (
    <article className={`bench-card ${b.status}`} id={`bench-${b.id}`} data-reveal>
      <header className="bc-head">
        <div>
          <h3>{b.name}</h3>
          <div className="bc-meta">
            <StatusPill status={b.status} />
            <span className={`badge ${b.harbor}`}>{t(`harbor.${b.harbor}`)}</span>
            {b.upstream.size && <span className="tag">{b.upstream.size}</span>}
            {b.upstream.tag && <span className="tag">{b.upstream.tag}</span>}
          </div>
        </div>
        <span className={`goodhart-state ${b.anti_goodhart.state}`}>{t(`goodhart.${b.anti_goodhart.state}`)}</span>
      </header>

      <MetricRow b={b} />

      <div className="bc-body">
        <div>
          <h4>{t("detail.verifier")}</h4>
          <p>
            <Rich text={l(b.verifier)} />
          </p>
        </div>
        <div>
          <h4>{t("detail.goodhart")}</h4>
          <p>
            <Rich text={l(b.anti_goodhart)} />
          </p>
        </div>
        <div>
          <h4>{t("detail.upstream")}</h4>
          <p>{b.upstream.source}</p>
        </div>
        {headline && (
          <div className="bc-models">
            <h4>{t("dp.models")}</h4>
            <dl>
              {exp && (
                <>
                  <dt>{t("detail.evolver")}</dt>
                  <dd>{exp.evolver}</dd>
                </>
              )}
              <dt>{t("detail.weak")}</dt>
              <dd>{headline.ladder.weak.join(", ") || "—"}</dd>
              <dt>{t("detail.strong")}</dt>
              <dd>{headline.ladder.strong.join(", ") || "—"}</dd>
              <dt>{t("detail.heldout")}</dt>
              <dd>{heldOut.length ? heldOut.join(", ") : "—"}</dd>
            </dl>
          </div>
        )}
        {b.pilot && (
          <div>
            <h4>{t("dp.pilot")}</h4>
            <p className="mono">
              {b.pilot.gate_passed}/{b.pilot.seeds} PASS · {b.pilot.stages} · {b.pilot.backend} · {b.pilot.checked}
            </p>
          </div>
        )}
        <div className="span">
          <h4>{t("detail.note")}</h4>
          <p>
            <Rich text={l(b.note)} />
          </p>
        </div>
      </div>

      {b.runs.length > 0 && (
        <details className="bc-details">
          <summary>
            {t("dp.telemetry")} <span className="count">{b.runs.length}</span>
          </summary>
          <div className="runs-wrap">
            <RunsTable runs={b.runs} />
          </div>
        </details>
      )}
      {b.status !== "verified" && (
        <details className="bc-details" open={openRunbook}>
          <summary>{t("dp.runbook")}</summary>
          {adapterNeeded && <p className="bc-note">{t("dp.adapterNote")}</p>}
          <CodeBlock code={runbook(b)} label={`${t("dp.runbook")}: ${b.name}`} />
        </details>
      )}
    </article>
  );
}

function MetricRow({ b }: { b: Benchmark }) {
  const { t } = useLang();
  const m = b.metrics;
  const lastGen = b.runs.find((r) => r.run_id === m?.run_id)?.generations;

  if (!m) {
    return (
      <div className="metric-row is-empty">
        {[t("detail.sat"), t("col.slope"), t("col.gate"), t("col.latency")].map((label) => (
          <div className="mt" key={label}>
            <span className="mt-label">{label}</span>
            <span className="mt-value">—</span>
          </div>
        ))}
        <p className="metric-none">{t("dp.metrics.none")}</p>
      </div>
    );
  }

  const bar = (v: number | null, cls: string) => (
    <span className={`mt-bar ${cls}`}>
      <i style={{ width: `${Math.max(v && v > 0 ? 3 : 0, Math.min(1, v ?? 0) * 100)}%` }} />
    </span>
  );

  return (
    <div className="metric-row">
      <div className="mt">
        <span className="mt-label">
          {t("detail.sat")} · G0 → G{lastGen ?? "?"}
        </span>
        <span className="mt-value">
          {pct(m.saturation_g0)} <span className="dim">→</span> {pct(m.saturation_final)}
        </span>
        <span className="mt-bars">
          {bar(m.saturation_g0, "base")}
          {bar(m.saturation_final, "rsi")}
        </span>
      </div>
      <div className="mt">
        <span className="mt-label">{t("col.slope")}</span>
        <span className="mt-value">{signed(m.slope_lift)}</span>
        <span className="mt-bars">{bar(m.slope_final, "rsi")}</span>
        <span className="mt-sub">
          {fixed(m.slope_g0)} → {fixed(m.slope_final)}
        </span>
      </div>
      <div className="mt">
        <span className="mt-label">{t("col.gate")}</span>
        <span className="mt-value">
          {m.gate_passes}/{m.gate_candidates}
        </span>
        <span className="mt-bars">{bar(m.gate_yield, "fixed")}</span>
        <span className="mt-sub">{pct(m.gate_yield)}</span>
      </div>
      <div className="mt">
        <span className="mt-label">{t("col.latency")}</span>
        <span className="mt-value">{m.latency?.ratio != null ? `${m.latency.ratio.toFixed(1)}×` : "—"}</span>
        {m.latency && (
          <span className="mt-sub">
            {secs(m.latency.g0_s)} → {secs(m.latency.final_s)} · {shortModel(m.latency.model)}
          </span>
        )}
      </div>
    </div>
  );
}

/** Exact rsi_harbor + sync_run.py commands for a benchmark that has not been run yet. */
function runbook(b: Benchmark): string {
  const dir = b.id.replace(/-/g, "_");
  const builtin = /rsi_harbor\/adapters\/(\w+)\.py/.exec(b.upstream.source)?.[1];
  const net = /terminal-bench/i.test(b.upstream.source) ? " \\\n  --allow-verifier-network" : "";
  const py = ".venv/bin/python -m rsi_harbor";
  const seeds = builtin
    ? `# 1 · Materialize the built-in ${builtin} starter seeds
${py} init-seeds --out runs/${dir}/seeds_g0 --domains ${builtin}`
    : b.harbor === "native"
      ? `# 1 · Import the upstream Harbor tasks as G0 seeds
${py} import-harbor --source /path/to/${b.id}-harbor-tasks \\
  --out runs/${dir}/seeds_g0 --domain ${dir} --limit 30`
      : `# 1 · After registering rsi_harbor/adapters/${dir}.py, materialize its seeds
${py} init-seeds --out runs/${dir}/seeds_g0 --domains ${dir}`;

  return `${seeds}

# 2 · Gate every seed through the 7-stage coupled check
${py} validate --dataset runs/${dir}/seeds_g0 \\
  --backend harbor-cli --env-type docker${net}

# 3 · Evolve G0 → G3 (repeat with --arm static / naive for ablations)
${py} run \\
  --dataset runs/${dir}/seeds_g0 --outdir runs/${dir}/exp_rsi_s42 \\
  --arm rsi --backend harbor-cli --env-type docker --agent codex \\
  --weak-models <WEAK_1> <WEAK_2> --strong-models <STRONG_1> \\
  --held-out-models <HELD_OUT_1> --generations 3 --seed 42 --keep-jobs${net}

# 4 · Publish the row (drop --dry-run to write benchmarks.json)
python3 website/scripts/sync_run.py --id ${b.id} \\
  --summary  runs/${dir}/exp_rsi_s42/summary.json \\
  --held-out runs/${dir}/exp_rsi_s42/g3_held_out.json --dry-run`;
}

// ------------------------------------------------------------------- sections

function CoreEvidence() {
  const { t } = useLang();
  return (
    <section className="block tight" aria-labelledby="dp-evidence">
      <div className="wrap">
        <SectionHead id="dp-evidence" kicker={t("dp.evidence.kicker")} title={t("dp.evidence.title")} dek={t("dp.evidence.dek")} />
        <div className="charts">
          <TrajectoryChart />
          <GoodhartChart />
        </div>
      </div>
    </section>
  );
}

function RunDirection() {
  const { t } = useLang();
  return (
    <section className="block tight" aria-labelledby="dp-run">
      <div className="wrap">
        <div className="run-callout" data-reveal>
          <div>
            <p className="kicker">{t("dp.run.kicker")}</p>
            <h2 id="dp-run">{t("dp.run.title")}</h2>
            <p>{t("dp.run.dek")}</p>
          </div>
          <div className="run-callout-side">
            <div className="life-track">
              <StatusPill status="queued" />
              <span className="arrow">→</span>
              <StatusPill status="pilot_ready" />
              <span className="arrow">→</span>
              <StatusPill status="verified" />
            </div>
            <a className="btn btn-primary" href={href.maintain}>
              {t("qs.guide")}
              <ArrowRight />
            </a>
          </div>
        </div>
      </div>
    </section>
  );
}

function SiblingNav({ d }: { d: DomainView }) {
  const { t, l } = useLang();
  const prev = DOMAINS[(d.index - 1 + DOMAINS.length) % DOMAINS.length];
  const next = DOMAINS[(d.index + 1) % DOMAINS.length];
  return (
    <nav className="wrap sibling-nav" aria-label={t("dp.switch")}>
      <a href={href.domain(prev.meta.slug)} style={{ "--accent": prev.meta.accent } as CSSProperties}>
        <span className="sn-label">
          <ArrowLeft /> {t("dp.prev")}
        </span>
        <span className="sn-title">{l(prev.meta.title)}</span>
      </a>
      <a href={href.domain(next.meta.slug)} className="next" style={{ "--accent": next.meta.accent } as CSSProperties}>
        <span className="sn-label">
          {t("dp.next")} <ArrowRight />
        </span>
        <span className="sn-title">{l(next.meta.title)}</span>
      </a>
    </nav>
  );
}
