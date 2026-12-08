import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { apiError, loggedIn, mockApi, renderApp } from "./helpers";
import { page, workSummary } from "./fixtures";

// M8-07: the keyboard affordances of the shell and the add form. The browser-level versions (real Tab
// order, focus rings, three engines) are in e2e/keyboard.spec.ts; these pin the logic in jsdom.

describe("skip link", () => {
  it("is the first link, points at the main landmark and moves focus into it", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/search": { body: page([workSummary()]) } });
    const user = userEvent.setup();
    renderApp("/library");
    const skip = await screen.findByRole("link", { name: "Skip to content" });
    expect(skip).toHaveAttribute("href", "#main");
    expect(document.querySelector("a")).toBe(skip); // first in the tab order
    await user.click(skip);
    expect(screen.getByRole("main")).toHaveFocus();
  });

  it("leaves the router's URL alone", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/search": { body: page([workSummary()]) } });
    const user = userEvent.setup();
    renderApp("/library");
    await user.click(await screen.findByRole("link", { name: "Skip to content" }));
    await waitFor(() => expect(screen.getByRole("main")).toHaveFocus());
    expect(window.location.hash).toBe("");
  });
});

describe("add form", () => {
  it("opens and closes optional details from the keyboard", async () => {
    mockApi(loggedIn);
    const user = userEvent.setup();
    renderApp("/add");
    const section = await screen.findByRole("button", { name: /^Edition & series details/ });
    section.focus();
    await user.keyboard("{Enter}");
    expect(section).toHaveAttribute("aria-expanded", "true");
    await user.tab();
    expect(screen.getByLabelText(/Year first published/)).toHaveFocus();
    await user.tab({ shift: true });
    await user.keyboard(" ");
    expect(section).toHaveAttribute("aria-expanded", "false");
    expect(section).toHaveFocus();
  });

  it("moves focus to the first field with a problem after a failed save", async () => {
    mockApi({
      ...loggedIn,
      "POST /api/v1/catalog-entries": apiError(422, "VALIDATION_FAILED", "Invalid", {
        errors: [{ loc: ["body", "work", "title"], code: "string_too_short", message: "Enter a title." }],
      }),
    });
    const user = userEvent.setup();
    renderApp("/add");
    await user.click(await screen.findByRole("button", { name: "Save" }));
    const title = await screen.findByLabelText("Title");
    await waitFor(() => expect(title).toHaveAttribute("aria-invalid", "true"));
    expect(title).toHaveFocus();
  });
});
