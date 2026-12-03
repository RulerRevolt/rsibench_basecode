import { useEffect, useRef } from "react";
import { Footer } from "./components/Footer";
import { Nav } from "./components/Nav";
import { TooltipProvider } from "./components/Tooltip";
import { LangProvider, useLang } from "./i18n";
import { useRoute } from "./lib/router";
import { ContributorsPage } from "./pages/ContributorsPage";
import { DomainPage } from "./pages/Domain";
import { EvidencePage } from "./pages/Evidence";
import { Home } from "./pages/Home";
import { LeaderboardPage } from "./pages/Leaderboard";
import { MaintainPage } from "./pages/MaintainPage";
import { NotFound } from "./pages/NotFound";

export default function App() {
  return (
    <LangProvider>
      <TooltipProvider>
        <Shell />
      </TooltipProvider>
    </LangProvider>
  );
}

function Shell() {
  const { route, nonce } = useRoute();
  const { t, lang } = useLang();
  const pageKey = `${route.page}/${route.slug ?? ""}`;
  const lastKey = useRef<string | null>(null);

  // New page → top (or straight to its anchor); same page → glide to the anchor.
  useEffect(() => {
    const firstOrNewPage = lastKey.current !== pageKey;
    lastKey.current = pageKey;
    const el = route.anchor ? document.getElementById(route.anchor) : null;
    if (el) {
      const id = requestAnimationFrame(() => el.scrollIntoView({ behavior: firstOrNewPage ? "auto" : "smooth", block: "start" }));
      return () => cancelAnimationFrame(id);
    }
    if (firstOrNewPage) window.scrollTo(0, 0);
  }, [pageKey, route.anchor, nonce]);

  useEffect(() => {
    const titles: Record<string, string> = {
      home: `RSI-Bench · ${t("hero.subtitle").replace(/[.。]$/, "")}`,
      leaderboard: `${t("lb.kicker")} · RSI-Bench`,
      evidence: `${t("ev.kicker")} · RSI-Bench`,
      maintain: `${t("maintain.kicker")} · RSI-Bench`,
      contributors: `${t("contrib.kicker")} · RSI-Bench`,
      notfound: "404 · RSI-Bench",
    };
    if (route.page !== "domain") document.title = titles[route.page];
  }, [route.page, lang, t]);

  let page;
  switch (route.page) {
    case "home":
      page = <Home />;
      break;
    case "domain":
      page = <DomainPage slug={route.slug!} />;
      break;
    case "leaderboard":
      page = <LeaderboardPage />;
      break;
    case "evidence":
      page = <EvidencePage />;
      break;
    case "maintain":
      page = <MaintainPage />;
      break;
    case "contributors":
      page = <ContributorsPage />;
      break;
    default:
      page = <NotFound />;
  }

  return (
    <>
      <a
        className="skip-link"
        href="#main"
        onClick={(e) => {
          e.preventDefault();
          document.getElementById("main")?.focus();
        }}
      >
        {t("nav.skip")}
      </a>
      <Nav route={route} />
      <main id="main" tabIndex={-1} key={pageKey} className={`page page-${route.page}`}>
        {page}
      </main>
      <Footer />
    </>
  );
}
