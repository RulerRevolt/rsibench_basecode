import { useLang } from "../i18n";
import type { Status } from "../data/types";
import { StatusGlyph } from "./Icons";

/** Status carries a shape as well as a color, so it survives grayscale and CVD. */
export function StatusPill({ status, variant = "bench" }: { status: Status; variant?: "bench" | "domain" }) {
  const { t } = useLang();
  return (
    <span className={`status-pill ${status}`}>
      <StatusGlyph status={status} />
      {variant === "domain" ? t(`dstatus.${status}`) : t(`status.${status}`)}
    </span>
  );
}
