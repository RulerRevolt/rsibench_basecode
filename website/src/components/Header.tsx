import { useEffect, useState } from "react";
import { useLang } from "../i18n";
import { BookIcon, GitHubIcon, Glyph, MenuIcon } from "./Icons";

export const GITHUB_URL = "https://github.com/spyzss/rsi-bench";
export const BLOG_URL = "https://ravenembodied-blog.chengpy23.workers.dev/experiments/rsi-bench";

const SECTIONS = ["tracker", "proof", "method", "maintain"] as const;

export function Header() {
  const { t, lang, setLang } = useLang();
  const [scrolled, setScrolled] = useState(false);
  const [active, setActive] = useState<string>("");
  const [open, setOpen] = useState(false);

  useEffect(() => {
    const onScroll = () => setScrolled(window.scrollY > 8);
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  useEffect(() => {
    const els = SECTIONS.map((id) => document.getElementById(id)).filter((el): el is HTMLElement => !!el);
    const io = new IntersectionObserver(
      (entries) => {
        const visible = entries.filter((e) => e.isIntersecting).sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
        if (visible[0]) setActive(visible[0].target.id);
      },
      { rootMargin: "-30% 0px -60% 0px" },
    );
    els.forEach((el) => io.observe(el));
    return () => io.disconnect();
  }, []);

  return (
    <header className={`site-header${scrolled ? " scrolled" : ""}`}>
      <div className="wrap">
        <a className="wordmark" href="#top" aria-label="RSI-Bench home">
          <Glyph className="glyph" />
          RSI-Bench
        </a>
        <nav className={`nav${open ? " open" : ""}`} aria-label="Sections">
          {SECTIONS.map((id) => (
            <a key={id} href={`#${id}`} className={active === id ? "active" : undefined} onClick={() => setOpen(false)}>
              {t(`nav.${id}`)}
            </a>
          ))}
        </nav>
        <div className="header-tools">
          <div className="lang-switch" role="group" aria-label={t("nav.lang")}>
            <button type="button" aria-pressed={lang === "en"} onClick={() => setLang("en")}>
              EN
            </button>
            <button type="button" aria-pressed={lang === "zh"} onClick={() => setLang("zh")} lang="zh-CN">
              中文
            </button>
          </div>
          <a className="icon-link" href={GITHUB_URL} target="_blank" rel="noreferrer" aria-label="GitHub repository">
            <GitHubIcon />
            <span className="label">{t("nav.github")}</span>
          </a>
          <a className="icon-link" href={BLOG_URL} target="_blank" rel="noreferrer" aria-label="Experiment blog">
            <BookIcon />
            <span className="label">{t("nav.blog")}</span>
          </a>
          <button
            type="button"
            className="menu-btn"
            aria-label="Menu"
            aria-expanded={open}
            onClick={() => setOpen((o) => !o)}
          >
            <MenuIcon />
          </button>
        </div>
      </div>
    </header>
  );
}
