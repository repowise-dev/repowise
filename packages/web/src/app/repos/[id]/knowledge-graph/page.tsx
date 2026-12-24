"use client";

/**
 * Knowledge Graph: `/repos/[id]/knowledge-graph`. A repository that runs as
 * several connected services opens on those services, and every other one on
 * its code. Which it is comes from the server (`services_first.show`), never
 * from what the page counts.
 */

import { use, useCallback, useEffect, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { useTranslations } from "next-intl";
import { useSearchParams } from "next/navigation";
import { ScanSearch } from "lucide-react";
import { PageShell } from "@repowise-dev/ui/shared/page-shell";
import { Segmented } from "@repowise-dev/ui/shared/segmented";
import { Skeleton } from "@repowise-dev/ui/ui/skeleton";
import { useUrlParams } from "@/lib/hooks/use-url-params";
import { useZoomMap } from "@/lib/hooks/use-graph";
import { useRepoRunView } from "@/lib/hooks/use-workspace";
import { CodeMap } from "./code-map";

// Most repositories open on their code, so only those with a services view load it.
const ServicesView = dynamic(() => import("./services-view").then((m) => m.ServicesView), { loading: Waiting });

/** Params of each view; a link that names a place in the code opens the code. */
const CODE_PARAMS = ["focus", "since", "window", "component"];
const SERVICE_PARAMS = ["node", "with", "system"];

/**
 * The run view is stored or kept, so it is nearly always here by then. When it
 * is not, the code graph is asked for beside it, so a repository that opens on
 * its code does not wait for one and then the other. Not asked for at once, as
 * it is megabytes that a repository opening on its services does not need.
 */
const RUN_VIEW_SOON_MS = 200;

/** Whether `on` has held for `ms`. */
function useLasts(on: boolean, ms: number): boolean {
  const [lasted, setLasted] = useState(false);
  useEffect(() => {
    if (!on) return;
    const timer = setTimeout(() => setLasted(true), ms);
    return () => {
      clearTimeout(timer);
      setLasted(false);
    };
  }, [on, ms]);
  return on && lasted;
}

function Waiting() {
  const t = useTranslations("views.knowledgeGraph");
  return (
    <PageShell title={t("title")} icon={<ScanSearch />} maxWidth="wide">
      <Skeleton aria-hidden className="h-[520px] w-full rounded-lg" />
    </PageShell>
  );
}

export default function KnowledgeGraphPage({ params }: { params: Promise<{ id: string }> }) {
  const t = useTranslations("views.knowledgeGraph");
  const { id: repoId } = use(params);
  const searchParams = useSearchParams();
  const { editParams } = useUrlParams(`/repos/${repoId}/knowledge-graph`);
  const { data: run, isLoading } = useRepoRunView(repoId);
  useZoomMap(useLasts(isLoading, RUN_VIEW_SOON_MS) ? repoId : null);

  const saysCode = searchParams.get("view") === "code";
  const wantsCode = saysCode || CODE_PARAMS.some((key) => searchParams.has(key));
  const services = run?.available && run.services_first.show ? run : null;
  // Clearing the place a link named must not flip the page to the services.
  const keepCode = Boolean(services) && wantsCode && !saysCode;
  useEffect(() => {
    if (keepCode) editParams((p) => p.set("view", "code"), "replace");
  }, [keepCode, editParams]);
  // The two views are separate pages, so the switch is drawn anew, once the view has loaded, and has to be given its focus back.
  const chose = useRef(false);
  const bar = useCallback((el: HTMLDivElement | null) => {
    if (!el || !chose.current) return;
    chose.current = false;
    el.querySelector<HTMLElement>('[aria-checked="true"]')?.focus();
  }, []);
  const shown = wantsCode ? "code" : "services";
  const choose = (view: "services" | "code") => {
    // The switch also reports a click on the view that is open.
    if (view === shown) return;
    chose.current = true;
    editParams((p) => {
      for (const key of [...CODE_PARAMS, ...SERVICE_PARAMS, "view"]) p.delete(key);
      if (view === "code") p.set("view", "code");
    }, "push");
  };
  const switcher = services && (
    <div ref={bar}>
      <Segmented
        label={t("viewLabel")}
        value={shown}
        options={[
          { value: "services", label: t("viewServices") },
          { value: "code", label: t("viewCode") },
        ]}
        onChange={choose}
      />
    </div>
  );

  if (wantsCode) return <CodeMap repoId={repoId} switcher={switcher} />;
  // Which view opens is not known yet, so neither is drawn.
  if (isLoading) return <Waiting />;
  return services ? <ServicesView repoId={repoId} run={services} switcher={switcher} /> : <CodeMap repoId={repoId} />;
}
