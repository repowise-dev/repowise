import type { Metadata } from "next";
import { getTranslations } from "next-intl/server";
import { PageFrame } from "@repowise-dev/ui/shared/page-shell";
import { getWorkspaceActions } from "@/lib/api/actions";
import { getWorkspace, getWorkspaceBriefing, getWorkspaceDiagnostics } from "@/lib/api/workspace";
import { unreadConnections } from "./report-model";
import { WorkspaceReport } from "./report-view";

export async function generateMetadata(): Promise<Metadata> {
  const t = await getTranslations("workspaceReport");
  return { title: t("title") };
}

export const revalidate = 30;

/** The workspace's last seven days on one page, to read at a glance and pass on. */
export default async function WorkspaceReportPage() {
  const t = await getTranslations("views.workspace");
  const [ws, briefing, actions, diagnostics] = await Promise.allSettled([
    getWorkspace(undefined, { week_ago: true }),
    getWorkspaceBriefing({ window: "7d" }),
    getWorkspaceActions(),
    getWorkspaceDiagnostics(),
  ]);
  if (ws.status === "rejected") throw ws.reason;
  return (
    <PageFrame className="print:max-w-none print:p-0">
      <WorkspaceReport
        name={ws.value.workspace_name ?? t("title")}
        repos={ws.value.repos ?? []}
        unread={diagnostics.status === "fulfilled" ? unreadConnections(diagnostics.value) : null}
        briefing={briefing.status === "fulfilled" ? briefing.value : undefined}
        actions={actions.status === "fulfilled" ? actions.value : null}
      />
    </PageFrame>
  );
}
