import type { SVGProps } from "react";

type P = SVGProps<SVGSVGElement>;
const base = { fill: "none", stroke: "currentColor", strokeWidth: 1.6, strokeLinecap: "round", strokeLinejoin: "round" } as const;

export const GitHubIcon = (p: P) => (
  <svg viewBox="0 0 16 16" aria-hidden="true" {...p}>
    <path
      fill="currentColor"
      d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"
    />
  </svg>
);

export const BookIcon = (p: P) => (
  <svg viewBox="0 0 16 16" aria-hidden="true" {...base} {...p}>
    <path d="M2.5 3.2c1.8-.7 3.7-.6 5.5.6v9.4c-1.8-1.2-3.7-1.3-5.5-.6zM13.5 3.2c-1.8-.7-3.7-.6-5.5.6v9.4c1.8-1.2 3.7-1.3 5.5-.6z" />
  </svg>
);

export const ArrowRight = (p: P) => (
  <svg viewBox="0 0 16 16" aria-hidden="true" {...base} {...p}>
    <path d="M3 8h10M9 4l4 4-4 4" />
  </svg>
);

export const Chevron = (p: P) => (
  <svg viewBox="0 0 10 10" aria-hidden="true" {...base} strokeWidth={1.8} {...p}>
    <path d="M3.5 1.5L7 5l-3.5 3.5" />
  </svg>
);

export const SortIcon = ({ dir, ...p }: P & { dir: "asc" | "desc" | null }) => (
  <svg viewBox="0 0 10 10" aria-hidden="true" {...p}>
    <path d="M5 1L8 4H2z" fill="currentColor" opacity={dir === "asc" ? 1 : 0.3} />
    <path d="M5 9L2 6h6z" fill="currentColor" opacity={dir === "desc" ? 1 : 0.3} />
  </svg>
);

export const SearchIcon = (p: P) => (
  <svg viewBox="0 0 16 16" aria-hidden="true" {...base} {...p}>
    <circle cx="7" cy="7" r="4.5" />
    <path d="M10.5 10.5L14 14" />
  </svg>
);

export const MenuIcon = (p: P) => (
  <svg viewBox="0 0 16 16" aria-hidden="true" {...base} {...p}>
    <path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11" />
  </svg>
);

/** Status glyphs: each status carries a shape as well as a color. */
export const StatusGlyph = ({ status, ...p }: P & { status: "verified" | "pilot_ready" | "queued" }) => {
  if (status === "verified")
    return (
      <svg viewBox="0 0 16 16" aria-hidden="true" {...p}>
        <circle cx="8" cy="8" r="7" fill="currentColor" />
        <path d="M4.8 8.2l2.1 2.1 4.3-4.6" fill="none" stroke="#fff" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    );
  if (status === "pilot_ready")
    return (
      <svg viewBox="0 0 16 16" aria-hidden="true" {...p}>
        <circle cx="8" cy="8" r="6.2" fill="none" stroke="currentColor" strokeWidth="1.6" />
        <path d="M8 1.8a6.2 6.2 0 010 12.4z" fill="currentColor" />
      </svg>
    );
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true" {...p}>
      <circle cx="8" cy="8" r="6.2" fill="none" stroke="currentColor" strokeWidth="1.6" strokeDasharray="2.4 2.2" />
    </svg>
  );
};

export const LoopIcon = (p: P) => (
  <svg viewBox="0 0 20 20" aria-hidden="true" {...base} {...p}>
    <path d="M15.5 7.5A6 6 0 004.6 6M4.5 12.5A6 6 0 0015.4 14" />
    <path d="M4.2 2.8l.4 3.4 3.3-.6M15.8 17.2l-.4-3.4-3.3.6" />
  </svg>
);

export const ShieldIcon = (p: P) => (
  <svg viewBox="0 0 20 20" aria-hidden="true" {...base} {...p}>
    <path d="M10 2.5l6 2.2v4.6c0 3.8-2.6 6.8-6 8.2-3.4-1.4-6-4.4-6-8.2V4.7z" />
    <path d="M7.3 10l1.9 1.9 3.6-3.8" />
  </svg>
);

export const Glyph = (p: P) => (
  <svg viewBox="0 0 18 18" aria-hidden="true" {...p}>
    <rect x="1" y="11" width="3" height="6" rx="1" fill="#C9C5BC" />
    <rect x="5.5" y="7" width="3" height="10" rx="1" fill="#355C9E" />
    <rect x="10" y="3.5" width="3" height="13.5" rx="1" fill="#1F3A66" />
    <path d="M14.5 1.5h2.5v2.5" fill="none" stroke="#E0703F" strokeWidth="1.6" strokeLinecap="round" />
    <path d="M11 9.5L17 1.5" fill="none" stroke="#E0703F" strokeWidth="1.6" strokeLinecap="round" />
  </svg>
);

export const ArrowLeft = (p: P) => (
  <svg viewBox="0 0 16 16" aria-hidden="true" {...base} {...p}>
    <path d="M13 8H3M7 4L3 8l4 4" />
  </svg>
);

export const ArrowDown = (p: P) => (
  <svg viewBox="0 0 16 16" aria-hidden="true" {...base} {...p}>
    <path d="M8 3v10M4 9l4 4 4-4" />
  </svg>
);

export const ArrowUpRight = (p: P) => (
  <svg viewBox="0 0 16 16" aria-hidden="true" {...base} {...p}>
    <path d="M5 11l6-6M6 5h5v5" />
  </svg>
);

export const CopyIcon = (p: P) => (
  <svg viewBox="0 0 16 16" aria-hidden="true" {...base} {...p}>
    <rect x="5.5" y="5.5" width="8" height="8" rx="1.6" />
    <path d="M10.5 3.2V3a1.5 1.5 0 00-1.5-1.5H4A1.5 1.5 0 002.5 3v5A1.5 1.5 0 004 9.5h.3" />
  </svg>
);

export const CheckIcon = (p: P) => (
  <svg viewBox="0 0 16 16" aria-hidden="true" {...base} {...p}>
    <path d="M3.5 8.5l3 3 6-7" />
  </svg>
);

export const CloseIcon = (p: P) => (
  <svg viewBox="0 0 16 16" aria-hidden="true" {...base} {...p}>
    <path d="M4 4l8 8M12 4l-8 8" />
  </svg>
);
