import { fireEvent, render, screen } from "@testing-library/react";
import { Wallet } from "lucide-react";
import { describe, expect, it } from "vitest";

import { FoldableItem } from "@/shared/ui/FoldableItem";

function item(defaultOpen: boolean) {
  return (
    <FoldableItem icon={Wallet} title="Use a sub-account" aside={<span>Binance</span>} defaultOpen={defaultOpen}>
      <p>The body</p>
    </FoldableItem>
  );
}

/** The body the header controls, found by its `aria-controls`: it stays in the document, so it can slide. */
function bodyOf(header: HTMLElement): HTMLElement {
  const body = document.getElementById(header.getAttribute("aria-controls") ?? "");
  expect(body, "the body the header controls").toBeInTheDocument();
  return body as HTMLElement;
}

/** Closed: no height, and out of reach of a screen reader and the keyboard, as the sidebar's groups are. */
function expectClosed(body: HTMLElement) {
  expect(body).toHaveClass("grid-rows-[0fr]");
  expect(body).toHaveAttribute("aria-hidden", "true");
  expect(body).toHaveAttribute("inert");
}

function expectOpen(body: HTMLElement) {
  expect(body).toHaveClass("grid-rows-[1fr]");
  expect(body).toHaveAttribute("aria-hidden", "false");
  expect(body).not.toHaveAttribute("inert");
}

describe("FoldableItem", () => {
  it("is closed by default: the header says so and the body is folded away", () => {
    render(item(false));

    const header = screen.getByRole("button", { name: /Use a sub-account/ });
    expect(header).toHaveAttribute("aria-expanded", "false");
    expectClosed(bodyOf(header));
  });

  it("starts open when asked, and the header controls the body", () => {
    render(item(true));

    const header = screen.getByRole("button", { name: /Use a sub-account/ });
    expect(header).toHaveAttribute("aria-expanded", "true");
    const body = bodyOf(header);
    expectOpen(body);
    expect(body).toContainElement(screen.getByText("The body"));
  });

  it("opens and closes on a click", () => {
    render(item(false));
    const header = screen.getByRole("button", { name: /Use a sub-account/ });

    fireEvent.click(header);
    expect(header).toHaveAttribute("aria-expanded", "true");
    expectOpen(bodyOf(header));

    fireEvent.click(header);
    expect(header).toHaveAttribute("aria-expanded", "false");
    expectClosed(bodyOf(header));
  });

  it("slides open and shut as the sidebar's groups do, and holds still when the reader asks for less motion", () => {
    render(item(false));
    const header = screen.getByRole("button", { name: /Use a sub-account/ });

    expect(bodyOf(header)).toHaveClass(
      "grid",
      "transition-[grid-template-rows]",
      "duration-200",
      "ease-out",
      "motion-reduce:transition-none",
    );
    const chevron = header.querySelector("svg:last-of-type");
    expect(chevron).toHaveClass("transition-transform", "duration-200", "motion-reduce:transition-none");
    expect(chevron).not.toHaveClass("rotate-180");
    fireEvent.click(header);
    expect(header.querySelector("svg:last-of-type")).toHaveClass("rotate-180");
  });

  it("keeps what sits beside the title inside the header, so it reads with it", () => {
    render(item(false));

    expect(screen.getByRole("button", { name: /Binance/ })).toBeInTheDocument();
  });
});
