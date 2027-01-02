import { useState } from "react";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ListSearch, ListSelect, ListToolbar } from "../../src/shared/list-toolbar.js";
import { Segmented } from "../../src/shared/segmented.js";

// jsdom has neither; Radix Select calls both when its menu opens.
beforeAll(() => {
  Element.prototype.scrollIntoView = vi.fn();
  Element.prototype.hasPointerCapture = vi.fn(() => false);
});

const LANGUAGES = [
  { value: "", label: "All languages" },
  { value: "Python", label: "Python", count: 1131 },
  { value: "Go", label: "Go", count: 486 },
];

function Bar({ onLanguage = vi.fn() }: { onLanguage?: (value: string) => void }) {
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState("recent");
  const [language, setLanguage] = useState("");
  return (
    <ListToolbar>
      <ListSearch label="Search repos" value={query} onChange={setQuery} />
      <Segmented
        variant="line"
        label="Sort"
        value={sort}
        onChange={setSort}
        options={[
          { value: "recent", label: "Recent" },
          { value: "stars", label: "Stars" },
          { value: "files", label: "Files", disabledReason: "No file counts yet" },
        ]}
      />
      <ListSelect
        label="Language"
        value={language}
        onChange={(v) => {
          setLanguage(v);
          onLanguage(v);
        }}
        options={LANGUAGES}
      />
    </ListToolbar>
  );
}

function choose(name: RegExp) {
  fireEvent.keyDown(screen.getByRole("combobox", { name: "Language" }), { key: "Enter" });
  fireEvent.keyDown(screen.getByRole("option", { name }), { key: "Enter" });
}

describe("ListSearch", () => {
  it("offers a clear button once there is text, which empties the field and keeps focus", () => {
    render(<Bar />);
    const field = screen.getByRole("searchbox", { name: "Search repos" });
    expect(screen.queryByRole("button", { name: "Clear search" })).toBeNull();

    fireEvent.change(field, { target: { value: "agent" } });
    fireEvent.click(screen.getByRole("button", { name: "Clear search" }));

    expect(field).toHaveValue("");
    expect(field).toHaveFocus();
    expect(screen.queryByRole("button", { name: "Clear search" })).toBeNull();
  });

  it("is a plain form field without a value", () => {
    render(<ListSearch label="Search repos" name="q" />);
    const field = screen.getByRole("searchbox", { name: "Search repos" });
    fireEvent.change(field, { target: { value: "agent" } });
    expect(field).toHaveValue("agent");
    expect(field).toHaveAttribute("name", "q");
  });
});

describe("ListSelect", () => {
  it("chooses an option, then clears it with an empty value", () => {
    const onLanguage = vi.fn();
    render(<Bar onLanguage={onLanguage} />);
    const trigger = screen.getByRole("combobox", { name: "Language" });
    expect(trigger).toHaveTextContent("All languages");

    choose(/Python/);
    expect(onLanguage).toHaveBeenLastCalledWith("Python");
    expect(trigger).toHaveTextContent(/^Python$/);

    choose(/All languages/);
    expect(onLanguage).toHaveBeenLastCalledWith("");
    expect(trigger).toHaveTextContent("All languages");
  });

  it("shows counts in the menu and marks the chosen option", () => {
    render(<Bar />);
    choose(/Go/);
    fireEvent.keyDown(screen.getByRole("combobox", { name: "Language" }), { key: "Enter" });
    expect(screen.getByRole("option", { name: /Python/ })).toHaveTextContent((1131).toLocaleString());
    expect(screen.getByRole("option", { name: /Go/ })).toHaveAttribute("data-state", "checked");
  });

  it("hides the focus ring after a pointer choice and keeps it for the keyboard", async () => {
    render(<Bar />);
    const trigger = screen.getByRole("combobox", { name: "Language" });

    choose(/Python/);
    await waitFor(() => expect(trigger).toHaveFocus());
    expect(trigger).not.toHaveClass("after:hidden");

    fireEvent.keyDown(trigger, { key: "Enter" });
    const go = screen.getByRole("option", { name: /Go/ });
    fireEvent.pointerDown(go, { pointerType: "mouse" });
    fireEvent.pointerUp(go, { pointerType: "mouse" });
    fireEvent.click(go);
    expect(trigger).toHaveTextContent("Go");
    await waitFor(() => expect(trigger).toHaveFocus());
    expect(trigger).toHaveClass("after:hidden");

    fireEvent.blur(trigger);
    expect(trigger).not.toHaveClass("after:hidden");
  });

  it("names a value that is not among the options", () => {
    render(<ListSelect label="Language" value="Zig" options={LANGUAGES} onChange={vi.fn()} />);
    expect(screen.getByRole("combobox", { name: "Language" })).toHaveTextContent("Zig");
  });
});

describe("Segmented on the bar", () => {
  it("moves the choice with the arrow keys and keeps one tab stop", () => {
    render(<Bar />);
    const recent = screen.getByRole("radio", { name: "Recent" });
    recent.focus();
    fireEvent.keyDown(recent, { key: "ArrowRight" });

    const stars = screen.getByRole("radio", { name: "Stars" });
    expect(stars).toHaveFocus();
    expect(stars).toBeChecked();
    expect(stars).toHaveAttribute("tabindex", "0");
    expect(recent).toHaveAttribute("tabindex", "-1");
  });

  it("reaches a disabled choice, with its reason, without choosing it", () => {
    render(<Bar />);
    const recent = screen.getByRole("radio", { name: "Recent" });
    recent.focus();
    fireEvent.keyDown(recent, { key: "ArrowLeft" });

    const files = screen.getByRole("radio", { name: /Files/ });
    expect(files).toHaveFocus();
    expect(files).toHaveAccessibleDescription(/No file counts yet/);
    expect(recent).toBeChecked();
  });
});
