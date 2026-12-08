import { useId, useReducer, type ComponentProps, type ReactNode } from "react";
import { useLocation, useNavigate } from "react-router";
import { CoverTile } from "@/components/ui/cover-tile";
import { SegmentedTabs } from "@/components/ui/tabs";
import { variantSrc, type ImagesSummary } from "@/lib/api/images";

type TabItem<T extends string> = { id: T; label: string; count?: number; dot?: boolean };

export function useDetailTabs<T extends string>(items: readonly TabItem<T>[], defaultTab: T, ariaLabel: string) {
  const { search, hash } = useLocation();
  const navigate = useNavigate();
  const params = new URLSearchParams(search);
  const id = useId();
  const requested = params.get("tab");
  const tab = items.find((item) => item.id === requested)?.id ?? defaultTab;
  const tabId = `${id}-tab`;
  const panelId = `${id}-panel`;

  function select(next: T) {
    if (next === tab) return;
    const updated = new URLSearchParams(search);
    if (next === defaultTab) updated.delete("tab");
    else updated.set("tab", next);
    void navigate({ search: updated.toString(), hash }, { preventScrollReset: true });
  }

  return {
    tab,
    jump(next: T) {
      document.getElementById(`${tabId}-${next}`)?.focus();
      select(next);
    },
    navigation: (
      <div className="sticky top-[53px] z-[9] -mx-1 bg-background px-1 py-1 md:top-0">
        <SegmentedTabs items={items} value={tab} onChange={select} ariaLabel={ariaLabel} idPrefix={tabId} panelIdPrefix={panelId} fit />
      </div>
    ),
    panel(next: T, children: ReactNode) {
      // Keep requests and drafts alive when users move between detail tabs.
      return (
        <div hidden={tab !== next} role="tabpanel" id={`${panelId}-${next}`} aria-labelledby={`${tabId}-${next}`} tabIndex={0} className="scroll-mt-32">
          <div className="flex min-w-0 flex-col gap-5">{children}</div>
        </div>
      );
    },
  };
}

type EditState<T> = { kind: "closed" } | { kind: "edit"; record: T; formKey: number };
type EditAction<T> = { type: "open"; record: T }
  | { type: "close"; from: EditState<T> }
  | { type: "reload"; from: EditState<T>; record: T };

function editReducer<T>(state: EditState<T>, action: EditAction<T>): EditState<T> {
  if (action.type === "open") return { kind: "edit", record: action.record, formKey: 0 };
  if (state.kind !== "edit" || action.from !== state) return state;
  return action.type === "close" ? { kind: "closed" } : { kind: "edit", record: action.record, formKey: state.formKey + 1 };
}

/** Keep the draft's base revision fixed until the user explicitly reloads it. */
export function useDetailEditor<T>(refetch: () => Promise<{ data?: T; isSuccess: boolean }>) {
  const [state, dispatch] = useReducer(editReducer<T>, { kind: "closed" });
  return {
    state,
    open: (record: T) => dispatch({ type: "open", record }),
    close: () => dispatch({ type: "close", from: state }),
    async reload() {
      const result = await refetch();
      if (result.isSuccess && result.data) dispatch({ type: "reload", from: state, record: result.data });
    },
  };
}

export function DetailPill({ children }: { children: ReactNode }) {
  return <span className="rounded-full border bg-card px-2 py-0.5 text-xs font-medium">{children}</span>;
}

type DetailCoverProps = Omit<ComponentProps<typeof CoverTile>, "size" | "cover" | "decorative"> & {
  images: ImagesSummary;
  fallback?: ComponentProps<typeof CoverTile>["cover"];
  onOpen: () => void;
};

export function DetailCover({ images, fallback, onOpen, ...props }: DetailCoverProps) {
  const preferred = images.items.find((image) => image.id === images.cover_id && variantSrc(image, 320));
  const image = preferred ?? images.items.find((item) => variantSrc(item, 320));
  const cover = image ? { image_id: image.id, url_320: variantSrc(image, 320) ?? null, width: image.width, height: image.height } : fallback;

  return (
    <div className="relative shrink-0 self-start">
      <CoverTile {...props} cover={cover} size="md" decorative className="w-20 sm:w-32" />
      <button
        type="button"
        aria-label="Open photos"
        onClick={onOpen}
        className="absolute inset-0 min-h-11 min-w-11 rounded-lg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
      />
    </div>
  );
}
