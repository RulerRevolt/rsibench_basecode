import { useState } from "react";
import { useLang } from "../i18n";
import { CheckIcon, CopyIcon } from "./Icons";

/** Shell / JSON snippet with comment highlighting and a copy button. */
export function CodeBlock({ code, label, tone = "light" }: { code: string; label: string; tone?: "light" | "dark" }) {
  const { t } = useLang();
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      setCopied(false);
    }
  };
  const lines = code.split("\n");
  return (
    <div className={`code-block ${tone}`}>
      <button type="button" className="copy-btn" onClick={copy} aria-label={`${t("maintain.copy")}: ${label}`}>
        {copied ? <CheckIcon /> : <CopyIcon />}
        <span>{copied ? t("maintain.copied") : t("maintain.copy")}</span>
      </button>
      <pre tabIndex={0} aria-label={label}>
        <code>
          {lines.map((line, i) => {
            const hash = line.indexOf("#");
            const slash = line.search(/(^|\s)\/\//);
            const cut = hash === 0 || (hash > 0 && line[hash - 1] === " ") ? hash : slash >= 0 ? slash : -1;
            return (
              <span key={i}>
                {cut >= 0 ? (
                  <>
                    {line.slice(0, cut)}
                    <span className="cm">{line.slice(cut)}</span>
                  </>
                ) : (
                  line
                )}
                {i < lines.length - 1 ? "\n" : ""}
              </span>
            );
          })}
        </code>
      </pre>
    </div>
  );
}
