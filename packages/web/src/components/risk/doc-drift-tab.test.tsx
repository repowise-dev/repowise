// @vitest-environment jsdom

import { render } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import { describe, expect, it, vi } from "vitest";
import { DEFAULT_DOC_DRIFT_LABELS, type DocDriftLabels } from "@repowise-dev/ui/doc-drift";
import enMessages from "../../../messages/en.json";
import zhMessages from "../../../messages/zh-CN.json";
import { useDocDriftLabels } from "./doc-drift-tab";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));

const SENTENCES = [
  "path",
  "link",
  "heading",
  "headingElsewhere",
  "command",
  "symbol",
  "other",
] as const;

/** Every string the view can print, with the names filled in. */
function Copy({ labels: l }: { labels: DocDriftLabels }) {
  const parts = { name: <code>N</code>, document: <code>D</code> };
  const { unavailable: _, suggestionBasis, kinds, looked, ...rest } = l;
  const plain = Object.values(rest).filter((v): v is string => typeof v === "string");
  return (
    <ul>
      {SENTENCES.map((s) => (
        <li key={s}>{l.sentence(s, parts)}</li>
      ))}
      <li>{l.definedIn(<code>P</code>, <code>C</code>)}</li>
      <li>{l.onlyDocument(<code>D</code>)}</li>
      {[
        l.summary(1, 1),
        l.summary(1200, 2),
        l.newSinceUpdate(3),
        l.showing(500, 1200),
        l.line(1634),
        l.fixOneNamed("a.md", 1634),
        ...plain,
        ...Object.values(kinds),
        ...Object.values(looked),
        ...Object.values(suggestionBasis),
      ].map((text, i) => (
        <li key={i}>{text}</li>
      ))}
    </ul>
  );
}

function FromCatalog() {
  return <Copy labels={useDocDriftLabels()} />;
}

function lines(locale: "en" | "zh-CN"): (string | null)[] {
  const { container } = render(
    <NextIntlClientProvider locale={locale} messages={locale === "en" ? enMessages : zhMessages}>
      <FromCatalog />
    </NextIntlClientProvider>,
  );
  return [...container.querySelectorAll("li")].map((li) => li.textContent).sort();
}

describe("doc drift copy", () => {
  it("says in English what the shared view says on its own", () => {
    const { container } = render(<Copy labels={DEFAULT_DOC_DRIFT_LABELS} />);
    const own = [...container.querySelectorAll("li")].map((li) => li.textContent).sort();
    expect(lines("en")).toEqual(own);
  });

  it("reads the zh-CN catalog, names in place", () => {
    const zh = lines("zh-CN");
    expect(zh).toContain("2 个文档中有 1,200 处引用与仓库不符");
    expect(zh).toContain("链接到标题 N，但 D 中没有这个标题");
    expect(zh).toContain("第 1634 行");
    expect(zh.filter((text) => !/[一-鿿]/.test(text ?? ""))).toEqual([]);
  });
});
