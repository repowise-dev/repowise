"use client";

import { useTranslations } from "next-intl";
import { AiPromptButton } from "@repowise-dev/ui/health/ai-prompt-button";
import { CopyLine, SettingsRow, SettingsRows } from "@repowise-dev/ui/settings";

/**
 * The telemetry status lives in this machine's repowise config, which the
 * dashboard does not write, so each row carries the command to copy and, as
 * a quiet second action, a prompt that has an agent run it.
 *
 * Deliberate shortcut: no switch. A switch needs a read of the resolved
 * consent and a guarded write endpoint for a machine-wide (not per
 * repository) setting; add one to the setup CLI runner if this page ever
 * needs to change it in place.
 */
export function PrivacySection() {
  const t = useTranslations("setup.settings");
  const ts = useTranslations("settings");
  const tr = useTranslations("settings.registry");
  return (
    <SettingsRows>
      <SettingsRow label={t("telemetryCheckLabel")}>
        <CopyLine plain value="repowise telemetry status" copyLabel={t("telemetryCheckLabel")} />
      </SettingsRow>
      <SettingsRow label={t("telemetryOffLabel")} hint={t("telemetryOffHint")}>
        <div className="flex flex-col items-start gap-2">
          <CopyLine plain value="repowise telemetry disable" copyLabel={t("telemetryOffLabel")} className="w-full" />
          <AiPromptButton
            variant="link"
            label={tr("copyPrompt")}
            ariaLabel={`${tr("copyPrompt")}: ${t("telemetryOffLabel")}`}
            copyText={() => t("telemetryPrompt")}
            copiedLabel={ts("copied")}
            failedLabel={ts("copyFailed")}
          />
        </div>
      </SettingsRow>
    </SettingsRows>
  );
}
