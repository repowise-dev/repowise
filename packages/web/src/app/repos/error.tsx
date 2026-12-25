"use client";

import { useEffect, useTransition } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { ArrowLeft } from "lucide-react";
import { RouteError } from "@repowise-dev/ui/shared/route-states";

/**
 * A repository whose record could not be read. It sits above `[id]/layout`
 * so a failed lookup there lands here, on the same URL, with Retry.
 */
export default function RepoUnavailable({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  const t = useTranslations("errors");
  const router = useRouter();
  const [, startTransition] = useTransition();
  // A server render that threw is fetched again only on a refresh; reset()
  // alone re-renders the boundary over the same failed payload.
  const retry = () =>
    startTransition(() => {
      router.refresh();
      reset();
    });

  useEffect(() => {
    console.error(error);
  }, [error]);

  return (
    <RouteError
      title={t("repoUnavailableTitle")}
      message={t("repoUnavailableBody")}
      digest={error.digest}
      digestLabel={t("digest")}
      onRetry={retry}
      retryLabel={t("retry")}
      back={
        <Link href="/">
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden />
          {t("dashboard")}
        </Link>
      }
    />
  );
}
