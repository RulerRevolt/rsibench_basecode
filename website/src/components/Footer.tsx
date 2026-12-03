import { useLang } from "../i18n";
import { registry } from "../lib/data";
import { Glyph } from "./Icons";
import { BLOG_URL, GITHUB_URL } from "./Header";

const BIBTEX = `@misc{sheng2026rsibench,
  author = {Sheng, Pingyue},
  title  = {The Ruler Must Improve First: Fair Recursive Self-Improvement for Benchmarks},
  year   = {2026},
  url    = {${BLOG_URL}}
}`;

export function Footer() {
  const { t } = useLang();
  return (
    <footer className="site-footer">
      <div className="wrap">
        <div>
          <a className="wordmark" href="#top">
            <Glyph className="glyph" /> RSI-Bench
          </a>
          <p>{t("footer.updated", { date: registry.updated })}</p>
          <p>{t("footer.built")}</p>
          <div className="foot-links">
            <a href={GITHUB_URL} target="_blank" rel="noreferrer">
              github.com/spyzss/rsi-bench
            </a>
            <a href={BLOG_URL} target="_blank" rel="noreferrer">
              {t("nav.blog")}
            </a>
          </div>
        </div>
        <div>
          <strong style={{ color: "var(--ink-2)", fontWeight: 500 }}>{t("footer.cite")}</strong>
          <pre>{BIBTEX}</pre>
        </div>
      </div>
    </footer>
  );
}
