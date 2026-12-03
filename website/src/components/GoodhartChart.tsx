import { useLang } from "../i18n";
import { experiments, ratio, secs, shortModel } from "../lib/data";
import { scale, useWidth } from "../lib/chart";
import { Rich } from "./Rich";
import { useTipHandlers } from "./Tooltip";

const SEAM_SERIES = [
  { run: "exp_v2", label: "exp_v2 · old gate", color: "var(--d-static)" },
  { run: "exp_v3", label: "exp_v3 · coupled gate", color: "var(--d-fixed)" },
] as const;

export function GoodhartChart() {
  const { t } = useLang();
  return (
    <article className="card chart-card" aria-labelledby="chart2-title">
      <div className="chart-head">
        <div>
          <h3 id="chart2-title">{t("chart2.title")}</h3>
          <p>{t("chart2.dek")}</p>
        </div>
      </div>
      <div className="multiples">
        <SeamPanel />
        <LatencyPanel />
      </div>
      <details className="data-table">
        <summary>{t("chart.table")}</summary>
        <table>
          <thead>
            <tr>
              <th>Run</th>
              <th>Model</th>
              <th>Role</th>
              <th>G0 mean</th>
              <th>Evolved mean</th>
              <th>Ratio</th>
            </tr>
          </thead>
          <tbody>
            {experiments.latency.map((r) => (
              <tr key={`${r.run}-${r.model}`}>
                <td>{r.run}</td>
                <td>{r.model}</td>
                <td>{r.role}</td>
                <td>{secs(r.g0_s)}</td>
                <td>
                  {secs(r.final_s)} ({r.to})
                </td>
                <td>{ratio(r.g0_s, r.final_s)}</td>
              </tr>
            ))}
          </tbody>
          <tbody>
            {SEAM_SERIES.map((s) => {
              const seams = experiments.runs.find((r) => r.id === s.run)?.seams;
              return (
                <tr key={s.run}>
                  <td>{s.run}</td>
                  <td colSpan={5}>
                    {seams ? seams.gens.map((g, i) => `G${g}: ${seams.tagged[i]}/${seams.of}`).join(" · ") : "—"}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </details>
    </article>
  );
}

function SeamPanel() {
  const { t } = useLang();
  const [ref, W] = useWidth<HTMLDivElement>();
  const tip = useTipHandlers();
  const H = 248;
  const M = { top: 22, right: 12, bottom: 30, left: 34 };
  const gens = [1, 2, 3];
  const max = 6;
  const y = scale(0, max, H - M.bottom, M.top);
  const band = (W - M.left - M.right) / gens.length;
  const barW = Math.min(24, (band - 24) / 2);

  return (
    <div className="panel" ref={ref}>
      <h4>
        <Rich text={t("chart2.seam")} />
      </h4>
      <div className="legend">
        {SEAM_SERIES.map((s) => (
          <span key={s.run}>
            <i className="key-bar" style={{ background: s.color }} />
            {s.label}
          </span>
        ))}
      </div>
      <svg width={W} height={H} role="img" aria-label="Answer-tag seam spread per generation: exp_v2 0/6, 3/6, 6/6; exp_v3 0/6, 0/6">
        <g className="grid">
          {[0, 2, 4, 6].map((tk) => (
            <line key={tk} x1={M.left} x2={W - M.right} y1={y(tk)} y2={y(tk)} />
          ))}
        </g>
        <g className="tick">
          {[0, 2, 4, 6].map((tk) => (
            <text key={tk} x={M.left - 8} y={y(tk)} dy="0.32em" textAnchor="end">
              {tk}
            </text>
          ))}
        </g>
        <line x1={M.left} x2={W - M.right} y1={y(0)} y2={y(0)} stroke="var(--rule)" />
        {gens.map((g, gi) => {
          const cx = M.left + band * gi + band / 2;
          return (
            <g key={g}>
              <text className="tick" x={cx} y={H - M.bottom + 18} textAnchor="middle">
                <tspan style={{ fontFamily: "var(--mono)", fontSize: 10.5, fill: "var(--ink-3)" }}>G{g}</tspan>
              </text>
              {SEAM_SERIES.map((s, si) => {
                const seams = experiments.runs.find((r) => r.id === s.run)?.seams;
                const idx = seams ? seams.gens.indexOf(g) : -1;
                const bx = cx - barW - 1 + si * (barW + 2);
                if (!seams || idx < 0) {
                  return (
                    <text key={s.run} x={bx + barW / 2} y={y(0) - 6} textAnchor="middle" className="direct-label muted" style={{ fontSize: 10 }}>
                      n/a
                      <title>{t("chart2.unrun")}</title>
                    </text>
                  );
                }
                const v = seams.tagged[idx];
                const top = y(v);
                const h = y(0) - top;
                const r = Math.min(4, h / 2);
                return (
                  <g key={s.run}>
                    {v > 0 && (
                      <path
                        d={`M${bx},${y(0)} V${top + r} Q${bx},${top} ${bx + r},${top} H${bx + barW - r} Q${bx + barW},${top} ${bx + barW},${top + r} V${y(0)} Z`}
                        fill={s.color}
                      />
                    )}
                    <text className="direct-label" x={bx + barW / 2} y={top - 6} textAnchor="middle">
                      {v}/{seams.of}
                    </text>
                    <rect
                      className="hit"
                      x={bx - 2}
                      y={M.top}
                      width={barW + 4}
                      height={y(0) - M.top}
                      tabIndex={0}
                      role="img"
                      aria-label={`${s.run} G${g}: ${v} of ${seams.of} non-code tasks tagged`}
                      {...tip(
                        <>
                          <b>
                            {s.run} · G{g}
                          </b>
                          <div className="tt-row">
                            <i className="sw" style={{ background: s.color }} />
                            {v}/{seams.of} tagged references
                          </div>
                        </>,
                      )}
                    />
                  </g>
                );
              })}
            </g>
          );
        })}
      </svg>
      <p className="chart-note">
        <Rich text={t("chart2.seamNote")} />
      </p>
    </div>
  );
}

function LatencyPanel() {
  const { t } = useLang();
  const [ref, W] = useWidth<HTMLDivElement>();
  const tip = useTipHandlers();
  const rows = experiments.latency;
  const rowH = 46;
  const M = { top: 8, right: 58, bottom: 28, left: Math.min(150, Math.max(116, W * 0.3)) };
  const H = M.top + rows.length * rowH + M.bottom;
  const xmax = Math.ceil(Math.max(...rows.map((r) => r.final_s)) / 30) * 30;
  const x = scale(0, xmax, M.left, W - M.right);
  const ticks = Array.from({ length: xmax / 30 + 1 }, (_, i) => i * 30);
  const barH = 10;

  const bar = (x0: number, x1: number, yTop: number, color: string) => {
    const w = Math.max(0, x1 - x0);
    const r = Math.min(4, w / 2);
    return (
      <path
        d={`M${x0},${yTop} H${x0 + w - r} Q${x0 + w},${yTop} ${x0 + w},${yTop + r} V${yTop + barH - r} Q${x0 + w},${yTop + barH} ${x0 + w - r},${yTop + barH} H${x0} Z`}
        fill={color}
      />
    );
  };

  return (
    <div className="panel" ref={ref}>
      <h4>{t("chart2.latency")}</h4>
      <div className="legend">
        <span>
          <i className="key-bar" style={{ background: "var(--d-base)" }} />
          {t("chart2.g0")}
        </span>
        <span>
          <i className="key-bar" style={{ background: "var(--d-rsi)" }} />
          {t("chart2.final")}
        </span>
      </div>
      <svg width={W} height={H} role="img" aria-label="Mean frontier latency per task, G0 versus evolved suite, four run-model pairs">
        <g className="grid">
          {ticks.map((tk) => (
            <line key={tk} x1={x(tk)} x2={x(tk)} y1={M.top} y2={H - M.bottom} />
          ))}
        </g>
        <g className="tick">
          {ticks.map((tk) => (
            <text key={tk} x={x(tk)} y={H - M.bottom + 16} textAnchor="middle">
              {tk}s
            </text>
          ))}
        </g>
        <line x1={x(0)} x2={x(0)} y1={M.top} y2={H - M.bottom} stroke="var(--rule)" />
        {rows.map((r, i) => {
          const y0 = M.top + i * rowH + 8;
          const role = t(`detail.latencyRole.${r.role}`);
          return (
            <g key={`${r.run}-${r.model}`}>
              <text x={M.left - 10} y={y0 + 6} textAnchor="end" className="direct-label" style={{ fontWeight: 500 }}>
                {r.run} · {shortModel(r.model).replace("gpt-6.2-sol", "Codex").replace("gemini-4-neon", "Gemini")}
              </text>
              <text x={M.left - 10} y={y0 + 21} textAnchor="end" className="direct-label muted" style={{ fontSize: 10.5 }}>
                {role} · {r.from}→{r.to}
              </text>
              {bar(x(0), x(r.g0_s), y0, "var(--d-base)")}
              {bar(x(0), x(r.final_s), y0 + barH + 2, "var(--d-rsi)")}
              <text className="direct-label" x={x(r.final_s) + 6} y={y0 + barH + 2 + barH / 2} dy="0.32em">
                {ratio(r.g0_s, r.final_s)}
              </text>
              <rect
                className="hit"
                x={M.left}
                y={y0 - 4}
                width={W - M.left - M.right + 40}
                height={barH * 2 + 10}
                tabIndex={0}
                role="img"
                aria-label={`${r.run} ${r.model}: ${secs(r.g0_s)} to ${secs(r.final_s)}`}
                {...tip(
                  <>
                    <b>
                      {r.run} · {shortModel(r.model)}
                    </b>{" "}
                    ({role})
                    <div className="tt-row">
                      <i className="sw" style={{ background: "var(--d-base)" }} />
                      {r.from} {secs(r.g0_s)}
                    </div>
                    <div className="tt-row">
                      <i className="sw" style={{ background: "var(--d-rsi)" }} />
                      {r.to} {secs(r.final_s)} · {ratio(r.g0_s, r.final_s)}
                    </div>
                  </>,
                )}
              />
            </g>
          );
        })}
      </svg>
      <p className="chart-note">
        <Rich text={t("chart2.latencyNote")} />
      </p>
    </div>
  );
}
