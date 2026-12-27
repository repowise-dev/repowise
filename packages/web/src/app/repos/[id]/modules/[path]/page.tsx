"use client";

import { useParams, useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import useSWR from "swr";
import Link from "next/link";
import { Folder } from "lucide-react";
import { ModuleHealthDetailView } from "@repowise-dev/ui/modules";
import { PageFrame } from "@repowise-dev/ui/shared/page-shell";
import { fileEntityPath } from "@repowise-dev/ui/shared/entity";
import { Skeleton } from "@repowise-dev/ui/ui/skeleton";
import { EmptyState } from "@repowise-dev/ui/shared/empty-state";
import { getModuleHealth } from "@/lib/api/modules";
import type { ModuleHealthDetail } from "@/lib/api/types";

export default function ModuleHealthPage() {
  const { id, path } = useParams<{ id: string; path: string }>();
  const router = useRouter();
  const t = useTranslations("views.modules");
  const modulePath = decodeURIComponent(path);

  const { data, isLoading, error } = useSWR<ModuleHealthDetail>(
    `module-health:${id}:${modulePath}`,
    () => getModuleHealth(id, modulePath),
    { revalidateOnFocus: false },
  );

  return (
    <PageFrame>
      {isLoading && (
        <div className="space-y-4">
          <Skeleton className="h-8 w-64 max-w-full" />
          <Skeleton className="h-28 w-full" />
          <Skeleton className="h-20 w-full" />
          <div className="grid gap-x-12 gap-y-6 lg:grid-cols-2">
            <Skeleton className="h-56" />
            <Skeleton className="h-56" />
          </div>
        </div>
      )}

      {error && (
        <EmptyState
          icon={<Folder className="h-6 w-6" />}
          title={t("notFoundTitle")}
          description={t("notFoundDescription")}
        />
      )}

      {data && (
        <ModuleHealthDetailView
          module={data}
          LinkComponent={Link}
          onSelectOwner={(o) => {
            const key = o.email ?? `name:${o.name}`;
            router.push(`/repos/${id}/owners/${encodeURIComponent(key)}`);
          }}
          onSelectFile={(p) => router.push(fileEntityPath(`/repos/${id}`, p))}
          onSelectDecision={(decisionId) =>
            router.push(`/repos/${id}/decisions/${encodeURIComponent(decisionId)}`)
          }
        />
      )}
    </PageFrame>
  );
}
