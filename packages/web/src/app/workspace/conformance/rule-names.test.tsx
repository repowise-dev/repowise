// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import { afterEach, describe, expect, it } from "vitest";
import type { ConformanceReport } from "@repowise-dev/api-client/types";
import messages from "../../../../messages/en.json";
import { RuleNames, emptyRules } from "./rule-names";

const report = (said: Partial<ConformanceReport>) => said as ConformanceReport;
const show = (said: Partial<ConformanceReport>) =>
  render(
    <NextIntlClientProvider locale="en" messages={messages}>
      <RuleNames report={report(said)} />
    </NextIntlClientProvider>,
  );

describe("the names in the rules", () => {
  afterEach(cleanup);

  it("says nothing when every name is right, or when an older report did not look", () => {
    expect(show({ empty_matchers: [], renamed_matchers: [], pattern_changes: [] }).container.innerHTML).toBe("");
    expect(show({ empty_matchers: null, renamed_matchers: null }).container.innerHTML).toBe("");
  });

  it("names a rule that matches no service, with the name it probably means", () => {
    show({ empty_matchers: [{ where: "Rule web !-> pay", matcher: "pay", suggestion: "payments" }] });
    const row = screen.getByRole("listitem");
    expect(row.textContent).toContain("pay matches no service. Did you mean payments?");
    expect(row.textContent).toContain("web !-> pay");
  });

  it("says what a renamed service is called now, and what the rule covers until then", () => {
    show({
      renamed_matchers: [
        { where: "Rule src !-> db", matcher: "src", suggestion: "cart", covers: "earlier", message: "Rule src !-> db: 'src' is now called 'cart'. Write the new name." },
      ],
    });
    const row = screen.getByRole("listitem");
    expect(row.textContent).toContain("src matches an earlier name of cart.");
    expect(screen.getByText("'src' is now called 'cart'. Write the new name.")).toBeTruthy();
  });

  it("says when a name could mean two services, and says a repeated rule once", () => {
    const one = { where: "Rule a -> a", matcher: "a", suggestion: "b", covers: "neither" as const, message: "Rule a -> a: it covers neither." };
    show({ renamed_matchers: [one, { ...one }] });
    expect(screen.getByRole("listitem").textContent).toContain("a could also mean b, which had this name before.");
  });

  it("says when a name could not be checked, and passes on what a pattern covers now", () => {
    show({ matchers_not_checked: "the last workspace update did not read billing", pattern_changes: ["The pattern 'api*' now also covers x."] });
    expect(screen.getByText("the last workspace update did not read billing")).toBeTruthy();
    expect(screen.getByText("The pattern 'api*' now also covers x.")).toBeTruthy();
  });

  it("counts rules, not names", () => {
    const where = "Rule a !-> b";
    expect(emptyRules(report({ empty_matchers: [{ where, matcher: "a" }, { where, matcher: "b" }] }))).toBe(1);
    expect(emptyRules(null)).toBe(0);
  });
});
