import type { ReactNode } from "react";
import { getTranslations } from "next-intl/server";
import { PageFrame } from "@repowise-dev/ui/shared/page-shell";
import { settingsGroupTitles, type SettingsGroupId } from "./settings-groups";
import { SettingsNav } from "./settings-nav";
import { SettingsCopy } from "./settings-copy";

/**
 * The frame every settings sub-page shares: the rail of groups, and one
 * group's rows beside it under that group's own heading (`SettingsGroup`).
 * The frame has no title of its own: the breadcrumb and the sidebar already
 * say "Settings", and each page says how it saves in its own lede, because
 * no one sentence is true of every page. `note` sits under the rail, e.g.
 * where the settings shared by every repository live. Rows keep a form's
 * measure even though the frame is wider, so a control stays near its label.
 */
export async function SettingsFrame({
  base,
  groups,
  note,
  children,
}: {
  base: string;
  groups: readonly SettingsGroupId[];
  note?: ReactNode;
  children: ReactNode;
}) {
  const tg = await getTranslations("settings.groups");
  return (
    <PageFrame maxWidth="default">
      <div className="flex flex-col gap-6 lg:flex-row lg:gap-10">
        <div className="flex flex-col gap-4 lg:sticky lg:top-6 lg:w-44 lg:shrink-0 lg:self-start">
          <SettingsNav base={base} groups={groups} titles={settingsGroupTitles(tg)} label={tg("navLabel")} />
          {note && (
            <p className="px-2.5 text-xs leading-relaxed text-[var(--color-text-tertiary)] [text-wrap:pretty]">
              {note}
            </p>
          )}
        </div>
        <div className="min-w-0 max-w-3xl flex-1"><SettingsCopy>{children}</SettingsCopy></div>
      </div>
    </PageFrame>
  );
}
