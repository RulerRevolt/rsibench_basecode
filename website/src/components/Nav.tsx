import { useEffect, useState } from "react";
import { useLang, type StringKey } from "../i18n";
import { GITHUB_URL } from "../lib/links";
import { href, type Route } from "../lib/router";
import { CloseIcon, GitHubIcon, Glyph, MenuIcon } from "./Icons";

type NavId = "overview" | "domains" | "leaderboard" | "evidence" | "contributors" | "maintain";

const LINKS: { id: NavId; href: string; key: StringKey }[] = [
  { id: "overview", href: href.home, key: "nav.overview" },
  { id: "domains", href: href.domains, key: "nav.domains" },
  { id: "leaderboard", href: href.leaderboard, key: "nav.leaderboard" },
  { id: "evidence", href: href.evidence, key: "nav.evidence" },
  { id: "contributors", href: href.contributors, key: "nav.contributors" },
  { id: "maintain", href: href.maintain, key: "nav.maintain" },
];

function activeId(route: Route, onDomains: boolean): NavId | null {
  if (route.page === "domain") return "domains";
  if (route.page === "home") return onDomains ? "domains" : "overview";
  if (
    route.page === "leaderboard" ||
    route.page === "evidence" ||
    route.page === "contributors" ||
    route.page === "maintain"
  ) {
    return route.page;
  }
  return null;
}

export function Nav({ route }: { route: Route }) {
  const { t, lang, setLang } = useLang();
  const [scrolled, setScrolled] = useState(false);
  const [open, setOpen] = useState(false);
  const [onDomains, setOnDomains] = useState(false);

  useEffect(() => {
    const onScroll = () => setScrolled(window.scrollY > 12);
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  useEffect(() => setOpen(false), [route.page, route.slug, route.anchor]);

  // On the home page, light up "Directions" while that section is on screen.
  useEffect(() => {
    if (route.page !== "home") return setOnDomains(false);
    const el = document.getElementById("domains");
    if (!el) return;
    const io = new IntersectionObserver(([e]) => setOnDomains(e.isIntersecting), { rootMargin: "-45% 0px -45% 0px" });
    io.observe(el);
    return () => io.disconnect();
  }, [route.page]);

  const active = activeId(route, onDomains);

  return (
    <header className={`nav-shell${scrolled ? " scrolled" : ""}${open ? " open" : ""}`}>
      <div className="nav-bar">
        <a className="wordmark" href={href.home} aria-label={t("nav.home")}>
          <Glyph className="glyph" />
          <span>RSI-Bench</span>
        </a>
        <nav className="nav-links" aria-label="Primary">
          {LINKS.map((l) => (
            <a key={l.id} href={l.href} aria-current={active === l.id ? "page" : undefined}>
              {t(l.key)}
            </a>
          ))}
        </nav>
        <div className="nav-tools">
          <div className="lang-switch" role="group" aria-label={t("nav.lang")}>
            <button type="button" aria-pressed={lang === "en"} onClick={() => setLang("en")}>
              EN
            </button>
            <button type="button" aria-pressed={lang === "zh"} onClick={() => setLang("zh")} lang="zh-CN">
              中文
            </button>
          </div>
          <a className="gh-btn" href={GITHUB_URL} target="_blank" rel="noreferrer" aria-label="GitHub repository">
            <GitHubIcon />
            <span>{t("nav.github")}</span>
          </a>
          <button type="button" className="menu-btn" aria-label={t("nav.menu")} aria-expanded={open} onClick={() => setOpen((o) => !o)}>
            {open ? <CloseIcon /> : <MenuIcon />}
          </button>
        </div>
      </div>
      {open && (
        <nav className="nav-sheet" aria-label="Primary (mobile)">
          {LINKS.map((l) => (
            <a key={l.id} href={l.href} aria-current={active === l.id ? "page" : undefined} onClick={() => setOpen(false)}>
              {t(l.key)}
            </a>
          ))}
          <a href={GITHUB_URL} target="_blank" rel="noreferrer">
            {t("nav.github")} ↗
          </a>
        </nav>
      )}
    </header>
  );
}
