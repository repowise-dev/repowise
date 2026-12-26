import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { FileCardDialog } from "../../src/shared/file-card";

const props = { open: true, onOpenChange: vi.fn() };

describe("FileCardDialog", () => {
  it("leads with the finding that opened it", () => {
    render(
      <FileCardDialog
        {...props}
        data={{
          file_path: "src/app/auth.py",
          finding: { label: "eval_call", severity: "high", line: "~12", note: "unconfirmed", snippet: "eval(x)" },
          security: { findings_count: 1 },
        }}
      />,
    );
    expect(screen.getByRole("dialog", { name: /auth\.py/ })).toBeInTheDocument();
    const finding = screen.getByRole("heading", { name: "eval_call" });
    expect(screen.getByText("line ~12, unconfirmed")).toBeInTheDocument();
    expect(screen.getByText("eval(x)")).toBeInTheDocument();
    const fact = screen.getByText("1 finding");
    expect(finding.compareDocumentPosition(fact) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("makes the prompt the one button when the host has one", () => {
    const onCopyPrompt = vi.fn();
    render(
      <FileCardDialog
        {...props}
        data={{ file_path: "a.py" }}
        links={{ file: "/f", graph: "/g" }}
        onCopyPrompt={onCopyPrompt}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Copy prompt" }));
    expect(onCopyPrompt).toHaveBeenCalledOnce();
    expect(screen.getByRole("link", { name: "Open file page" })).toHaveAttribute("href", "/f");
    expect(screen.getByRole("link", { name: "Graph" })).toHaveAttribute("href", "/g");
  });
});
