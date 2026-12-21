// @vitest-environment jsdom

import React from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

import { AskAnythingRow } from "./ask-anything-row";

const SUGGESTIONS = [
  { label: "Who knows a.py best?", prompt: "Who knows src/deep/a.py best, and why does it change so often?" },
  { label: "Why the latest decision?", prompt: 'Why did we decide "Use SQLite for the local store"?' },
  { label: "How has health moved?", prompt: "How has code health moved since the previous index?" },
];

afterEach(() => {
  cleanup();
  push.mockReset();
  window.localStorage.clear();
});

describe("AskAnythingRow", () => {
  it("shows two short suggestions, more on request, and sends the whole question", () => {
    render(<AskAnythingRow repoId="r1" suggestions={SUGGESTIONS} />);
    expect(screen.getByRole("button", { name: "Who knows a.py best?" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "How has health moved?" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "More" }));
    expect(screen.getByRole("button", { name: "How has health moved?" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Who knows a.py best?" }));
    expect(push).toHaveBeenCalledWith(`/repos/r1/chat?q=${encodeURIComponent(SUGGESTIONS[0]!.prompt)}`);
  });

  it("without a model keeps the question while the reader connects one, and offers what the index answers", () => {
    render(<AskAnythingRow repoId="r1" suggestions={SUGGESTIONS} canAsk={false} />);
    expect(screen.queryByRole("button", { name: "Who knows a.py best?" })).toBeNull();
    expect(screen.getByRole("link", { name: "Read the docs" }).getAttribute("href")).toBe("/repos/r1/docs");
    fireEvent.change(screen.getByLabelText("Ask a question about this codebase"), { target: { value: "Where is auth?" } });
    fireEvent.click(screen.getByRole("button", { name: "Connect a model" }));
    expect(push).toHaveBeenCalledWith("/repos/r1/settings/models");
    // Back on the Overview, the question is still there.
    cleanup();
    render(<AskAnythingRow repoId="r1" suggestions={SUGGESTIONS} />);
    expect((screen.getByLabelText("Ask a question about this codebase") as HTMLInputElement).value).toBe("Where is auth?");
    // Sending it spends the draft; a suggestion would not have.
    fireEvent.click(screen.getByRole("button", { name: "Who knows a.py best?" }));
    expect(window.localStorage.getItem("repowise:overview-ask:r1")).toBe("Where is auth?");
    fireEvent.click(screen.getByRole("button", { name: /^Ask/ }));
    expect(window.localStorage.getItem("repowise:overview-ask:r1")).toBeNull();
  });

  it("without a model and nothing typed, still goes to connect one", () => {
    render(<AskAnythingRow repoId="r1" suggestions={SUGGESTIONS} canAsk={false} />);
    fireEvent.click(screen.getByRole("button", { name: "Connect a model" }));
    expect(push).toHaveBeenCalledWith("/repos/r1/settings/models");
  });
});
