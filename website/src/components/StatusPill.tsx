import { useLang } from "../i18n";
import type { Tier } from "../lib/data";
import { StatusGlyph } from "./Icons";

/** Two tiers only. The glyph carries a shape as well as a color, so it survives grayscale and CVD. */
export function StatusPill({ tier }: { tier: Tier }) {
  const { t } = useLang();
  return (
    <span className={`status-pill ${tier}`}>
      <StatusGlyph tier={tier} />
      {t(`tier.${tier}`)}
    </span>
  );
}
