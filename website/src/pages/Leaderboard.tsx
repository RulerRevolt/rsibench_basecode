import { useLang } from "../i18n";
import { PageHead } from "../components/Section";
import { Tracker } from "../components/Tracker";

export function LeaderboardPage() {
  const { t } = useLang();
  return (
    <>
      <PageHead kicker={t("lb.kicker")} title={t("lb.title")} dek={t("lb.dek")} />
      <section className="block tight first" aria-label={t("lb.title")}>
        <div className="wrap">
          <Tracker />
        </div>
      </section>
    </>
  );
}
