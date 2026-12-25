import { describe, expect, it } from "vitest";
import { firstSentence, pastEnd, splitNames } from "./work-items";

describe("splitNames", () => {
  it("cuts at each repository's first mention, and only at whole names", () => {
    expect(splitNames("api-docs explain api. The api is old, web.config is not web.", ["api", "web"])).toEqual([
      { text: "api-docs explain " },
      { text: "api", repo: "api" },
      { text: ". The api is old, web.config is not " },
      { text: "web", repo: "web" },
      { text: "." },
    ]);
  });

  it("takes the longer of two names that start alike, and names next to Chinese text", () => {
    expect(splitNames("`shop-ui` 调用api服务", ["shop", "shop-ui", "api"])).toEqual([
      { text: "shop-ui", repo: "shop-ui" },
      { text: " 调用" },
      { text: "api", repo: "api" },
      { text: "服务" },
    ]);
  });
});

it("names a window's end only when it is past", () => {
  expect(pastEnd(new Date().toISOString())).toBeNull();
  expect(pastEnd("2023-12-05T10:00:00Z")).toBe("Dec 5, 2023");
  expect(pastEnd(null)).toBeNull();
});

describe("firstSentence", () => {
  it("keeps the first sentence, not a version's first dot", () => {
    expect(firstSentence("Runs on Node 20.1 today. More.")).toBe("Runs on Node 20.1 today.");
    expect(firstSentence("这是一个服务。还有更多。")).toBe("这是一个服务。");
    expect(firstSentence("Supports Python 3.9. More.")).toBe("Supports Python 3.9.");
    expect(firstSentence("A tool, e.g. for React. More.")).toBe("A tool, e.g. for React.");
    expect(firstSentence("No full stop")).toBe("No full stop");
  });
});
