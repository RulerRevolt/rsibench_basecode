import { Fragment, useMemo, useState } from "react";
import { useLang } from "../i18n";
import type { Benchmark, RunRecord } from "../data/types";
import { STATUS_ORDER, TIERS, fixed, pct, registry, runById, secs, shortModel, tierOf, type Tier } from "../lib/data";
import { DOMAINS, domainById } from "../lib/domains";
import { benchShifts, dropOf, headlineRun, latencyRatio, ppDelta, rate, summarize, type ModelShift } from "../lib/models";
import { href } from "../lib/router";
import { ArrowRight, Chevron, SearchIcon, SortIcon, StatusGlyph } from "./Icons";
import { ModelBars } from "./ModelBars";
import { Rich } from "./Rich";
import { BenchTech } from "./TechMetrics";

type SortKey = "top" | "drop" | "time";
type SortState = { key: SortKey; dir: "asc" | "desc" } | null;

/** The three model-first numbers of a row, from its headline run. */
const rowStory = (b: Benchmark) => summarize(benchShifts(b));

const SORTERS: Record<SortKey, (b: Benchmark) => number | null> = {
  top: (b) => rate(rowStory(b).strongest?.final),
  drop: (b) => {
    const d = rowStory(b).largestDrop;
    return d ? dropOf(d) : null;
  },
  time: (b) => latencyRatio(rowStory(b).strongest),
};

function haystack(b: Benchmark): string {
  const models = b.runs.flatMap((r) => [...r.ladder.weak, ...r.ladder.strong, ...(r.held_out?.models.map((m) => m.model) ?? [])]);
  const names = benchShifts(b).map((s) => s.name);
  return [b.name, b.id, b.upstream.source, b.upstream.tag ?? "", b.verifier.en, b.verifier.zh, b.note.en, b.note.zh, ...models, ...names]
    .join(" ")
    .toLowerCase();
}

export function Tracker() {
  const { t, l } = useLang();
  const [domain, setDomain] = useState<string>("all");
  const [tier, setTier] = useState<Tier | "all">("all");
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
      (b) => (domain === "all" || b.domain === domain) && (tier === "all" || tierOf(b.status) === tier) && matchesQuery(b),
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
  }, [all, domain, tier, q, sort]);

  const domainCount = (id: string) =>
    all.filter((b) => (id === "all" || b.domain === id) && (tier === "all" || tierOf(b.status) === tier) && matchesQuery(b)).length;
  const tierCount = (k: Tier | "all") =>
    all.filter((b) => (domain === "all" || b.domain === domain) && (k === "all" || tierOf(b.status) === k) && matchesQuery(b)).length;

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
    setTier("all");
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
              {["all", ...DOMAINS.map((d) => d.id)].map((id) => (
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
            {(["all", ...TIERS] as const).map((k) => (
              <button key={k} type="button" className={`pill tier-${k}`} aria-pressed={tier === k} onClick={() => setTier(k)}>
                {k !== "all" && <StatusGlyph tier={k} width={12} height={12} />}
                {k === "all" ? t("tracker.all") : t(`tier.${k}`)}
                <span className="count">{tierCount(k)}</span>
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
                  {sortHeader("top", t("col.top"))}
                  {sortHeader("drop", t("col.drop"))}
                  {sortHeader("time", t("col.time"))}
                </tr>
              </thead>
              <tbody>
                {rows.map((b) => (
                  <Fragment key={b.id}>
                    <Row b={b} isOpen={open.has(b.id)} onToggle={() => toggleRow(b.id)} domainLabel={domainLabel(b.domain)} />
                    {open.has(b.id) && (
                      <tr className="detail-row" id={`detail-${b.id}`}>
                        <td colSpan={5}>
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
  const tier = tierOf(b.status);
  // Only evaluated rows carry numbers; the rest stay quiet.
  const story = rowStory(b);
  const top = story.strongest;
  const drop = story.largestDrop && story.largestDrop.key !== top?.key ? story.largestDrop : null;
  const time = latencyRatio(top);
  const empty = <span className="dash">—</span>;

  return (
    <tr className={`row${isOpen ? " open" : ""}${tier === "unrun" ? " muted" : ""}`} onClick={onToggle}>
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
          <span className={`status ${tier}`}>
            <StatusGlyph tier={tier} />
            {t(`tier.${tier}`)}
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
      <td data-label={t("col.top")} className={top ? undefined : "no-data"}>
        {top ? <ShiftCell s={top} /> : empty}
      </td>
      <td data-label={t("col.drop")} className={drop ? undefined : "no-data"}>
        {drop ? <ShiftCell s={drop} delta /> : empty}
      </td>
      <td data-label={t("col.time")} className={time != null ? undefined : "no-data"}>
        {top && time != null ? (
          <div className="metric stack">
            <span className="val">
              {secs(top.g0Lat)} <span className="dim">→</span> {secs(top.finalLat)}
            </span>
            <span className="val sub">
              {time.toFixed(1)}× · {top.name}
            </span>
          </div>
        ) : (
          empty
        )}
      </td>
    </tr>
  );
}

/** One model's G0 → evolved pass rate, as a tiny two-layer bar plus the numbers. */
function ShiftCell({ s, delta = false }: { s: ModelShift; delta?: boolean }) {
  const g0 = rate(s.g0);
  const fin = rate(s.final);
  return (
    <div className="metric stack">
      <span className="shift-line">
        <span className="mini-bar" aria-hidden="true">
          <i className="g0" style={{ width: `${(g0 ?? 0) * 100}%` }} />
          <i className="fin" style={{ width: `${(fin ?? 0) * 100}%` }} />
        </span>
        <span className="val">
          {pct(g0)} <span className="dim">→</span> <b>{pct(fin)}</b>
        </span>
        {delta && <span className="drop-chip">{ppDelta(g0 == null || fin == null ? null : fin - g0)}</span>}
      </span>
      <span className="val sub">{s.name}</span>
    </div>
  );
}

// ------------------------------------------------------------------ detail

function Detail({ b }: { b: Benchmark }) {
  const { t, l } = useLang();
  const dom = domainById(b.domain);
  const headline = headlineRun(b);
  const expRun = headline ? runById(headline.run_id) : undefined;
  const shifts = benchShifts(b);
  const foot = [headline?.run_id, expRun && `${t("detail.evolver")} ${expRun.evolver}`].filter((x): x is string => !!x);

  return (
    <div className="detail">
      {shifts.length > 0 && (
        <div className="span-all">
          <ModelBars shifts={shifts} gen={headline?.generations ?? "?"} foot={foot} />
        </div>
      )}
      {b.metrics && (
        <div className="span-all">
          <h4>{t("tech.dir.title")}</h4>
          <BenchTech b={b} />
        </div>
      )}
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
      <div>
        <h4>{t("detail.note")}</h4>
        <p>
          <Rich text={l(b.note)} />
        </p>
      </div>

      {b.runs.length > 0 ? (
        <div className="span-all">
          <h4>{t("tech.runs")}</h4>
          <div className="runs-wrap">
            <RunsTable runs={b.runs} />
          </div>
        </div>
      ) : (
        dom && (
          <div className="span-all">
            <a className="text-link" href={href.domain(dom.meta.slug)}>
              {t("detail.runlink")}
              <ArrowRight />
            </a>
          </div>
        )
      )}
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
