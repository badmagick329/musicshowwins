import type { ResultSource, Win } from "@/lib/api-shared";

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

export function ResultSources({ sources, win }: { sources?: ResultSource[]; win?: Win }) {
  const links = Array.isArray(sources) ? sources.map(citation).filter((link) => link !== null) : [];
  const review = win?.review_status;
  if (!links.length && !review && !win?.online_only) return null;
  return (
    <div className="mt-1 flex min-w-0 flex-wrap items-center gap-x-3 text-xs text-muted-foreground">
      {win?.online_only && <span>Online-only award</span>}
      {review && <span>{review === "under_review" ? "Result under review" : review === "verified" ? "Verified" : "Recorded"}</span>}
      {links.map(({ publisher, url }) => (
        <a key={url} className="compact-link-target min-w-0 wrap-anywhere font-semibold text-link-pink underline underline-offset-2"
          href={url} target="_blank" rel="noopener noreferrer" aria-label={`Result source from ${publisher} (opens in a new tab)`}>
          {publisher} ↗
        </a>
      ))}
      {!links.length && review === "verified" && <span>Source link unavailable</span>}
    </div>
  );
}
