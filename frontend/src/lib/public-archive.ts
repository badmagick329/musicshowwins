import "server-only";
import { canonicalArchiveUrl, readArchive } from "./archive-read";
import { ApiRequestError, parseApiPage, type Artist, type ArtistLeaderboardRow, type Show, type Song, type SongLeaderboardRow, type Win } from "./api-shared";
import { archivePageSize, winsPageSize } from "./pagination";
import { artistLink, listWin, showOption, songLink } from "./public-win";
import { songOrderings } from "./song-list";

const pageKeys = new Map([
  ["/wins", ["search", "artist", "song", "show", "year", "date_from", "date_to", "ordering", "page"]],
  ["/songs", ["search", "ordering", "page"]],
  ["/shows", []],
  ["/leaderboards/artists", ["date_from", "date_to", "page"]],
  ["/leaderboards/songs", ["date_from", "date_to", "page"]],
]);

function projectRows(path: string, rows: unknown[]) {
  switch (path) {
    case "/wins": return (rows as Win[]).map(listWin);
    case "/shows": return (rows as Show[]).map(showOption);
    case "/songs": return (rows as Song[]).map((song) => ({
      ...songLink(song), total_wins: song.total_wins, latest_win_date: song.latest_win_date, winning_shows: song.winning_shows,
    }));
    case "/leaderboards/artists": return (rows as ArtistLeaderboardRow[]).map(({ rank, wins, artist }) => ({ rank, wins, artist: artistLink(artist) }));
    case "/leaderboards/songs": return (rows as SongLeaderboardRow[]).map(({ rank, wins, song }) => ({ rank, wins, song: songLink(song) }));
    default: throw new ApiRequestError(404);
  }
}

// Both hydrated queries and browser requests cross this boundary. Keep the cache
// below it so private warming and server-only histories still see full pages.
export async function readPublicView(path: string, target: string, signal?: AbortSignal) {
  const keys = pageKeys.get(path);
  if (!keys) {
    if (!/^\/(artists|songs)\/[0-9]+$/.test(path)) throw new ApiRequestError(404);
    const response = await readArchive(target, signal);
    if (path.startsWith("/artists/")) return { ...response, data: { name: (response.data as Artist).name } };
    const { title, artist } = response.data as Song;
    return { ...response, data: { title, artist: { name: artist.name } } };
  }

  const url = new URL(canonicalArchiveUrl(target));
  const params = url.searchParams;
  for (const key of [...params.keys()]) if (!keys.includes(key)) params.delete(key);
  const page = Number(params.get("page") ?? 1);
  params.delete("page");
  const size = path === "/wins" ? winsPageSize : archivePageSize;
  const offset = (page - 1) * size;
  if (path === "/wins") {
    if (!["date", "-date"].includes(params.get("ordering") ?? "-date")) throw new ApiRequestError(400);
    params.set("ordering", params.get("ordering") ?? "-date");
  }
  if (path === "/songs") {
    const ordering = params.get("ordering") ?? songOrderings.wins;
    if (!Object.values(songOrderings).includes(ordering)) throw new ApiRequestError(400);
    params.set("ordering", ordering);
  }
  if (keys.includes("page")) params.set("page", String(Math.floor(offset / archivePageSize) + 1));
  const response = await readArchive(url.href, signal);
  const { count, results } = parseApiPage(response.data);
  if (page > 1 && offset >= count) throw new ApiRequestError(404);
  const start = offset % archivePageSize;
  function link(number: number) {
    const query = new URLSearchParams(params);
    query.set("page", String(number));
    return `/backend-api${path}?${query}`;
  }
  return {
    ...response,
    data: {
      count, next: offset + size < count ? link(page + 1) : null,
      previous: page > 1 ? link(page - 1) : null,
      results: projectRows(path, results.slice(start, start + size)),
    },
  };
}
