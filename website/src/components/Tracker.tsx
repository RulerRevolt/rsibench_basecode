import { Fragment, useMemo, useState } from "react";
import { useLang } from "../i18n";
import type { Benchmark, RunRecord, Status } from "../data/types";
import {
  STATUS_ORDER,
  fixed,
  gateYield,
  pct,
  registry,
  runById,
  saturationDrop,
  secs,
  shortModel,
  signed,
  slopeLift,
} from "../lib/data";
import { domainById } from "../lib/domains";
import { href } from "../lib/router";
import { Chevron, SearchIcon, SortIcon, StatusGlyph } from "./Icons";
import { Rich } from "./Rich";
import { useTipHandlers } from "./Tooltip";

type SortKey = "sat" | "slope" | "gate";
type SortState = { key: SortKey; dir: "asc" | "desc" } | null;

const SORTERS: Record<SortKey, (b: Benchmark) => number | null> = {
  sat: saturationDrop,
  slope: slopeLift,
  gate: gateYield,
};

function haystack(b: Benchmark): string {
  const models = b.runs.flatMap((r) => [...r.ladder.weak, ...r.ladder.strong, ...(r.held_out?.models.map((m) => m.model) ?? [])]);
  return [b.name, b.id, b.upstream.source, b.upstream.tag ?? "", b.verifier.en, b.verifier.zh, b.note.en, b.note.zh, ...models]
    .join(" ")
    .toLowerCase();
}

export function Tracker() {
  const { t, l } = useLang();
  const [domain, setDomain] = useState<string>("all");
  const [status, setStatus] = useState<Status | "all">("all");
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<SortState>(null);
  // `?open=rsi-code,bird-sql` deep-links expanded rows.
  const [open, setOpen] = useState<Set<string>>(
    () => new Set((new URLSearchParams(window.location.search).get("open") ?? "").split(",").filter(Boolean)),
  );

  const all = registry.benchmarks;
  const q = query.trim().toLowerCase();
  const matchesQuery = (b: Benchmark) => !q || haystack(b).includes(q);

  const rows = useMemo(() => {
    const filtered = all.filter(
      (b) => (domain === "all" || b.domain === domain) && (status === "all" || b.status === status) && matchesQuery(b),
    );
    const base = [...filtered].sort((a, b) => STATUS_ORDER.indexOf(a.status) - STATUS_ORDER.indexOf(b.status));
    if (!sort) return base;
    const get = SORTERS[sort.key];
    return base.sort((a, b) => {
      const va = get(a);
      const vb = get(b);
      if (va == null && vb == null) return 0;
      if (va == null) return 1;
      if (vb == null) return -1;
      return sort.dir === "asc" ? va - vb : vb - va;
    });
  }, [all, domain, status, q, sort]);

  const domainCount = (id: string) =>
    all.filter((b) => (id === "all" || b.domain === id) && (status === "all" || b.status === status) && matchesQuery(b)).length;
  const statusCount = (s: Status | "all") =>
    all.filter((b) => (domain === "all" || b.domain === domain) && (s === "all" || b.status === s) && matchesQuery(b)).length;

  const toggleSort = (key: SortKey) =>
    setSort((cur) => (!cur || cur.key !== key ? { key, dir: "desc" } : cur.dir === "desc" ? { key, dir: "asc" } : null));
  const ariaSort = (key: SortKey) => (sort?.key === key ? (sort.dir === "asc" ? "ascending" : "descending") : "none");
  const toggleRow = (id: string) =>
    setOpen((cur) => {
      const next = new Set(cur);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const reset = () => {
    setDomain("all");
    setStatus("all");
    setQuery("");
    setSort(null);
  };

  const domainLabel = (id: string) => {
    const d = domainById(id);
    return d ? l(d.meta.title) : id;
  };

  // Plain render helper (not a component) so the button keeps focus across re-sorts.
  const sortHeader = (k: SortKey, label: string) => (
    <th aria-sort={ariaSort(k)} scope="col">
      <button type="button" className="sort" onClick={() => toggleSort(k)} aria-label={t("sort.by", { col: label })}>
        {label}
        <SortIcon dir={sort?.key === k ? sort.dir : null} />
      </button>
    </th>
  );

  return (
    <div className="tracker-root" id="tracker">
        <div className="filters">
          <div className="filter-row stacked">
            <span className="filter-label" id="domain-label">
              {t("tracker.domain")}
            </span>
            <div className="tabs" role="tablist" aria-labelledby="domain-label">
              {["all", ...registry.domains.map((d) => d.id)].map((id) => (
                <button
                  key={id}
                  type="button"
                  role="tab"
                  className="tab"
                  aria-selected={domain === id}
                  onClick={() => setDomain(id)}
                >
                  {id === "all" ? t("tracker.all") : domainLabel(id)}
                  <span className="count">{domainCount(id)}</span>
                </button>
              ))}
            </div>
          </div>
          <div className="filter-row stacked">
            <span className="filter-label">{t("tracker.status")}</span>
            <div className="filter-controls">
            {(["all", ...STATUS_ORDER] as const).map((s) => (
              <button key={s} type="button" className="pill" aria-pressed={status === s} onClick={() => setStatus(s)}>
                {s !== "all" && <StatusGlyph status={s} width={12} height={12} />}
                {s === "all" ? t("tracker.all") : t(`filter.${s}`)}
                <span className="count">{statusCount(s)}</span>
              </button>
            ))}
            <label className="search">
              <span className="sr-only">{t("tracker.search")}</span>
              <SearchIcon />
              <input
                type="search"
                value={query}
                placeholder={t("tracker.search")}
                onChange={(e) => setQuery(e.target.value)}
              />
            </label>
            </div>
          </div>
          <span className="result-count" aria-live="polite">
            {t("tracker.results", { n: rows.length, total: all.length })}
          </span>
        </div>

        <div className="card table-card">
          <div className="table-scroll">
            <table className="tracker">
              <thead>
                <tr>
                  <th scope="col">{t("col.benchmark")}</th>
                  <th scope="col">{t("col.status")}</th>
                  {sortHeader("sat", t("col.saturation"))}
                  {sortHeader("slope", t("col.slope"))}
                  {sortHeader("gate", t("col.gate"))}
                  <th scope="col">{t("col.latency")}</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((b) => (
                  <Fragment key={b.id}>
                    <Row b={b} isOpen={open.has(b.id)} onToggle={() => toggleRow(b.id)} domainLabel={domainLabel(b.domain)} />
                    {open.has(b.id) && (
                      <tr className="detail-row" id={`detail-${b.id}`}>
                        <td colSpan={6}>
                          <Detail b={b} />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
            {rows.length === 0 && (
              <div className="empty">
                <p>{t("tracker.empty")}</p>
                <button type="button" className="pill" onClick={reset}>
                  {t("tracker.reset")}
                </button>
              </div>
            )}
          </div>
        </div>
    </div>
  );
}

// ------------------------------------------------------------------- row

function Row({ b, isOpen, onToggle, domainLabel }: { b: Benchmark; isOpen: boolean; onToggle: () => void; domainLabel: string }) {
  const { t } = useLang();
  const dom = domainById(b.domain);
  const m = b.metrics;
  const tip = useTipHandlers();
  const empty = b.status === "pilot_ready" ? <span className="awaiting">{t("row.awaiting")}</span> : <span className="dash">—</span>;

  return (
    <tr className={`row${isOpen ? " open" : ""}`} onClick={onToggle}>
      <td>
        <div className="bench-cell">
          <button
            type="button"
            className="expander"
            aria-expanded={isOpen}
            aria-controls={`detail-${b.id}`}
            aria-label={t(isOpen ? "row.collapse" : "row.expand", { name: b.name })}
            onClick={(e) => {
              e.stopPropagation();
              onToggle();
            }}
          >
            <Chevron />
          </button>
          <div>
            <div className="bench-name">{b.name}</div>
            <div className="bench-meta">
              <span className={`badge ${b.harbor}`}>{t(`harbor.${b.harbor}`)}</span>
              {b.upstream.size && <span className="tag">{b.upstream.size}</span>}
              {b.upstream.tag && <span className="tag">· {b.upstream.tag}</span>}
            </div>
          </div>
        </div>
      </td>
      <td data-label={t("col.status")}>
        <div className="status-stack">
          <span className={`status ${b.status}`}>
            <StatusGlyph status={b.status} />
            {t(`status.${b.status}`)}
          </span>
          {dom ? (
            <a
              className="domain-cell"
              href={href.domain(dom.meta.slug)}
              onClick={(e) => e.stopPropagation()}
              style={{ "--accent": dom.meta.accent } as React.CSSProperties}
            >
              <i aria-hidden="true" />
              {domainLabel}
            </a>
          ) : (
            <span className="domain-cell">{domainLabel}</span>
          )}
        </div>
      </td>
      <td data-label={t("col.saturation")} className={m ? undefined : "no-data"}>
        {m && m.saturation_g0 != null && m.saturation_final != null ? (
          <div
            className="metric"
            tabIndex={0}
            {...tip(
              <>
                <b>{b.name}</b> · {m.run_id}
                <div className="tt-row">
                  <i className="sw" style={{ background: "var(--d-base)" }} /> G0 {pct(m.saturation_g0)}
                </div>
                <div className="tt-row">
                  <i className="sw" style={{ background: "var(--d-rsi)" }} /> G{lastGen(b)} {pct(m.saturation_final)}
                </div>
              </>,
            )}
          >
            <SatBars g0={m.saturation_g0} final={m.saturation_final} />
            <span className="val">
              {pct(m.saturation_g0)} <span className="dim">→</span> {pct(m.saturation_final)}
            </span>
          </div>
        ) : (
          empty
        )}
      </td>
      <td data-label={t("col.slope")} className={m ? undefined : "no-data"}>
        {m && m.slope_lift != null ? (
          <div
            className="metric"
            tabIndex={0}
            {...tip(
              <>
                <b>{t("detail.slope")}</b> · {m.run_id}
                <div className="tt-row">
                  G0 {fixed(m.slope_g0)} → G{lastGen(b)} {fixed(m.slope_final)}
                </div>
              </>,
            )}
          >
            <SlopeBar g0={m.slope_g0 ?? 0} final={m.slope_final ?? 0} />
            <span className="val">{signed(m.slope_lift)}</span>
          </div>
        ) : (
          <span className="dash">—</span>
        )}
      </td>
      <td data-label={t("col.gate")} className={m || b.pilot ? undefined : "no-data"}>
        {m && m.gate_yield != null ? (
          <div className="metric">
            <GateMeter value={m.gate_yield} />
            <span className="val">
              {m.gate_passes}/{m.gate_candidates} <span className="dim">· {pct(m.gate_yield)}</span>
            </span>
          </div>
        ) : b.pilot ? (
          <span className="pilot-chip">{t("row.pilot", { passed: b.pilot.gate_passed, seeds: b.pilot.seeds })}</span>
        ) : (
          <span className="dash">—</span>
        )}
      </td>
      <td data-label={t("col.latency")} className={m ? undefined : "no-data"}>
        {m?.latency ? (
          <div
            className="metric stack"
            tabIndex={0}
            {...tip(
              <>
                <b>{shortModel(m.latency.model)}</b> · {t(`detail.latencyRole.${m.latency.role}`)}
                <div className="tt-row">
                  G0 {secs(m.latency.g0_s)} → G{lastGen(b)} {secs(m.latency.final_s)}
                </div>
              </>,
            )}
          >
            <span className="val">
              {secs(m.latency.g0_s)} <span className="dim">→</span> {secs(m.latency.final_s)}
            </span>
            <span className="val sub">
              {m.latency.ratio != null ? `${m.latency.ratio.toFixed(1)}×` : "—"} · {shortModel(m.latency.model)}
            </span>
          </div>
        ) : (
          <span className="dash">—</span>
        )}
      </td>
    </tr>
  );
}

const lastGen = (b: Benchmark) => b.runs.find((r) => r.run_id === b.metrics?.run_id)?.generations ?? "";

// --------------------------------------------------------------- mini marks

function SatBars({ g0, final }: { g0: number; final: number }) {
  const W = 60;
  return (
    <svg width={W} height={14} viewBox={`0 0 ${W} 14`} aria-hidden="true">
      <rect x={0} y={1} width={W} height={4} rx={2} fill="var(--rule-soft)" />
      {g0 > 0 && <rect x={0} y={1} width={Math.max(4, g0 * W)} height={4} rx={2} fill="var(--d-base)" />}
      <rect x={0} y={9} width={W} height={4} rx={2} fill="var(--rule-soft)" />
      {final > 0 && <rect x={0} y={9} width={Math.max(4, final * W)} height={4} rx={2} fill="var(--d-rsi)" />}
    </svg>
  );
}

function SlopeBar({ g0, final }: { g0: number; final: number }) {
  const W = 60;
  const x = (v: number) => Math.max(0, Math.min(1, v)) * W;
  return (
    <svg width={W} height={14} viewBox={`0 0 ${W} 14`} aria-hidden="true">
      <rect x={0} y={5} width={W} height={4} rx={2} fill="var(--rule-soft)" />
      {final > 0 && <rect x={0} y={5} width={Math.max(4, x(final))} height={4} rx={2} fill="var(--d-rsi)" />}
      <rect x={Math.min(W - 2, x(g0))} y={1} width={2} height={12} rx={1} fill="var(--ink-3)" />
    </svg>
  );
}

function GateMeter({ value }: { value: number }) {
  const W = 40;
  return (
    <svg width={W} height={6} viewBox={`0 0 ${W} 6`} aria-hidden="true">
      <rect x={0} y={1} width={W} height={4} rx={2} fill="var(--emerald-wash)" />
      {value > 0 && <rect x={0} y={1} width={Math.max(4, value * W)} height={4} rx={2} fill="var(--d-fixed)" />}
    </svg>
  );
}

// ------------------------------------------------------------------ detail

function Detail({ b }: { b: Benchmark }) {
  const { t, l } = useLang();
  const headline = b.runs.find((r) => r.run_id === b.metrics?.run_id) ?? b.runs[b.runs.length - 1];
  const expRun = headline ? runById(headline.run_id) : undefined;
  const heldOut = headline?.held_out?.models.map((m) => m.model) ?? expRun?.held_out ?? [];

  return (
    <div className="detail">
      <div>
        <h4>{t("detail.models")}</h4>
        {headline ? (
          <dl>
            {expRun && (
              <>
                <dt>{t("detail.evolver")}</dt>
                <dd>{expRun.evolver}</dd>
              </>
            )}
            <dt>{t("detail.weak")}</dt>
            <dd>{headline.ladder.weak.join(", ") || "—"}</dd>
            <dt>{t("detail.strong")}</dt>
            <dd>{headline.ladder.strong.join(", ") || "—"}</dd>
            <dt>{t("detail.heldout")}</dt>
            <dd>{heldOut.length ? heldOut.join(", ") : "—"}</dd>
          </dl>
        ) : (
          <p>—</p>
        )}
      </div>
      <div>
        <h4>{t("detail.verifier")}</h4>
        <p>
          <Rich text={l(b.verifier)} />
        </p>
        <h4 style={{ marginTop: 14 }}>{t("detail.upstream")}</h4>
        <p>
          {b.upstream.source}
          {b.upstream.size ? ` · ${b.upstream.size}` : ""}
          {b.upstream.tag ? ` · ${b.upstream.tag}` : ""}
        </p>
      </div>
      <div>
        <h4>{t("detail.goodhart")}</h4>
        <div className={`goodhart-state ${b.anti_goodhart.state}`}>{t(`goodhart.${b.anti_goodhart.state}`)}</div>
        <p>
          <Rich text={l(b.anti_goodhart)} />
        </p>
      </div>

      <div className="span-all">
        <h4>{t("detail.note")}</h4>
        <p>
          <Rich text={l(b.note)} />
        </p>
      </div>

      {b.pilot && (
        <div className="span-all">
          <h4>{t("detail.pilotcheck")}</h4>
          <dl>
            <dt>seeds</dt>
            <dd>
              {b.pilot.gate_passed}/{b.pilot.seeds} PASS
            </dd>
            <dt>stages</dt>
            <dd>{b.pilot.stages}</dd>
            <dt>backend</dt>
            <dd>{b.pilot.backend}</dd>
            <dt>checked</dt>
            <dd>{b.pilot.checked}</dd>
          </dl>
        </div>
      )}

      <div className="span-all">
        <h4>{t("detail.runs")}</h4>
        {b.runs.length ? (
          <div className="runs-wrap">
            <RunsTable runs={b.runs} />
          </div>
        ) : (
          <p>
            <Rich text={t("detail.nometrics")} />
          </p>
        )}
      </div>
    </div>
  );
}

export function RunsTable({ runs }: { runs: RunRecord[] }) {
  const { t, l } = useLang();
  return (
    <table className="runs-table">
      <thead>
        <tr>
          <th>{t("detail.run")}</th>
          <th>{t("detail.sat")}</th>
          <th>{t("detail.slope")}</th>
          <th>{t("detail.gate")}</th>
          <th>{t("detail.ladder")}</th>
          <th>{t("detail.ho")}</th>
          <th>{t("detail.note")}</th>
        </tr>
      </thead>
      <tbody>
        {runs.map((r) => {
          const exp = runById(r.run_id);
          const h = r.headline;
          return (
            <tr key={r.run_id}>
              <td>
                <span className="run-id">{r.run_id}</span>
                {exp && <span className="run-role">{l(exp.role)}</span>}
              </td>
              <td className="mono">
                {pct(h.saturation_g0)} → {pct(h.saturation_final)}
              </td>
              <td className="mono">
                {fixed(h.slope_g0)} → {fixed(h.slope_final)}
              </td>
              <td className="mono">
                {h.gate_passes}/{h.gate_candidates}
              </td>
              <td>
                {(r.ladder_eval?.models ?? []).map((m) => (
                  <div key={m.model} className="mono">
                    {shortModel(m.model)} {pct(m.g0.pass_rate)} → {pct(m.final.pass_rate)}
                  </div>
                ))}
              </td>
              <td>
                {r.held_out ? (
                  r.held_out.models.map((m) => (
                    <div key={m.model} className="mono">
                      {shortModel(m.model)} {m.g0 ? `${m.g0.passed}/${m.g0.evaluated}` : "—"} → {m.final.passed}/{m.final.evaluated}
                      {m.final.errors ? ` (+${m.final.errors} err)` : ""}
                    </div>
                  ))
                ) : (
                  <span className="dash">—</span>
                )}
              </td>
              <td className="caveat">
                {exp ? <Rich text={l(exp.caveat)} /> : null}
                <div className="mono" style={{ marginTop: 4 }}>
                  {t("detail.source")}: {r.source.summary}
                </div>
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
