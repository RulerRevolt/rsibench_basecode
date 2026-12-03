import { useLang } from "../i18n";
import { Maintain } from "../components/Maintain";
import { PageHead } from "../components/Section";

export function MaintainPage() {
  const { t } = useLang();
  return (
    <>
      <PageHead kicker={t("maintain.kicker")} title={t("maintain.title")} dek={t("maintain.dek")} />
      <Maintain />
    </>
  );
}
