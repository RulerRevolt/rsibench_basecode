import rawContributors from "../data/contributors.json";
import type { Localized } from "../data/types";
import { useLang } from "../i18n";
import { href } from "../lib/router";
import { ArrowRight } from "../components/Icons";
import { PageHead } from "../components/Section";

interface ContributorMember {
  name: string;
  affiliation?: string;
  role?: Localized;
  github?: string;
  url?: string;
}

interface ContributorGroup {
  id: string;
  title: Localized;
  members: ContributorMember[];
}

interface ContributorsFile {
  schema_version: number;
  updated: string;
  groups: ContributorGroup[];
}

const data = rawContributors as ContributorsFile;

export function ContributorsPage() {
  const { t, l } = useLang();

  return (
    <>
      <PageHead kicker={t("contrib.kicker")} title={t("contrib.title")} dek={t("contrib.dek")} />

      <section className="section contrib-section">
        <div className="wrap">
          <div className="contrib-groups">
            {data.groups.map((group) => (
              <div key={group.id} className="contrib-group">
                <div className="contrib-group-head">
                  <h2>{l(group.title)}</h2>
                  <span className="contrib-count">{group.members.length > 0 ? group.members.length : "—"}</span>
                </div>

                {group.members.length === 0 ? (
                  <div className="contrib-empty" aria-label={t("contrib.empty")}>
                    <span className="contrib-empty-dot" aria-hidden="true" />
                    <p>{t("contrib.empty")}</p>
                  </div>
                ) : (
                  <div className="contrib-grid">
                    {group.members.map((m) => {
                      const target = m.url || (m.github ? `https://github.com/${m.github.replace(/^@/, "")}` : undefined);
                      return (
                        <article key={`${group.id}-${m.name}`} className="contrib-card">
                          <div className="contrib-card-top">
                            <h3>
                              {target ? (
                                <a href={target} target="_blank" rel="noreferrer">
                                  {m.name} ↗
                                </a>
                              ) : (
                                m.name
                              )}
                            </h3>
                            {m.github && <span className="contrib-handle">@{m.github.replace(/^@/, "")}</span>}
                          </div>
                          {m.affiliation && <p className="contrib-affil">{m.affiliation}</p>}
                          {m.role && <p className="contrib-role">{l(m.role)}</p>}
                        </article>
                      );
                    })}
                  </div>
                )}
              </div>
            ))}
          </div>

          <div className="contrib-cta">
            <p>{t("contrib.join")}</p>
            <a className="btn btn-secondary" href={href.maintain}>
              <span>{t("contrib.cta")}</span>
              <ArrowRight />
            </a>
          </div>
        </div>
      </section>
    </>
  );
}
