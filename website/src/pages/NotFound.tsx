import { useLang } from "../i18n";
import { ArrowLeft } from "../components/Icons";
import { href } from "../lib/router";

export function NotFound() {
  const { t } = useLang();
  return (
    <section className="not-found">
      <div className="wrap">
        <p className="kicker">404</p>
        <h1>{t("nf.title")}</h1>
        <p className="dek">{t("nf.body")}</p>
        <a className="btn btn-primary" href={href.home}>
          <ArrowLeft />
          {t("nf.home")}
        </a>
      </div>
    </section>
  );
}
