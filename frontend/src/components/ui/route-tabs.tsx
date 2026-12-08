import { useId, type ReactNode } from "react";
import { useUrlParams } from "@/lib/url-params";
import { SegmentedTabs } from "./tabs";

export function useRouteTabs<T extends string>(ids: readonly T[], defaultTab: T, anchoredTab?: T) {
  const [params, setParams] = useUrlParams();
  const id = useId();
  const requested = params.get("tab");
  const tab = anchoredTab ?? ids.find((value) => value === requested) ?? defaultTab;
  const tabId = `${id}-tab`;
  const panelId = `${id}-panel`;

  return {
    tab,
    navigation(items: readonly { id: T; label: string; count?: number }[], label: string, fit = false) {
      return (
        <SegmentedTabs items={items} value={tab} ariaLabel={label} idPrefix={tabId} panelIdPrefix={panelId} fit={fit}
          onChange={(next) => {
            if (next === tab) return;
            setParams((current) => {
              current.set("tab", next);
              return current;
            });
          }}
        />
      );
    },
    panel(value: T, children: ReactNode) {
      return (
        <div key={value} hidden={value !== tab} role="tabpanel" id={`${panelId}-${value}`} aria-labelledby={`${tabId}-${value}`} tabIndex={0} className="min-w-0">
          {children}
        </div>
      );
    },
  };
}
