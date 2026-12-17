import { redirect } from "next/navigation";
import Link from "next/link";
import { getTranslations } from "next-intl/server";
import { ArrowLeft } from "lucide-react";
import { RouteError } from "@repowise-dev/ui/shared/route-states";
import { ApiClientError } from "@/lib/api/client";
import { getWorkspace } from "@/lib/api/workspace";
import { shouldRedirectFromWorkspace } from "@/lib/workspace-mode";

export default async function WorkspaceLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  let isWorkspace: boolean | null = null;
  let refused = false;
  try {
    const ws = await getWorkspace({ cache: "no-store" });
    isWorkspace = ws.is_workspace;
  } catch (err) {
    // A refusal is an answer. An unauthenticated caller gets the root layout's
    // sign-in message, and anything else means the API is unavailable.
    refused = err instanceof ApiClientError && err.status === 403;
  }

  if (shouldRedirectFromWorkspace(isWorkspace)) {
    redirect("/");
  }
  // Said once here: each page below would read its refused data as an empty workspace.
  if (refused) {
    const t = await getTranslations("errors");
    return (
      <RouteError
        title={t("workspaceAccessTitle")}
        message={t("workspaceAccessBody")}
        back={
          <Link href="/">
            <ArrowLeft className="h-3.5 w-3.5" aria-hidden />
            {t("dashboard")}
          </Link>
        }
      />
    );
  }

  return <>{children}</>;
}
