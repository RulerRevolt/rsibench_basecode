import { useEffect, useRef, useState } from "react";

export const scale = (d0: number, d1: number, r0: number, r1: number) => (v: number) => r0 + ((v - d0) / (d1 - d0)) * (r1 - r0);

/** Measures an element's content width so charts lay out in real pixels (text never shrinks). */
export function useWidth<T extends HTMLElement>(fallback = 520) {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(fallback);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => setWidth(Math.max(260, Math.floor(entry.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, width] as const;
}

/** Push apart end labels that would overlap; returns adjusted y positions in the same order. */
export function separate(ys: number[], minGap: number): number[] {
  const order = ys.map((y, i) => ({ y, i })).sort((a, b) => a.y - b.y);
  for (let k = 1; k < order.length; k++) {
    const gap = order[k].y - order[k - 1].y;
    if (gap < minGap) {
      const shift = (minGap - gap) / 2;
      order[k - 1].y -= shift;
      order[k].y += shift;
    }
  }
  const out = new Array<number>(ys.length);
  order.forEach(({ y, i }) => (out[i] = y));
  return out;
}
