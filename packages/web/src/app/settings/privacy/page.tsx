import { getTranslations } from "next-intl/server";
import { SettingsGroup } from "@/components/settings/settings-groups";
import { PrivacySection } from "@/components/settings/privacy-section";

/** Anonymous usage telemetry: read-only here, checked and turned off from a terminal. Always last. */
export default async function PrivacySettingsPage() {
  const t = await getTranslations("setup.settings");
  const tg = await getTranslations("settings.groups");
  return (
    <SettingsGroup title={tg("privacy.title")} description={t("telemetryDescription")}>
      <PrivacySection />
    </SettingsGroup>
  );
}
