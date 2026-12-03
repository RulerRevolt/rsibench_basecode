import type { DomainMeta } from "../data/domains";

/** A direction's bespoke line emblem, drawn in its accent hue. */
export function Emblem({ meta, size = 48, className }: { meta: DomainMeta; size?: number; className?: string }) {
  const e = meta.emblem;
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 48 48"
      aria-hidden="true"
      fill="none"
      stroke={meta.accent}
      strokeWidth={1.6}
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {e.fills?.map((f, i) => <path key={`f${i}`} d={f.d} fill={meta.accent} fillOpacity={f.opacity} stroke="none" />)}
      {e.strokes.map((d, i) => (
        <path key={`s${i}`} d={d} />
      ))}
      {e.dots?.map((c, i) => (
        <circle key={`c${i}`} cx={c.cx} cy={c.cy} r={c.r} fill={c.solid ? meta.accent : "var(--surface)"} stroke={c.solid ? "none" : meta.accent} />
      ))}
      {e.lead && <path d={e.lead} strokeWidth={2.4} />}
    </svg>
  );
}
