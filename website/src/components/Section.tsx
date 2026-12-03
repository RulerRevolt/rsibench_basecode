import type { ReactNode } from "react";

export function SectionHead({
  kicker,
  title,
  dek,
  id,
  align = "left",
}: {
  kicker: string;
  title: ReactNode;
  dek?: ReactNode;
  id?: string;
  align?: "left" | "center";
}) {
  return (
    <header className={`section-head ${align}`} data-reveal>
      <p className="kicker">{kicker}</p>
      <h2 id={id}>{title}</h2>
      {dek && <p className="dek">{dek}</p>}
    </header>
  );
}

/** Title block at the top of a sub-page (leaderboard, evidence, maintain). */
export function PageHead({ kicker, title, dek }: { kicker: string; title: string; dek: string }) {
  return (
    <header className="page-head">
      <div className="wrap">
        <p className="kicker">{kicker}</p>
        <h1>{title}</h1>
        <p className="dek">{dek}</p>
      </div>
    </header>
  );
}
