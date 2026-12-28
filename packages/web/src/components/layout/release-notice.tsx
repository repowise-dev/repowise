"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import {
  ReleaseNotice as SharedReleaseNotice,
  releaseNoticeDismissed,
  type ReleaseNoticeProps,
} from "@repowise-dev/ui/shared/release-notice";
import { usedBefore } from "@/lib/release-moment";

/** The shared release notice, for browsers that used repowise before that
 *  release. Someone new to repowise has nothing to compare it with. */
export function ReleaseNotice(props: ReleaseNoticeProps & { version: string }) {
  const { version } = props;
  const [show, setShow] = useState(false);
  useEffect(() => setShow(usedBefore(version)), [version]);
  return show ? <SharedReleaseNotice {...props} /> : null;
}

/** The pages the latest minor changed most, and that release. Replace both with
 *  each minor, and the words in `shell.pageNotices`. */
const PAGES_VERSION = "0.66.0";
type NoticePage = "review" | "overview" | "docs" | "systemMap";

/** One line on what is new on this page, for the pages a release highlights. */
export function PageReleaseNotice({ page, className }: { page: NoticePage; className?: string }) {
  const t = useTranslations("shell.pageNotices");
  const tc = useTranslations("common");
  return (
    <ReleaseNotice
      id={`page-${page}`}
      version={PAGES_VERSION}
      title={t(`${page}.title`)}
      detail={t(`${page}.detail`)}
      detailLabel={t("more")}
      hideLabel={t("less")}
      dismissLabel={tc("dismiss")}
      className={className}
    >
      {t(`${page}.line`)}
    </ReleaseNotice>
  );
}

/** Whether the page opened with its notice up, so another tip can wait until
 *  the visit after it is closed. True until read, and it stays as read when the notice closes. */
export function usePageNoticeUp(page: NoticePage): boolean {
  const [up, setUp] = useState(true);
  useEffect(
    () => setUp(usedBefore(PAGES_VERSION) && !releaseNoticeDismissed(`page-${page}`, PAGES_VERSION)),
    [page],
  );
  return up;
}
