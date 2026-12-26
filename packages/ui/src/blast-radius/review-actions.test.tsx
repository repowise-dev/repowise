import { act, renderHook } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { useReviewPrompts } from "./review-actions";

it("stops saying Copied once the prompt it copied has changed", async () => {
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: vi.fn(async () => {}) } });
  const { result, rerender } = renderHook(({ text }) => useReviewPrompts(() => text), { initialProps: { text: "one" } });
  const buttons = render(<>{result.current.buttons}</>);
  await act(async () => screen.getByRole("button", { name: "Copy test prompt" }).click());
  buttons.unmount();
  const words = () => {
    const panel = render(<>{result.current.panel}</>);
    const text = panel.container.textContent;
    panel.unmount();
    return text;
  };
  expect(words()).toContain("Copied. Paste it into your agent.");
  rerender({ text: "two" });
  expect(words()).toContain("Ready to copy.");
});
