import type { Metadata } from "next";
import type { ReactNode } from "react";
import Link from "next/link";
import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { getRepo } from "@/lib/api/repos";
import { SettingsFrame } from "@/components/settings/settings-frame";
import {
  GLOBAL_SETTINGS_BASE,
  REPO_SETTINGS_GROUPS,
  SETTINGS_LINK,
  repoSettingsBase,
} from "@/components/settings/settings-groups";

interface Props {
  params: Promise<{ id: string }>;
  children: ReactNode;
}

export async function generateMetadata({ params }: Omit<Props, "children">): Promise<Metadata> {
  const { id } = await params;
  try {
    const repo = await getRepo(id);
    return { title: `${repo.name} · Settings` };
  } catch {
    return { title: "Settings" };
  }
}

/**
 * Per-repository settings: one group per sub-page, under the same group
 * names as global settings. Options shared by every repository live in global
 * settings: the note under the rail links there, and these pages link to the
 * one they mean instead of repeating it. The repository is in the breadcrumb.
 */
export default async function RepoSettingsLayout({ params, children }: Props) {
  const { id } = await params;
  const t = await getTranslations("views.repoSettings");
  try {
    await getRepo(id);
  } catch {
    notFound();
  }
  return (
    <SettingsFrame
      base={repoSettingsBase(id)}
      groups={REPO_SETTINGS_GROUPS}
      note={t.rich("sharedNote", {
        link: (chunks) => (
          <Link href={GLOBAL_SETTINGS_BASE} className={SETTINGS_LINK}>
            {chunks}
          </Link>
        ),
      })}
    >
      {children}
    </SettingsFrame>
  );
}
