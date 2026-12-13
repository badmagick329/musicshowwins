import type { ResultSource, Win } from "@/lib/api-shared";
import { cn } from "@/lib/utils";

function citation(source: ResultSource) {
  if (typeof source?.publisher !== "string" || !source.publisher.trim() || typeof source.url !== "string") return null;
  try {
    const url = new URL(source.url);
    if (url.protocol !== "https:" || url.username || url.password) return null;
    return { publisher: source.publisher.trim(), url: url.href };
  } catch {
    return null;
  }
}

export function ResultSources({ win, sources = win?.sources, className }: { win?: Win; sources?: ResultSource[]; className?: string }) {
  const citations = Array.isArray(sources) ? sources : [];
  const links = citations.map(citation).filter((link) => link !== null);
  const underReview = win?.review_status === "under_review";
  if (!citations.length && !underReview && !win?.online_only) return null;
  return (
    <div className={cn("mt-1 flex min-w-0 flex-wrap items-center gap-x-3 text-xs text-muted-foreground", className)}>
      {win?.online_only && <span>Online-only award</span>}
      {underReview && <span>Result under review</span>}
      {links.map(({ publisher, url }) => (
        <a key={url} className="compact-link-target min-w-0 wrap-anywhere font-semibold text-link-pink underline underline-offset-2"
          href={url} target="_blank" rel="noopener noreferrer" aria-label={`Result source from ${publisher} (opens in a new tab)`}>
          {publisher} ↗
        </a>
      ))}
      {citations.length > 0 && !links.length && <span>Source link unavailable</span>}
    </div>
  );
}
