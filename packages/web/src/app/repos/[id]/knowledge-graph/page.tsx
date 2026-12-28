"use client";

/**
 * Knowledge Graph: `/repos/[id]/knowledge-graph`. A repository that runs as
 * several connected services opens on those services, and every other one on
 * its code, with a switch when some of its parts are connected. Which it is
 * comes from the server (`services_first`), never from what the page counts.
 */

import { use, useCallback, useEffect, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { useTranslations } from "next-intl";
import { useSearchParams } from "next/navigation";
import { PageShell } from "@repowise-dev/ui/shared/page-shell";
import { Segmented } from "@repowise-dev/ui/shared/segmented";
import { Skeleton } from "@repowise-dev/ui/ui/skeleton";
import { useUrlParams } from "@/lib/hooks/use-url-params";
import { useZoomMap } from "@/lib/hooks/use-graph";
import { useRepoRunView } from "@/lib/hooks/use-workspace";
import { CodeMap } from "./code-map";
import { VIEW_ICONS } from "@repowise-dev/ui/view-icons";

// Most repositories open on their code, so only those with a services view load it.
const ServicesView = dynamic(() => import("./services-view").then((m) => m.ServicesView), { loading: Waiting });

/** Params of each view; a link that names a place in one opens that view. */
const CODE_PARAMS = ["focus", "since", "window", "component"];
const SERVICE_PARAMS = ["node", "with", "system"];

/**
 * The run view is stored or kept, so it is nearly always here by then. When it
 * is not, the code graph is asked for beside it, so a repository that opens on
 * its code does not wait for one and then the other. Not asked for at once, as
 * it is megabytes that a repository opening on its services does not need.
 */
const RUN_VIEW_SOON_MS = 200;

type View = "services" | "code";

/** The view a link asks for: by name, or by a place in it. */
function viewAsked(params: { get(key: string): string | null; has(key: string): boolean }): View | null {
  const named = params.get("view");
  if (named === "services" || named === "code") return named;
  if (CODE_PARAMS.some((key) => params.has(key))) return "code";
  return SERVICE_PARAMS.some((key) => params.has(key)) ? "services" : null;
}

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
    <PageShell title={t("title")} icon={<VIEW_ICONS.knowledgeGraph />} maxWidth="wide">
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

  const services = run?.available && (run.services_first.show || run.services_first.offer) ? run : null;
  const first: View = services?.services_first.show ? "services" : "code";
  const asked = viewAsked(searchParams);
  const shown = asked ?? first;
  // Clearing the place a link named must not flip the page to the other view.
  const keep = services && asked && asked !== first && !searchParams.has("view") ? asked : null;
  useEffect(() => {
    if (keep) editParams((p) => p.set("view", keep), "replace");
  }, [keep, editParams]);
  // The two views are separate pages, so the switch is drawn anew, once the view has loaded, and has to be given its focus back.
  const chose = useRef(false);
  const bar = useCallback((el: HTMLDivElement | null) => {
    if (!el || !chose.current) return;
    chose.current = false;
    el.querySelector<HTMLElement>('[aria-checked="true"]')?.focus();
  }, []);
  const choose = (view: View) => {
    // The switch also reports a click on the view that is open.
    if (view === shown) return;
    chose.current = true;
    editParams((p) => {
      for (const key of [...CODE_PARAMS, ...SERVICE_PARAMS, "view"]) p.delete(key);
      if (view !== first) p.set("view", view);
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

  // Which view opens is not known yet, so neither is drawn.
  if (isLoading && asked !== "code") return <Waiting />;
  return services && shown === "services" ? <ServicesView repoId={repoId} run={services} switcher={switcher} /> : <CodeMap repoId={repoId} switcher={switcher} />;
}
