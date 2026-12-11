import { redirect } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { listRepos } from "@/lib/api/repos";
import { SettingsGroup, setupHref, soleSetupRepo } from "@/components/settings/settings-groups";
import { SetupRepoLinks } from "@/components/setup/setup-settings";

/**
 * Setup is per repository. With one, this is that repository's Setup; with
 * several, each one's place on the ladder and a link to its Setup.
 */
export default async function SetupSettingsPage() {
  const t = await getTranslations("setup.settings");
  const tg = await getTranslations("settings.groups");
  const repos = await listRepos().catch(() => []);
  const sole = soleSetupRepo(repos);
  if (sole) redirect(setupHref(sole.id));
  return (
    <SettingsGroup title={tg("setup.title")} description={t("globalLead")}>
      <SetupRepoLinks repos={repos} />
    </SettingsGroup>
  );
}
