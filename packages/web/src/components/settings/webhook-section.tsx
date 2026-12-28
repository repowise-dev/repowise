"use client";

import { useEffect, useState } from "react";
import { AiPromptButton } from "@repowise-dev/ui/health/ai-prompt-button";
import { CopyLine, SettingsRow, SettingsRows } from "@repowise-dev/ui/settings";
import { useTranslations } from "next-intl";

/**
 * Best-effort server URL for webhook registration: the configured API URL
 * when set, else the dashboard origin (API requests are proxied through it
 * via Next rewrites, so webhooks reach the backend the same way).
 */
export function resolveWebhookBaseUrl(): string {
  const configured = process.env.NEXT_PUBLIC_REPOWISE_API_URL;
  if (configured) return configured.replace(/\/$/, "");
  if (typeof window !== "undefined") return window.location.origin;
  return "http://localhost:7337";
}

export function WebhookSection() {
  const t = useTranslations("settings");
  const tr = useTranslations("settings.registry");
  const [serverUrl, setServerUrl] = useState("http://localhost:7337");
  // Resolved in an effect so SSR and the first client render agree.
  useEffect(() => {
    setServerUrl(resolveWebhookBaseUrl());
  }, []);

  return (
    <SettingsRows>
        <SettingsRow label="GitHub" hint={t("webhook.githubHint")}>
          <CopyLine plain value={`${serverUrl}/api/webhooks/github`} />
        </SettingsRow>

        <SettingsRow label="GitLab" hint={t("webhook.gitlabHint")}>
          <CopyLine plain value={`${serverUrl}/api/webhooks/gitlab`} />
        </SettingsRow>

        <SettingsRow
          label={t("webhook.signatureLabel")}
          hint={t("webhook.signatureHint")}
        >
          {/* The server reads these from its environment, so the page can only
              hand over the names (never a placeholder value that would work as
              a secret), or a prompt that has an agent generate and set one. */}
          <div className="flex flex-col items-start gap-2">
            <CopyLine plain value="REPOWISE_GITHUB_WEBHOOK_SECRET" copyLabel="REPOWISE_GITHUB_WEBHOOK_SECRET" className="w-full" />
            <CopyLine plain value="REPOWISE_GITLAB_WEBHOOK_TOKEN" copyLabel="REPOWISE_GITLAB_WEBHOOK_TOKEN" className="w-full" />
            <p className="text-xs text-[var(--color-text-tertiary)]">{t("webhook.serverOnly")}</p>
            <AiPromptButton
              variant="link"
              label={tr("copyPrompt")}
              ariaLabel={`${tr("copyPrompt")}: ${t("webhook.signatureLabel")}`}
              copyText={() => t("webhook.signaturePrompt")}
              copiedLabel={t("copied")}
              failedLabel={t("copyFailed")}
            />
          </div>
        </SettingsRow>
    </SettingsRows>
  );
}
