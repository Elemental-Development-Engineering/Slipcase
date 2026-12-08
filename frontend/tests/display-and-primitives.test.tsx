import { useReducer } from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DisplaySheet } from "@/components/DisplaySheet";
import { ActiveFilterPill, FilterChip } from "@/components/ui/chip";
import { CoverTile } from "@/components/ui/cover-tile";
import { Sheet } from "@/components/ui/sheet";
import { SegmentedTabs } from "@/components/ui/tabs";
import {
  DEFAULT_DISPLAY_PREFERENCES,
  DisplayProvider,
  displayReducer,
  useDisplay,
  type DisplayAction,
} from "@/lib/display";

const storageKey = "slipcase.display.v1";
const root = document.documentElement;

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.removeItem(storageKey);
});

function mockSystemScheme(dark: boolean) {
  const query = Object.assign(new EventTarget(), { matches: dark });
  vi.stubGlobal("matchMedia", vi.fn(() => query));
  return (matches: boolean) => {
    query.matches = matches;
    act(() => {
      query.dispatchEvent(Object.assign(new Event("change"), { matches }));
    });
  };
}

type ModalState = { status: "closed" } | { status: "open" };
type ModalAction = { type: "open" } | { type: "close" };

function modalReducer(_state: ModalState, action: ModalAction): ModalState {
  return action.type === "open" ? { status: "open" } : { status: "closed" };
}

function DisplayHarness() {
  const { preferences, dispatch } = useDisplay();
  const [modal, send] = useReducer(modalReducer, { status: "closed" });
  return (
    <>
      <output aria-label="Saved preferences">{JSON.stringify(preferences)}</output>
      <button type="button" onClick={() => send({ type: "open" })}>Appearance</button>
      <button type="button" onClick={() => dispatch({ type: "set_library_view", libraryView: "list" })}>Use list</button>
      <button type="button" onClick={() => dispatch({ type: "toggle_sidebar" })}>Toggle sidebar</button>
      <DisplaySheet open={modal.status === "open"} onClose={() => send({ type: "close" })} />
    </>
  );
}

describe("display preferences", () => {
  it("reduces every action without mutating the starting preferences", () => {
    const initial = DEFAULT_DISPLAY_PREFERENCES;
    const actions: DisplayAction[] = [
      { type: "set_theme", theme: "amoled" },
      { type: "set_accent", accent: "plum" },
      { type: "set_library_view", libraryView: "compact" },
      { type: "toggle_sidebar" },
    ];
    const customized = actions.reduce(displayReducer, initial);
    expect(customized).toEqual({ theme: "amoled", accent: "plum", libraryView: "compact", sidebarCollapsed: true });
    expect(displayReducer(customized, { type: "toggle_sidebar" }).sidebarCollapsed).toBe(false);
    expect(displayReducer(customized, { type: "set_sidebar_collapsed", sidebarCollapsed: false })).toEqual({ ...customized, sidebarCollapsed: false });
    expect(displayReducer(customized, { type: "reset" })).toEqual(initial);
    expect(initial).toEqual({ theme: "system", accent: "teal", libraryView: "cozy", sidebarCollapsed: false });
  });

  it("validates stored fields independently and persists changes across mounts", async () => {
    const user = userEvent.setup();
    localStorage.setItem(storageKey, JSON.stringify({ theme: "sepia", accent: "forest", libraryView: [], sidebarCollapsed: "true" }));
    const setScheme = mockSystemScheme(false);
    const first = render(<DisplayProvider><DisplayHarness /></DisplayProvider>);

    expect(root).toHaveAttribute("data-theme", "light");
    expect(root).toHaveAttribute("data-accent", "forest");
    expect(root).not.toHaveClass("dark");
    expect(JSON.parse(localStorage.getItem(storageKey)!)).toEqual({ ...DEFAULT_DISPLAY_PREFERENCES, accent: "forest" });

    await user.click(screen.getByRole("button", { name: "Toggle sidebar" }));
    await user.click(screen.getByRole("button", { name: "Appearance" }));
    const dialog = within(screen.getByRole("dialog", { name: "Display preferences" }));
    const layouts = within(dialog.getByRole("group", { name: "Default library layout" }));
    expect(layouts.getByRole("button", { name: "Cozy grid", pressed: true })).toBeVisible();
    for (const [label, mode] of [["Compact grid", "compact"], ["Table", "table"], ["List", "list"]]) {
      await user.click(layouts.getByRole("button", { name: label, pressed: false }));
      expect(layouts.getByRole("button", { name: label, pressed: true })).toBeVisible();
      expect(JSON.parse(localStorage.getItem(storageKey)!)).toHaveProperty("libraryView", mode);
    }
    await user.click(dialog.getByRole("button", { name: "AMOLED" }));
    await user.click(dialog.getByRole("button", { name: "Indigo" }));
    expect(dialog.getByRole("button", { name: "Indigo" })).toHaveAttribute("aria-pressed", "true");
    expect(root).toHaveAttribute("data-theme", "amoled");
    expect(root).toHaveAttribute("data-accent", "indigo");
    expect(root).toHaveClass("dark");
    setScheme(true);
    expect(root).toHaveAttribute("data-theme", "amoled");
    const expected = { theme: "amoled", accent: "indigo", libraryView: "list", sidebarCollapsed: true };
    expect(JSON.parse(localStorage.getItem(storageKey)!)).toEqual(expected);

    first.unmount();
    render(<DisplayProvider><DisplayHarness /></DisplayProvider>);
    expect(screen.getByLabelText("Saved preferences")).toHaveTextContent(JSON.stringify(expected));
    expect(root).toHaveAttribute("data-theme", "amoled");
    expect(root).toHaveAttribute("data-accent", "indigo");
    await user.click(screen.getByRole("button", { name: "Appearance" }));
    await user.click(screen.getByRole("button", { name: "Reset to defaults" }));
    expect(root).toHaveAttribute("data-theme", "dark");
    expect(root).toHaveAttribute("data-accent", "teal");
    expect(JSON.parse(localStorage.getItem(storageKey)!)).toEqual(DEFAULT_DISPLAY_PREFERENCES);
  });

  it("follows live system scheme changes and recovers from malformed storage", () => {
    const setScheme = mockSystemScheme(true);
    localStorage.setItem(storageKey, "{");
    const { unmount } = render(<DisplayProvider><DisplayHarness /></DisplayProvider>);
    expect(root).toHaveAttribute("data-theme", "dark");
    expect(root).toHaveClass("dark");
    setScheme(false);
    expect(root).toHaveAttribute("data-theme", "light");
    expect(root).not.toHaveClass("dark");
    setScheme(true);
    expect(root).toHaveAttribute("data-theme", "dark");

    unmount();
    setScheme(false);
    expect(root).not.toHaveAttribute("data-theme");
    expect(root).not.toHaveAttribute("data-accent");
    expect(root).not.toHaveClass("dark");
  });

  it("applies preferences when storage is blocked", async () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("Unavailable"); });
    const write = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("Unavailable"); });
    const user = userEvent.setup();
    render(<DisplayProvider><DisplayHarness /></DisplayProvider>);
    expect(screen.getByLabelText("Saved preferences")).toHaveTextContent(JSON.stringify(DEFAULT_DISPLAY_PREFERENCES));
    await user.click(screen.getByRole("button", { name: "Appearance" }));
    await user.click(screen.getByRole("button", { name: "Slate Dark" }));
    expect(root).toHaveAttribute("data-theme", "dark");
    expect(write).toHaveBeenLastCalledWith(storageKey, JSON.stringify({ ...DEFAULT_DISPLAY_PREFERENCES, theme: "dark" }));
  });

  it("provides safe defaults outside a provider", async () => {
    const user = userEvent.setup();
    render(<DisplayHarness />);
    await user.click(screen.getByRole("button", { name: "Use list" }));
    expect(screen.getByLabelText("Saved preferences")).toHaveTextContent(JSON.stringify(DEFAULT_DISPLAY_PREFERENCES));
    expect(root).not.toHaveAttribute("data-theme");
  });
});

function SheetHarness({ autofocus = true }: { autofocus?: boolean }) {
  const [modal, send] = useReducer(modalReducer, { status: "closed" });
  return (
    <>
      <button type="button" onClick={() => send({ type: "open" })}>Open sheet</button>
      <Sheet
        open={modal.status === "open"}
        onClose={() => send({ type: "close" })}
        title="Filters"
        description="Narrow the library."
        footer={<button type="button">Apply</button>}
      >
        <input aria-label="Search" data-autofocus={autofocus ? "" : undefined} />
        <button type="button" disabled>Unavailable</button>
      </Sheet>
    </>
  );
}

describe("Sheet", () => {
  it("focuses the marked control, wraps Tab in both directions, and restores focus on Escape", async () => {
    const user = userEvent.setup();
    render(<SheetHarness />);
    const opener = screen.getByRole("button", { name: "Open sheet" });
    await user.click(opener);
    const dialog = screen.getByRole("dialog", { name: "Filters", description: "Narrow the library." });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(within(dialog).getByRole("textbox", { name: "Search" })).toHaveFocus();
    await user.tab();
    expect(within(dialog).getByRole("button", { name: "Apply" })).toHaveFocus();
    await user.tab();
    expect(within(dialog).getByRole("button", { name: "Close" })).toHaveFocus();
    await user.tab({ shift: true });
    expect(within(dialog).getByRole("button", { name: "Apply" })).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(dialog).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
  });

  it("defaults to the first control and supports closing via button or backdrop", async () => {
    const user = userEvent.setup();
    render(<SheetHarness autofocus={false} />);
    const opener = screen.getByRole("button", { name: "Open sheet" });
    await user.click(opener);
    const close = screen.getByRole("button", { name: "Close" });
    expect(close).toHaveFocus();
    await user.click(close);
    expect(opener).toHaveFocus();

    await user.click(opener);
    const dialog = screen.getByRole("dialog", { name: "Filters" });
    await user.click(dialog);
    expect(dialog).toBeInTheDocument();
    await user.click(dialog.parentElement!);
    expect(dialog).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
  });
});

it("selects SegmentedTabs by click and roves focus with arrows, Home and End", async () => {
  const items = [{ id: "all", label: "All" }, { id: "books", label: "Books", count: 0 }, { id: "films", label: "Films", dot: true }] as const;
  type Tab = (typeof items)[number]["id"];
  function TabsHarness() {
    const [tab, setTab] = useReducer((_current: Tab, next: Tab) => next, "all" as Tab);
    return <SegmentedTabs items={items} value={tab} onChange={setTab} ariaLabel="Media" idPrefix="media" />;
  }
  const user = userEvent.setup();
  render(<TabsHarness />);
  const tablist = within(screen.getByRole("tablist", { name: "Media" }));
  const all = tablist.getByRole("tab", { name: "All" });
  const books = tablist.getByRole("tab", { name: "Books 0" });
  const films = tablist.getByRole("tab", { name: "Films" });
  expect(all).toHaveAttribute("aria-selected", "true");
  expect(books).toHaveAttribute("tabindex", "-1");
  expect(books).toHaveAttribute("id", "media-books");
  expect(books).not.toHaveAttribute("aria-controls");
  await user.click(books);
  expect(books).toHaveAttribute("aria-selected", "true");
  await user.keyboard("{ArrowRight}");
  expect(films).toHaveFocus();
  await user.keyboard("{ArrowRight}");
  expect(all).toHaveFocus();
  await user.keyboard("{ArrowLeft}");
  expect(films).toHaveFocus();
  await user.keyboard("{Home}");
  expect(all).toHaveFocus();
  await user.keyboard("{End}");
  expect(films).toHaveFocus();
  expect(films).toHaveAttribute("aria-selected", "true");
});

it("pairs each SegmentedTabs button with its panel when a prefix is supplied", () => {
  const items = [{ id: "books", label: "Books" }, { id: "films", label: "Films" }];
  render(
    <>
      <SegmentedTabs items={items} value="books" onChange={vi.fn()} ariaLabel="Media" idPrefix="tab" panelIdPrefix="panel" />
      {items.map(({ id }) => <div key={id} role="tabpanel" id={`panel-${id}`} aria-labelledby={`tab-${id}`} />)}
    </>,
  );
  for (const { id, label } of items) {
    const panel = screen.getByRole("tabpanel", { name: label });
    expect(panel).toHaveAttribute("id", `panel-${id}`);
    expect(screen.getByRole("tab", { name: label })).toHaveAttribute("aria-controls", panel.id);
  }
});

describe("CoverTile", () => {
  const title = "The Left Hand of Darkness";
  const cover = { image_id: "id-1", url_320: "/api/v1/images/id-1/320?v=2", width: 320, height: 480 };

  it("replaces the provisional fallback with a loaded same-origin cover", () => {
    render(<CoverTile title={title} type="BOOK" cover={cover} />);
    const image = screen.getByAltText(`${title} cover`);
    expect(image).toHaveAttribute("src", cover.url_320);
    expect(image).toHaveAttribute("width", "320");
    expect(image).toHaveAttribute("height", "480");
    fireEvent.load(image);
    expect(screen.getByRole("img", { name: `${title} cover` })).toBeVisible();
    expect(screen.queryByText(title)).not.toBeInTheDocument();
  });

  it("keeps a link's name limited to its visible title with a decorative cover", () => {
    const linkedCover = () => (
      <a href="/works/book">
        <CoverTile title={title} type="BOOK" cover={cover} className="linked-cover" decorative />
        {title}
      </a>
    );
    const { container, rerender } = render(linkedCover());
    expect(container.querySelector(".linked-cover")).toHaveAttribute("aria-hidden", "true");
    const image = screen.getByAltText("");
    expect(image).toHaveAttribute("alt", "");
    expect(screen.getByRole("link")).toHaveAccessibleName(title);
    fireEvent.load(image);
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
    expect(screen.getByRole("link")).toHaveAccessibleName(title);

    rerender(<a href="/works/book"><CoverTile title={title} type="BOOK" decorative />{title}</a>);
    expect(screen.getByText("Book")).toBeInTheDocument();
    expect(screen.getByRole("link")).toHaveAccessibleName(title);
  });

  it("falls back on error and retries when the cover changes", () => {
    const props = { title, type: "BOOK" as const, creator: "Ursula K. Le Guin", year: 1969 };
    const { rerender } = render(<CoverTile {...props} cover={cover} />);
    fireEvent.error(screen.getByAltText(`${title} cover`));
    expect(screen.queryByAltText(`${title} cover`)).not.toBeInTheDocument();
    expect(screen.getByText("Book")).toBeVisible();
    expect(screen.getByText(title)).toBeVisible();
    expect(screen.getByText(props.creator)).toBeVisible();
    expect(screen.getByText(props.year)).toBeVisible();
    const firstPalette = screen.getByText("Book").parentElement?.getAttribute("style");

    rerender(<CoverTile {...props} cover={{ ...cover, url_320: "/api/v1/images/id-1/320?v=3" }} />);
    fireEvent.error(screen.getByAltText(`${title} cover`));
    expect(screen.getByText("Book").parentElement).toHaveAttribute("style", firstPalette);
  });

  it.each([
    null, "https://example.test/cover.png", "//example.test/cover.png", "//localhost:3000/cover.png",
    "data:image/png;base64,AAAA", "javascript:alert(1)", "/api/..//example.test/cover.png",
    "/\\example.test/cover.png", "api/cover.png",
  ])("uses the archival cover for an invalid or missing path (%s)", (url_320) => {
    render(<CoverTile title={title} type="BOOK" cover={{ ...cover, url_320 }} />);
    expect(screen.queryByAltText(`${title} cover`)).not.toBeInTheDocument();
    expect(screen.getByText(title)).toBeVisible();
  });
});

it("exposes filter chips as toggle and remove buttons", async () => {
  const toggle = vi.fn();
  const remove = vi.fn();
  const user = userEvent.setup();
  render(<><FilterChip active onClick={toggle}>Owned</FilterChip><ActiveFilterPill label="Owned" onRemove={remove} /></>);
  const chip = screen.getByRole("button", { name: "Owned", pressed: true });
  await user.click(chip);
  await user.click(screen.getByRole("button", { name: "Remove Owned filter" }));
  expect(toggle).toHaveBeenCalledOnce();
  expect(remove).toHaveBeenCalledOnce();
});
