import type { InterfaceScreenId } from "../lib/ui-machines";

function paths(id: InterfaceScreenId) {
  return {
    desktopDark: `/screenshots/${id}-desktop-dark.webp`,
    desktopLight: `/screenshots/${id}-desktop-light.webp`,
    phoneDark: `/screenshots/${id}-phone-dark.webp`,
    phoneLight: `/screenshots/${id}-phone-light.webp`,
  } as const;
}

type Screenshot = ReturnType<typeof paths> & {
  id: InterfaceScreenId;
  num: string;
  tabLabel: string;
  title: string;
  route: string;
  summary: string;
  highlights: readonly [string, string, string?];
  desktopAlt: string;
  phoneAlt: string;
};

export const screenshots = [
  {
    id: "home", num: "01", tabLabel: "Home", title: "Pick up where you left off",
    route: "/",
    summary: "See what’s in progress, browse the household’s latest additions, and jump straight to proposals waiting for review.",
    highlights: ["Continue shelf", "Recent additions", "Pending review"],
    ...paths("home"),
    desktopAlt: "Slipcase Home on desktop with catalog counts, a pending review banner, and shelves for current activity and recent additions.",
    phoneAlt: "Slipcase Home on a phone with a sideways-scrolling Continue shelf, recent covers, and fixed bottom navigation.",
  },
  {
    id: "library", num: "02", tabLabel: "Library", title: "Browse by cover, find the right copy",
    route: "/library",
    summary: "Books, films, and series share a cover grid. Switch views or narrow the collection by format and ownership.",
    highlights: ["Cover grid", "View switching", "Ownership filters"],
    ...paths("library"),
    desktopAlt: "Slipcase Library on desktop with a four-column cover grid, search, filters, and copy counts.",
    phoneAlt: "Slipcase Library on a phone with a two-column cover grid and search above the covers.",
  },
  {
    id: "work", num: "03", tabLabel: "Work", title: "Every edition has its place",
    route: "/works/the-amber-cartographer",
    summary: "The Amber Cartographer’s hardcover and ebook share one title page. See where each copy lives and who’s reading it.",
    highlights: ["Editions and copies", "Shelf locations", "Reading history"],
    ...paths("work"),
    desktopAlt: "The Amber Cartographer on desktop with its illustrated cover, hardcover and ebook holdings, and household reading history.",
    phoneAlt: "The Amber Cartographer on a phone with its cover, section tabs, and the hardcover and ebook listed under Ownership and shelves.",
  },
  {
    id: "scan", num: "04", tabLabel: "Scan", title: "Check a barcode at the shelf",
    route: "/scan",
    summary: "Use the camera or type a code. Slipcase shows the matched edition and existing copies before you add another.",
    highlights: ["Live camera", "Typed lookup", "Copy confirmation"],
    ...paths("scan"),
    desktopAlt: "Desktop Scan with a live camera viewfinder and a drawer showing the owned hardcover of The Amber Cartographer.",
    phoneAlt: "Phone Scan with a camera viewfinder above a bottom sheet confirming that the hardcover is already owned.",
  },
  {
    id: "activity", num: "05", tabLabel: "Activity", title: "A journal for each person",
    route: "/activity",
    summary: "Switch household profiles to see what each person is reading, watching, or planning, alongside completed sessions and rereads.",
    highlights: ["Household profiles", "Reading and watching", "Session timeline"],
    ...paths("activity"),
    desktopAlt: "Desktop Activity with household profile pills, three summary counts, and Maya’s current reading and viewing cards side by side.",
    phoneAlt: "Phone Activity with household profile pills and stacked cards for Maya’s current book and series.",
  },
  {
    id: "review", num: "06", tabLabel: "Review", title: "See the evidence before deciding",
    route: "/review",
    summary: "Inspect an agent’s evidence and compare each proposed field before approving or rejecting the change.",
    highlights: ["Agent evidence", "Field-by-field diff", "Approve or reject"],
    ...paths("review"),
    desktopAlt: "Desktop proposal review comparing the current and proposed edition name and publisher, with evidence and decision buttons.",
    phoneAlt: "Phone proposal review showing ISBN evidence, stacked field comparisons, and Approve and Reject controls.",
  },
] as const satisfies readonly Screenshot[];
