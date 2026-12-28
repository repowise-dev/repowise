import type { Metadata } from "next";
import type { ReactNode } from "react";
import { SettingsBreadcrumb } from "@/components/settings/settings-breadcrumb";
import { SettingsFrame } from "@/components/settings/settings-frame";
import { GLOBAL_SETTINGS_BASE, GLOBAL_SETTINGS_GROUPS } from "@/components/settings/settings-groups";

export const metadata: Metadata = { title: "Settings" };

/** Global settings: one group per sub-page, each saying in its own lede how it saves. */
export default function SettingsLayout({ children }: { children: ReactNode }) {
  return (
    <>
      <SettingsBreadcrumb />
      <SettingsFrame base={GLOBAL_SETTINGS_BASE} groups={GLOBAL_SETTINGS_GROUPS}>
        {children}
      </SettingsFrame>
    </>
  );
}
