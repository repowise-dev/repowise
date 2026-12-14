"use client";

import type { ReactNode } from "react";
import { useLocale, useTranslations } from "next-intl";
import { SettingsCopyContext } from "@repowise-dev/ui/settings/settings-copy";

export function SettingsCopy({ children }: { children: ReactNode }) {
  const locale = useLocale();
  const t = useTranslations("settings.copy");
  return (
    <SettingsCopyContext.Provider value={(key, fallback, values) =>
      locale === "ko" && t.has(key) ? t(key, values) : fallback
    }>
      {children}
    </SettingsCopyContext.Provider>
  );
}
