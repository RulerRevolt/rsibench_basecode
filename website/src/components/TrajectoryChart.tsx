import { useState } from "react";
import { useLang } from "../i18n";
import { experiments, fixed, pct } from "../lib/data";
import { scale, separate, useWidth } from "../lib/chart";
import type { SeriesValues } from "../data/types";
import { Rich } from "./Rich";
import { useTipHandlers } from "./Tooltip";

type Mode = "raw" | "clean";
type Metric = "slope" | "saturation";

const SERIES = [
  { key: "rsi", label: "RSI (Meta-Evolver)", short: "RSI", color: "var(--d-rsi)" },
  { key: "static", label: "Static (frozen G0)", short: "Static", color: "var(--d-static)" },
] as const;

const H = 248;
const M = { top: 14, right: 104, bottom: 30, left: 44 };

export function TrajectoryChart() {
  const { t } = useLang();
  // `?metrics=clean` deep-links the de-confounded view.
  const [mode, setMode] = useState<Mode>(() =>
    new URLSearchParams(window.location.search).get("metrics") === "clean" ? "clean" : "raw",
  );
  const traj = experiments.exp_v1_trajectory;

  return (
    <article className="card chart-card" aria-labelledby="chart1-title">
      <div className="chart-head">
        <div>
          <h3 id="chart1-title">{t("chart1.title")}</h3>
          <p>{t("chart1.dek")}</p>
        </div>
        <div className="segmented" role="group" aria-label="Raw or clean metrics">
          <button type="button" aria-pressed={mode === "raw"} onClick={() => setMode("raw")}>
            {t("chart1.raw")}
          </button>
          <button type="button" aria-pressed={mode === "clean"} onClick={() => setMode("clean")}>
            {t("chart1.clean")}
          </button>
        </div>
      </div>

      <div className="legend">
        {SERIES.map((s) => (
          <span key={s.key}>
            <i className="key-line" style={{ background: s.color }} />
            {s.label}
          </span>
        ))}
        {mode === "clean" && (
          <>
            <span>
              <i className="key-line" style={{ background: "var(--rule)" }} />
              {t("chart1.rawGhost")}
            </span>
            <span>
              <i className="key-dotted" />
              {t("chart1.endpoints")}
            </span>
          </>
        )}
      </div>

      <div className="multiples">
        <Panel metric="slope" title={t("chart1.slope")} mode={mode} domain={[0, 0.4]} ticks={[0, 0.1, 0.2, 0.3, 0.4]} fmt={(v) => v.toFixed(1)} />
        <Panel metric="saturation" title={t("chart1.sat")} mode={mode} domain={[0, 1]} ticks={[0, 0.25, 0.5, 0.75, 1]} fmt={(v) => pct(v)} />
      </div>

      <p className="chart-note">
        <Rich text={t(mode === "clean" ? "chart1.cleanNote" : "chart1.rawNote")} />
      </p>

      <LadderStrip />

      <details className="data-table">
        <summary>{t("chart.table")}</summary>
        <table>
          <thead>
            <tr>
              <th>Arm</th>
              <th>{t("chart.gen")}</th>
              <th>Slope raw</th>
              <th>Slope clean</th>
              <th>Saturation raw</th>
              <th>Saturation clean</th>
              <th>Fitness raw</th>
              <th>Gate</th>
            </tr>
          </thead>
          <tbody>
            {SERIES.flatMap((s) =>
              traj.gens.map((g, i) => (
                <tr key={`${s.key}-${g}`}>
                  <td>{s.short}</td>
                  <td>G{g}</td>
                  <td>{fixed(traj.raw[s.key].slope[i])}</td>
                  <td>{fixed(traj.clean[s.key].slope[i])}</td>
                  <td>{pct(traj.raw[s.key].saturation[i])}</td>
                  <td>{pct(traj.clean[s.key].saturation[i])}</td>
                  <td>{fixed(traj.raw[s.key].fitness[i])}</td>
                  <td>{traj.raw[s.key].gate?.[i] ?? "—"}</td>
                </tr>
              )),
            )}
          </tbody>
        </table>
      </details>
    </article>
  );
}

function Panel({
  metric,
  title,
  mode,
  domain,
  ticks,
  fmt,
}: {
  metric: Metric;
  title: string;
  mode: Mode;
  domain: [number, number];
  ticks: number[];
  fmt: (v: number) => string;
}) {
  const [ref, W] = useWidth<HTMLDivElement>();
  const tip = useTipHandlers();
  const traj = experiments.exp_v1_trajectory;
  const gens = traj.gens;
  const x = scale(gens[0], gens[gens.length - 1], M.left, W - M.right);
  const y = scale(domain[0], domain[1], H - M.bottom, M.top);
  const valueLabel = (v: number) => (metric === "slope" ? `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(3)}` : pct(v));

  const pathOf = (vals: (number | null)[]) =>
    vals
      .map((v, i) => (v == null ? null : `${x(gens[i])},${y(v)}`))
      .filter(Boolean)
      .join(" L");

  const active = (key: "rsi" | "static"): SeriesValues => (mode === "raw" ? traj.raw[key] : traj.clean[key]);
  const lastIdx = gens.length - 1;
  const endYs = separate(
    SERIES.map((s) => y(active(s.key)[metric][lastIdx] ?? 0)),
    15,
  );

  return (
    <div className="panel" ref={ref}>
      <h4>{title}</h4>
      <svg width={W} height={H} role="img" aria-label={`${title}: RSI vs Static, ${mode} values, generations G0 to G3`}>
        <g className="grid">
          {ticks.map((tk) => (
            <line key={tk} x1={M.left} x2={W - M.right} y1={y(tk)} y2={y(tk)} />
          ))}
        </g>
        <g className="tick">
          {ticks.map((tk) => (
            <text key={tk} x={M.left - 8} y={y(tk)} dy="0.32em" textAnchor="end">
              {fmt(tk)}
            </text>
          ))}
          {gens.map((g) => (
            <text key={g} x={x(g)} y={H - M.bottom + 18} textAnchor="middle">
              G{g}
            </text>
          ))}
        </g>
        <g className="axis">
          <line className="base" x1={M.left} x2={W - M.right} y1={y(domain[0])} y2={y(domain[0])} />
        </g>

        {/* raw lines ghosted as context in clean mode */}
        {mode === "clean" &&
          SERIES.map((s) => (
            <path
              key={`ghost-${s.key}`}
              d={`M${pathOf(traj.raw[s.key][metric])}`}
              fill="none"
              stroke="var(--rule)"
              strokeWidth={2}
              strokeLinejoin="round"
              strokeLinecap="round"
            />
          ))}

        {SERIES.map((s, si) => {
          const vals = active(s.key)[metric];
          const end = vals[lastIdx];
          return (
            <g key={s.key}>
              <path
                d={`M${pathOf(vals)}`}
                fill="none"
                stroke={s.color}
                strokeWidth={2}
                strokeLinejoin="round"
                strokeLinecap="round"
                strokeDasharray={mode === "clean" ? "1 5" : undefined}
              />
              {vals.map((v, i) =>
                v == null ? null : (
                  <g key={i} className="pt-group">
                    <circle cx={x(gens[i])} cy={y(v)} r={4.5} fill={s.color} stroke="var(--card)" strokeWidth={2} />
                    <circle
                      className="hit"
                      cx={x(gens[i])}
                      cy={y(v)}
                      r={13}
                      tabIndex={0}
                      role="img"
                      aria-label={`${s.short} G${gens[i]}: ${valueLabel(v)}`}
                      {...tip(
                        <>
                          <b>
                            {s.short} · G{gens[i]}
                          </b>{" "}
                          ({mode})
                          <div className="tt-row">
                            <i className="sw" style={{ background: s.color }} />
                            {metric} {valueLabel(v)}
                          </div>
                          {mode === "raw" && traj.raw[s.key].gate?.[i] && <div className="tt-row">gate {traj.raw[s.key].gate![i]}</div>}
                        </>,
                      )}
                    />
                    <circle className="focus-ring" cx={x(gens[i])} cy={y(v)} r={8} />
                  </g>
                ),
              )}
              {end != null && (
                <>
                  {Math.abs(endYs[si] - y(end)) > 2 && (
                    <line x1={x(gens[lastIdx]) + 6} x2={x(gens[lastIdx]) + 12} y1={y(end)} y2={endYs[si]} stroke="var(--ink-3)" strokeWidth={1} />
                  )}
                  <text className="direct-label" x={x(gens[lastIdx]) + 14} y={endYs[si]} dy="0.32em">
                    {s.short} {valueLabel(end)}
                  </text>
                </>
              )}
            </g>
          );
        })}
      </svg>
    </div>
  );
}

const TIER_COLOR = { weak: "var(--d-base)", strong: "var(--d-rsi)" } as const;

function LadderStrip() {
  const { t } = useLang();
  const tip = useTipHandlers();
  const traj = experiments.exp_v1_trajectory;
  const v1 = experiments.runs.find((r) => r.id === "exp_v1");
  const tierOf = (m: string) => (v1?.ladder.strong.includes(m) ? "strong" : "weak");
  const rows = [
    { who: "RSI-G3", data: traj.g3_ladder.rsi_raw },
    { who: "Static-G3", data: traj.g3_ladder.static_raw },
  ];
  return (
    <div className="ladder-strip">
      <h5>
        {t("chart1.ladder")} · raw ·{" "}
        <span style={{ textTransform: "none", letterSpacing: 0 }}>
          <i className="key-dot" style={{ display: "inline-block", width: 8, height: 8, borderRadius: 4, background: TIER_COLOR.weak, marginRight: 4 }} />
          weak{" "}
          <i className="key-dot" style={{ display: "inline-block", width: 8, height: 8, borderRadius: 4, background: TIER_COLOR.strong, margin: "0 4px 0 8px" }} />
          strong
        </span>
      </h5>
      {rows.map((row) => (
        <div className="ladder-line" key={row.who}>
          <span className="who">{row.who}</span>
          <div className="ladder-dots">
            {Object.entries(row.data).map(([model, v]) => (
              <span
                key={model}
                tabIndex={0}
                aria-label={`${row.who} ${model}: ${pct(v)}`}
                style={{ left: `${v * 100}%`, background: TIER_COLOR[tierOf(model)] }}
                {...tip(
                  <>
                    <b>{model}</b> ({tierOf(model)})
                    <div className="tt-row">
                      {row.who} {pct(v)}
                    </div>
                  </>,
                )}
              />
            ))}
            <em style={{ left: "0%" }}>0%</em>
            <em style={{ left: "100%" }}>100%</em>
          </div>
        </div>
      ))}
      <p className="ladder-note">
        {t("chart1.monotonic", { seq: traj.g3_ladder.rsi_clean_sorted.map((v) => pct(v)).join(" < ") })}
      </p>
    </div>
  );
}
