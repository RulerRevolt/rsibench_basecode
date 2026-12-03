import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";

interface TipState {
  x: number;
  y: number;
  content: ReactNode;
}

interface TipApi {
  show: (target: Element, content: ReactNode) => void;
  hide: () => void;
}

const TipCtx = createContext<TipApi | null>(null);

/** One shared tooltip layer; anchored to the hovered or focused mark. */
export function TooltipProvider({ children }: { children: ReactNode }) {
  const [tip, setTip] = useState<TipState | null>(null);
  const show = useCallback((target: Element, content: ReactNode) => {
    const r = target.getBoundingClientRect();
    setTip({ x: r.left + r.width / 2, y: r.top, content });
  }, []);
  const hide = useCallback(() => setTip(null), []);
  const api = useMemo(() => ({ show, hide }), [show, hide]);
  return (
    <TipCtx.Provider value={api}>
      {children}
      {tip && (
        <div className="tooltip" role="status" style={{ left: tip.x, top: tip.y }}>
          {tip.content}
        </div>
      )}
    </TipCtx.Provider>
  );
}

export function useTooltip(): TipApi {
  const ctx = useContext(TipCtx);
  if (!ctx) throw new Error("useTooltip must be used inside <TooltipProvider>");
  return ctx;
}

/** Spread onto any SVG/HTML mark to get hover + keyboard-focus tooltips. */
export function useTipHandlers() {
  const { show, hide } = useTooltip();
  return useCallback(
    (content: ReactNode) => ({
      onMouseEnter: (e: React.MouseEvent<Element>) => show(e.currentTarget, content),
      onMouseLeave: hide,
      onFocus: (e: React.FocusEvent<Element>) => show(e.currentTarget, content),
      onBlur: hide,
    }),
    [show, hide],
  );
}
