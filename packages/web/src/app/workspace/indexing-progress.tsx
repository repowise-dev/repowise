"use client";

import { useEffect, useRef } from "react";
import { useRouter } from "next/navigation";
import { useJob } from "@/lib/hooks/use-job";
import { LiveJobProgress } from "@/components/jobs/live-job-progress";
import type { JobResponse } from "@/lib/api/types";

/**
 * A running index on a workspace row: its live progress, and one route
 * refresh when it finishes, so the row trades "Indexing" for its figures (or
 * the failure) without a manual reload.
 */
export function IndexingProgress({ job }: { job: JobResponse }) {
  const router = useRouter();
  const { job: live } = useJob(job.id);
  const settled = useRef(false);
  const done = live != null && live.status !== "running" && live.status !== "pending";
  useEffect(() => {
    if (done && !settled.current) {
      settled.current = true;
      router.refresh();
    }
  }, [done, router]);
  return (
    <span className="pt-1 text-xs">
      <LiveJobProgress
        jobId={job.id}
        initialCompleted={job.completed_pages}
        initialTotal={job.total_pages}
      />
    </span>
  );
}
