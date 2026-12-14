// @vitest-environment jsdom
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  getHomeData: vi.fn(async () => ({
    artists: [],
    songs: [],
    week: { start: "2026-09-14", end: "2026-09-20", current: false, wins: [{ id: 9, date: "2026-09-20", show: { id: 6, slug: "inkigayo", name: "Inkigayo", active: true }, song: { id: 4, title: "Bad", artist: { id: 2, slug: "ateez", name: "Ateez" }, total_wins: 7, winning_shows: 4, latest_win_date: "2026-09-20" }, references: [], milestones: { song_win: 7, song_show_win: 3, artist_win: 40 } }], episodes: [] },
    shows: [{ id: 5, slug: "music-core", name: "Show! Music Core", active: true }, { id: 6, slug: "inkigayo", name: "Inkigayo", active: true }],
    artistResults: [],
    artistResultCount: 0,
    errors: [],
  })),
}));
vi.mock("@/components/artist-search", () => ({ ArtistSearch: () => null }));

import Home from "./page";

describe("homepage banner", () => {
  it("adds only the five historical comparisons to the default homepage and rolls back cleanly", async () => {
    const render = async (params = {}) => renderToStaticMarkup(await Home({ searchParams: Promise.resolve(params) }));
    const original = await render();
    expect(original).not.toContain("From the archive");
    vi.stubEnv("HOME_RUNS", "1");
    try {
      const html = await render();
      const block = html.match(/<section aria-labelledby="winning-runs"[\s\S]*?<\/section>/)?.[0];
      expect(block).toContain("From the archive");
      expect(block).toContain("How do music show wins add up?");
      expect(block).toContain("Here’s how five songs from the archive compare.");
      expect(html.replace(block!, "")).toBe(original);
      const table = document.createElement("div");
      table.innerHTML = block!;
      expect([...table.querySelectorAll("tbody tr")].map(row => [
        row.querySelector("a")?.getAttribute("href"),
        ...[...row.querySelectorAll("td")].map(cell => cell.textContent),
      ])).toEqual([
        ["/artists/exo", "18", "6"],
        ["/artists/aespa", "10", "4"],
        ["/artists/zico", "10", "3"],
        ["/artists/wayv", "3", "3"],
        ["/artists/kiss-of-life", "2", "2"],
      ]);
      expect(await render({ search: "EXO" })).not.toContain("From the archive");
      expect(await render({ rankings: "all-time" })).not.toContain("From the archive");
    } finally {
      vi.unstubAllEnvs();
    }
    expect(await render()).toBe(original);
  });

  it("uses the simplified copy without the redundant archive panel", async () => {
    const html = renderToStaticMarkup(await Home({ searchParams: Promise.resolve({}) }));
    expect(html).toContain("K-pop music show wins &amp; artist rankings");
    expect(html).toContain("Explore recorded wins since 2014 by artist, song and show.");
    expect(html).toContain('href="#this-week"');
    expect(html).not.toContain("clearly kept");
    expect(html).toContain('href="/shows"');
    expect(html).toContain("All shows");
    expect(html).toContain('href="/rankings"');
    expect(html).toContain("Top wins this year");
    expect(html).toContain('bg-action-pink text-white');
    expect(html).toContain('href="/rankings?kind=artists"');
    expect(html).not.toContain("Recent wins");
    expect(html).toContain("Previous results");
    expect(html).toContain("14–20 Sept 2026 (KST)");
    expect(html.indexOf("Previous results")).toBeLessThan(html.indexOf("Most wins in"));
    expect(html).toContain("No results yet this week. These wins are from an earlier week.");
    expect(html).toContain("7th recorded win for Bad");
    expect(html).toContain("Triple crown · Inkigayo");
    expect(html).toContain("No result recorded");
  });

  it("keeps full-ranking links aligned with the shared all-time preview", async () => {
    const html = renderToStaticMarkup(await Home({ searchParams: Promise.resolve({ rankings: "all-time" }) }));
    expect(html).toContain("Most wins of all time");
    expect(html).toContain('bg-action-pink text-white');
    expect(html).toContain('href="/rankings?kind=artists&amp;period=all-time"');
    expect(html).toContain('href="/rankings?period=all-time"');
    expect(html.indexOf("Previous results")).toBeLessThan(html.indexOf("Most wins of all time"));
  });

  it("keeps an artist search when changing preview period", async () => {
    const html = renderToStaticMarkup(await Home({ searchParams: Promise.resolve({ search: "BTS & friends" }) }));
    expect(html).toContain('href="/?search=BTS%20%26%20friends&amp;rankings=all-time"');
  });
});
