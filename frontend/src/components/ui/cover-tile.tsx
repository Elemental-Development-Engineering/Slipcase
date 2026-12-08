import { useReducer } from "react";
import { sameOriginImageSrc } from "@/lib/api/images";
import type { WorkType } from "@/lib/api/types";
import { labelOf, WORK_TYPES } from "@/lib/labels";
import { cn } from "@/lib/utils";

type CoverTileProps = {
  title: string;
  type: WorkType;
  cover?: { image_id: string; url_320: string | null; width: number | null; height: number | null } | null;
  creator?: string | null;
  year?: number | null;
  size?: "xs" | "sm" | "md" | "lg";
  decorative?: boolean;
  className?: string;
};

const coverSizes = {
  xs: { tile: "w-12", title: "text-[9px]", details: "text-[8px]" },
  sm: { tile: "w-20", title: "text-xs", details: "text-[9px]" },
  md: { tile: "w-32", title: "text-base", details: "text-[11px]" },
  lg: { tile: "w-48", title: "text-2xl", details: "text-sm" },
} as const;

const clothPalettes = [
  { backgroundColor: "#163f42", color: "#e7f4ec" },
  { backgroundColor: "#663228", color: "#fff1e4" },
  { backgroundColor: "#35395c", color: "#f1ecff" },
  { backgroundColor: "#2f4736", color: "#edf4db" },
  { backgroundColor: "#55374c", color: "#faedf5" },
  { backgroundColor: "#584327", color: "#fbefd7" },
] as const;

function clothFor(key: string) {
  let hash = 0;
  for (let i = 0; i < key.length; i++) hash = Math.imul(31, hash) + key.charCodeAt(i);
  return clothPalettes[(hash >>> 0) % clothPalettes.length]!;
}

function coverSrc(raw: string | null | undefined): string | undefined {
  if (!raw?.startsWith("/") || raw.startsWith("//") || /[\\\t\r\n]/.test(raw)) return undefined;
  return sameOriginImageSrc(raw);
}

type CoverState = { status: "loading" } | { status: "loaded" } | { status: "fallback" };
type CoverAction = { type: "load" } | { type: "error" };

function coverReducer(state: CoverState, action: CoverAction): CoverState {
  if (state.status === "fallback") return state;
  return action.type === "load" ? { status: "loaded" } : { status: "fallback" };
}

function CoverFace({ title, type, cover, creator, year, size = "md", decorative, src }: CoverTileProps & { src: string | undefined }) {
  const [state, dispatch] = useReducer(coverReducer, { status: src ? "loading" : "fallback" });
  const { title: titleSize, details } = coverSizes[size];
  return (
    <>
      {state.status !== "loaded" && (
        <div
          style={clothFor(`${type}:${title}`)}
          className={cn("sc-cover-sheen absolute inset-0 flex flex-col justify-between gap-0.5 py-[10%] pr-[8%] pl-[14%] leading-tight", details)}
        >
          <span className="truncate font-medium uppercase">{labelOf(WORK_TYPES, type)}</span>
          <div className="min-w-0">
            <span className={cn("line-clamp-2 font-serif leading-tight font-semibold wrap-anywhere", titleSize)} title={title}>{title}</span>
            {creator && <span className="block truncate" title={creator}>{creator}</span>}
          </div>
          {year != null && <span className="tabular-nums">{year}</span>}
        </div>
      )}
      {src && state.status !== "fallback" && (
        <img
          src={src}
          alt={decorative ? "" : `${title} cover`}
          aria-hidden={state.status === "loading" || undefined}
          width={cover?.width ?? undefined}
          height={cover?.height ?? undefined}
          loading="lazy"
          decoding="async"
          onLoad={() => dispatch({ type: "load" })}
          onError={() => dispatch({ type: "error" })}
          className={cn("absolute inset-0 size-full object-cover", state.status === "loading" && "opacity-0")}
        />
      )}
    </>
  );
}

export function CoverTile({ size = "md", decorative, className, ...props }: CoverTileProps) {
  const src = coverSrc(props.cover?.url_320);
  return (
    <div
      aria-hidden={decorative || undefined}
      className={cn("relative aspect-2/3 max-w-full shrink-0 overflow-hidden rounded-lg bg-muted shadow-xs ring-1 ring-border", coverSizes[size].tile, className)}
    >
      <CoverFace key={JSON.stringify([props.cover?.image_id, src])} {...props} size={size} decorative={decorative} src={src} />
    </div>
  );
}
