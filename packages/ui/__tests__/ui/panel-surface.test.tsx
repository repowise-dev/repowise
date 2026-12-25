import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { Dialog, DialogContent, DialogTitle } from "../../src/ui/dialog.js";
import { Popover, PopoverContent, PopoverTrigger } from "../../src/ui/popover.js";
import { Sheet, SheetContent, SheetTitle } from "../../src/ui/sheet.js";

const CSS = readFileSync(join(__dirname, "../../styles/globals.css"), "utf8");
const utility = (name: string) => CSS.match(new RegExp(`@utility ${name} \\{([^}]*)\\}`))?.[1] ?? "";

describe("floating panels", () => {
  it("set the wells and fields of what they hold, for the ground they sit on", () => {
    render(
      <>
        <Dialog open><DialogContent aria-describedby={undefined}><DialogTitle>dialog</DialogTitle></DialogContent></Dialog>
        <Sheet open><SheetContent aria-describedby={undefined}><SheetTitle>sheet</SheetTitle></SheetContent></Sheet>
        <Popover open><PopoverTrigger>open</PopoverTrigger><PopoverContent data-testid="popover">x</PopoverContent></Popover>
      </>,
    );
    const panel = (text: string) => screen.getByText(text).closest("[role=dialog]")!.className;
    expect(panel("dialog")).toMatch(/\bpanel-overlay\b/);
    expect(panel("sheet")).toMatch(/\bpanel-surface\b/);
    expect(screen.getByTestId("popover").className).toMatch(/\bpanel-overlay\b/);
  });

  it("have one definition each", () => {
    expect(utility("panel-overlay")).toContain("--color-bg-inset: var(--color-bg-inset-on-overlay)");
    expect(utility("panel-overlay")).toContain("--color-bg-elevated: var(--color-bg-elevated-on-overlay)");
    expect(utility("panel-surface")).toContain("--color-bg-inset: var(--color-bg-inset-on-surface)");
    expect(utility("panel-surface")).toContain("--color-bg-elevated: var(--color-bg-elevated-on-surface)");
    expect(utility("panel-contents")).toContain("--color-field-bg: transparent");
  });
});
