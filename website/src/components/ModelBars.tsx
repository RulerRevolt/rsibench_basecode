import { Fragment } from "react";
import { useLang } from "../i18n";
import { pct } from "../lib/data";
import { ppDelta, rate, taskLabel, type ModelShift } from "../lib/models";

const width = (v: number | null) => `${Math.max(0, Math.min(1, v ?? 0)) * 100}%`;

/**
 * One row per model: a light bar for its G0 pass rate and a solid bar for the evolved
 * set on top of it, so "everyone at 100%" turning into "clearly ranked" reads at a glance.
 */
export function ModelBars({
  shifts,
  gen,
  foot,
  variant = "panel",
}: {
  shifts: ModelShift[];
  gen: number | string;
  foot?: string[];
  variant?: "panel" | "preview";
}) {
  const { t } = useLang();
  if (!shifts.length) return null;
  const tasks = shifts.map((s) => s.final.evaluated);
  const footer = [...(foot ?? []), t("mb.tasks", { n: taskLabel(Math.min(...tasks), Math.max(...tasks)) })];
  const panel = variant === "panel";

  return (
    <div className={`mbars ${variant}`} aria-hidden={panel ? undefined : true}>
      <div className="mb-head">
        <span className="mb-title">{panel ? t("mb.title") : t("mb.head")}</span>
        <span className="mb-legend">
          <i className="g0" aria-hidden="true" />
          G0
          <i className="fin" aria-hidden="true" />
          G{gen}
        </span>
      </div>
      <ul className="mb-rows">
        {shifts.map((s) => {
          const g0 = rate(s.g0);
          const fin = rate(s.final);
          const delta = g0 == null || fin == null ? null : fin - g0;
          return (
            <li className="mb-row" key={s.key}>
              <span className="mb-name">
                {s.name}
                {panel && <em className={`mb-role ${s.role}`}>{t(`mb.role.${s.role}`)}</em>}
              </span>
              <span className="mb-bar">
                <i className="g0" style={{ width: width(g0) }} />
                <i className="fin" style={{ width: width(fin) }} />
              </span>
              <span className="mb-val">
                {pct(g0)} <span className="dim">→</span> <b>{pct(fin)}</b>
              </span>
              {panel && <span className={`mb-delta${delta != null && delta < 0 ? " down" : ""}`}>{ppDelta(delta)}</span>}
            </li>
          );
        })}
      </ul>
      <p className="mb-foot">
        {footer.map((f, i) => (
          <Fragment key={f}>
            {i > 0 && " · "}
            <span>{f}</span>
          </Fragment>
        ))}
      </p>
    </div>
  );
}
