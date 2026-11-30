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

describe("FoldableItem", () => {
  it("is closed by default: the header says so and the body is not shown", () => {
    render(item(false));

    const header = screen.getByRole("button", { name: /Use a sub-account/ });
    expect(header).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("The body")).not.toBeInTheDocument();
  });

  it("starts open when asked, and the header controls the body", () => {
    render(item(true));

    const header = screen.getByRole("button", { name: /Use a sub-account/ });
    expect(header).toHaveAttribute("aria-expanded", "true");
    const body = screen.getByText("The body").parentElement as HTMLElement;
    expect(header.getAttribute("aria-controls")).toBe(body.id);
    expect(body.id).not.toBe("");
  });

  it("opens and closes on a click", () => {
    render(item(false));
    const header = screen.getByRole("button", { name: /Use a sub-account/ });

    fireEvent.click(header);
    expect(header).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("The body")).toBeInTheDocument();

    fireEvent.click(header);
    expect(header).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("The body")).not.toBeInTheDocument();
  });

  it("keeps what sits beside the title inside the header, so it reads with it", () => {
    render(item(false));

    expect(screen.getByRole("button", { name: /Binance/ })).toBeInTheDocument();
  });
});
