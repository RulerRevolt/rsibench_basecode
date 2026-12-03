import { useEffect, useState } from "react";

/**
 * Zero-dependency hash routing (`#/`, `#/domain/<slug>`, `#/leaderboard`, …) so the
 * static build never 404s on Cloudflare Pages or GitHub Pages. A second `#` carries
 * an in-page anchor, e.g. `#/#domains`.
 */
export type Page = "home" | "domain" | "leaderboard" | "evidence" | "maintain" | "contributors" | "notfound";

export interface Route {
  page: Page;
  slug?: string;
  anchor?: string;
}

// Anchors of the previous single-page site keep working.
const LEGACY: Record<string, Route> = {
  top: { page: "home" },
  domains: { page: "home", anchor: "domains" },
  tracker: { page: "leaderboard" },
  proof: { page: "evidence" },
  method: { page: "evidence", anchor: "method" },
  maintain: { page: "maintain" },
  contributors: { page: "contributors" },
};

const PAGES: Page[] = ["leaderboard", "evidence", "maintain", "contributors"];

function decode(s: string): string {
  try {
    return decodeURIComponent(s);
  } catch {
    return s;
  }
}

export function parseHash(hash: string): Route {
  const raw = decode(hash.replace(/^#/, ""));
  if (!raw || raw === "/") return { page: "home" };
  if (!raw.startsWith("/")) return LEGACY[raw] ?? { page: "home", anchor: raw };

  const cut = raw.indexOf("#");
  const path = cut >= 0 ? raw.slice(0, cut) : raw;
  const anchor = cut >= 0 ? raw.slice(cut + 1) || undefined : undefined;
  const parts = path.split("/").filter(Boolean);

  if (parts.length === 0) return { page: "home", anchor };
  if (parts[0] === "domain" && parts[1] && parts.length === 2) return { page: "domain", slug: parts[1], anchor };
  if (parts.length === 1 && (PAGES as string[]).includes(parts[0])) return { page: parts[0] as Page, anchor };
  return { page: "notfound", slug: path };
}

export const href = {
  home: "#/",
  domains: "#/#domains",
  domain: (slug: string) => `#/domain/${slug}`,
  leaderboard: "#/leaderboard",
  evidence: "#/evidence",
  method: "#/evidence#method",
  maintain: "#/maintain",
  contributors: "#/contributors",
  quickstart: "#/#get-started",
};

/** Current route plus a counter that bumps when a link to the current hash is clicked again. */
export function useRoute(): { route: Route; nonce: number } {
  const [hash, setHash] = useState(() => window.location.hash);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    const onHash = () => setHash(window.location.hash);
    // Re-clicking "Explore directions" while already at `#/#domains` fires no
    // hashchange, so re-run the scroll explicitly.
    const onClick = (e: MouseEvent) => {
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const a = (e.target as Element | null)?.closest?.("a[href^='#']");
      if (a && a.getAttribute("href") === window.location.hash) setNonce((n) => n + 1);
    };
    window.addEventListener("hashchange", onHash);
    document.addEventListener("click", onClick);
    return () => {
      window.removeEventListener("hashchange", onHash);
      document.removeEventListener("click", onClick);
    };
  }, []);

  return { route: parseHash(hash), nonce };
}
