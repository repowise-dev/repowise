// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { render } from "@testing-library/react";
import { HeadingHashScroll } from "./heading-hash-scroll";

describe("HeadingHashScroll", () => {
  afterEach(() => {
    window.history.replaceState(null, "", "/");
    document.body.innerHTML = "";
  });

  function heading(id: string, tag = "h2") {
    const h = document.createElement(tag);
    h.id = id;
    h.scrollIntoView = vi.fn();
    document.body.appendChild(h);
    return h;
  }

  it("scrolls to the heading the hash names once it mounts", () => {
    const h = heading("refunds");
    window.history.replaceState(null, "", "/repos/1/files/docs/payments.md#refunds");
    render(<HeadingHashScroll />);
    expect(h.scrollIntoView).toHaveBeenCalledOnce();
  });

  it("follows a later hash change", () => {
    const h = heading("chargebacks");
    render(<HeadingHashScroll />);
    expect(h.scrollIntoView).not.toHaveBeenCalled();
    window.location.hash = "chargebacks";
    window.dispatchEvent(new HashChangeEvent("hashchange"));
    expect(h.scrollIntoView).toHaveBeenCalledOnce();
  });

  it("finds a heading whose rendered id keeps the hyphen runs the section slug collapses", () => {
    const h = heading("setup---linux");
    window.history.replaceState(null, "", "/repos/1/files/docs/install.md#setup-linux");
    render(<HeadingHashScroll />);
    expect(h.scrollIntoView).toHaveBeenCalledOnce();
  });

  it("leaves an element that is not a heading alone", () => {
    const el = heading("refunds", "div");
    window.history.replaceState(null, "", "/repos/1/files/docs/payments.md#refunds");
    render(<HeadingHashScroll />);
    expect(el.scrollIntoView).not.toHaveBeenCalled();
  });
});
