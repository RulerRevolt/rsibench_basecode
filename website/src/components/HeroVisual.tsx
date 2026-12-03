import { useLang } from "../i18n";

/**
 * Schematic only (no data): at G0 a saturated ruler cannot tell strong from weak
 * models; as the ruler evolves, its ticks get finer and the two curves separate.
 */
const GX = [160, 440, 720, 1000];
const BASE = 250;
const STRONG = "M160 94C300 94 370 92 440 88S640 82 720 80S920 76 1000 74";
const WEAK = "M160 96C300 100 360 116 440 130S640 162 720 172S920 192 1000 198";
const BAND = `${STRONG}L1000 198C920 192 800 182 720 172C640 162 520 144 440 130C360 116 300 100 160 96Z`;
const MINOR = [4, 8, 16];

export function HeroVisual() {
  const { t } = useLang();
  const minors = GX.slice(0, -1).flatMap((x0, seg) => {
    const n = MINOR[seg];
    const step = (GX[seg + 1] - x0) / n;
    return Array.from({ length: n - 1 }, (_, i) => ({ x: x0 + step * (i + 1), half: (i + 1) * 2 === n, seg }));
  });

  return (
    <svg className="hero-visual" viewBox="0 0 1200 290" aria-hidden="true" preserveAspectRatio="xMidYMid meet">
      <defs>
        <linearGradient id="hv-band" x1="0" x2="1" y1="0" y2="0">
          <stop offset="0" stopColor="#355C9E" stopOpacity="0" />
          <stop offset="0.55" stopColor="#355C9E" stopOpacity="0.08" />
          <stop offset="1" stopColor="#E0703F" stopOpacity="0.14" />
        </linearGradient>
      </defs>

      {GX.map((x) => (
        <line key={`g${x}`} className="hv-guide" x1={x} x2={x} y1={52} y2={BASE} />
      ))}

      <path className="hv-band" d={BAND} fill="url(#hv-band)" />
      <path className="hv-line hv-strong" d={STRONG} pathLength={1} />
      <path className="hv-line hv-weak" d={WEAK} pathLength={1} />

      <g className="hv-ends">
        <circle className="hv-halo" cx={1000} cy={74} r={9} fill="#355C9E" />
        <circle cx={1000} cy={74} r={4.5} fill="#355C9E" stroke="#FAF9F6" strokeWidth={2} />
        <circle className="hv-halo late" cx={1000} cy={198} r={9} fill="#E0703F" />
        <circle cx={1000} cy={198} r={4.5} fill="#E0703F" stroke="#FAF9F6" strokeWidth={2} />
        <circle cx={160} cy={95} r={4.5} fill="#111110" stroke="#FAF9F6" strokeWidth={2} />
      </g>

      <g className="hv-text">
        <text x={160} y={70} textAnchor="middle">
          {t("hero.viz.saturated")}
        </text>
        <path className="hv-bracket" d="M1020 78h6v116h-6" />
        <text x={1036} y={78} dy="0.32em" className="strong">
          {t("hero.viz.strong")}
        </text>
        <text x={1036} y={136} dy="0.32em" className="gap">
          Δ {t("hero.viz.gap")}
        </text>
        <text x={1036} y={196} dy="0.32em" className="weak">
          {t("hero.viz.weak")}
        </text>
      </g>

      <g className="hv-ruler">
        <line className="hv-base" x1={100} x2={1060} y1={BASE} y2={BASE} />
        {minors.map((m, i) => (
          <line
            key={i}
            className="hv-minor"
            x1={m.x}
            x2={m.x}
            y1={BASE}
            y2={BASE - (m.half ? 10 : 6)}
            style={{ animationDelay: `${0.5 + m.seg * 0.35 + i * 0.012}s` }}
          />
        ))}
        {GX.map((x, i) => (
          <g key={x}>
            <line className="hv-major" x1={x} x2={x} y1={BASE} y2={BASE - 18} />
            <text x={x} y={BASE + 24} textAnchor="middle" className="hv-gen">
              G{i}
            </text>
          </g>
        ))}
      </g>
    </svg>
  );
}

/** Two slow orbits behind the title: the inner and outer loop. */
export function HeroRings() {
  return (
    <svg className="hero-rings" viewBox="0 0 800 800" aria-hidden="true">
      <circle cx={400} cy={400} r={250} className="ring" />
      <circle cx={400} cy={400} r={370} className="ring dashed" />
      <g className="orbit inner">
        <circle cx={223} cy={577} r={4} fill="#355C9E" />
      </g>
      <g className="orbit outer">
        <circle cx={720} cy={215} r={4} fill="#E0703F" />
      </g>
    </svg>
  );
}
