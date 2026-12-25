"use client";

import { useTransition } from "react";
import { useRouter } from "next/navigation";
import { ApiError } from "@repowise-dev/ui/shared/api-error";

/**
 * One section of a server-rendered page that failed to load, said in place
 * with a Retry that re-renders the route. The rest of the page stays: a
 * missing section with no word reads as "nothing here", which is a claim
 * about the code rather than about the request.
 */
export function SectionLoadError({
  title,
  message,
  retryLabel,
}: {
  title: string;
  message: string;
  retryLabel: string;
}) {
  const router = useRouter();
  const [pending, startTransition] = useTransition();
  return (
    <ApiError
      size="compact"
      title={title}
      message={message}
      retryLabel={retryLabel}
      onRetry={pending ? undefined : () => startTransition(() => router.refresh())}
    />
  );
}
