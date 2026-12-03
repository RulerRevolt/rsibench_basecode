import { useLang } from "../i18n";
import { registry } from "../lib/data";
import { BLOG_URL, GITHUB_URL } from "../lib/links";
import { href } from "../lib/router";
import { CodeBlock } from "./CodeBlock";
import { Glyph } from "./Icons";

const BIBTEX = `@misc{sheng2026rsibench,
  author = {Sheng, Pingyue},
  title  = {The Ruler Must Improve First: Fair Recursive Self-Improvement for Benchmarks},
  year   = {2026},
  url    = {${BLOG_URL}}
}`;

export function Footer() {
  const { t, lang } = useLang();
  return (
    <footer className="site-footer">
      <div className="wrap footer-grid">
        <div className="footer-brand">
          <a className="wordmark" href={href.home}>
            <Glyph className="glyph" />
            <span>RSI-Bench</span>
          </a>
          <p className="footer-tag">{t("footer.tagline")}</p>
          <p className="footer-meta">{t("footer.honesty")}</p>
          <p className="footer-meta">
            {t("footer.updated", { date: registry.updated })} · {t("footer.built")}
          </p>
        </div>
        <nav className="footer-col" aria-label={t("footer.explore")}>
          <h4>{t("footer.explore")}</h4>
          <a href={href.home}>{t("nav.overview")}</a>
          <a href={href.domains}>{t("nav.domains")}</a>
          <a href={href.leaderboard}>{t("nav.leaderboard")}</a>
          <a href={href.evidence}>{t("nav.evidence")}</a>
          <a href={href.contributors}>{t("nav.contributors")}</a>
          <a href={href.maintain}>{t("nav.maintain")}</a>
        </nav>
        <nav className="footer-col" aria-label={t("footer.resources")}>
          <h4>{t("footer.resources")}</h4>
          <a href={GITHUB_URL} target="_blank" rel="noreferrer">
            GitHub ↗
          </a>
          <a href={`${BLOG_URL}?lang=${lang}`} target="_blank" rel="noreferrer">
            {t("nav.blog")} ↗
          </a>
          <a href={href.quickstart}>{t("qs.kicker")}</a>
        </nav>
        <div className="footer-cite">
          <h4>{t("footer.cite")}</h4>
          <CodeBlock code={BIBTEX} label="BibTeX" />
        </div>
      </div>
    </footer>
  );
}
