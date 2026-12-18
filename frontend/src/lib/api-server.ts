import "server-only";
import { readPublicView } from "./public-archive";
import { readArchive, warmArchive } from "@/lib/archive-read";
export { internalRequestHeaders, publicArchiveCacheTag, publicArchiveRevalidateSeconds } from "@/lib/archive-read";
import { artistOrderings, type ArtistSort } from "@/lib/artist-list";
import { archiveToday } from "@/lib/rankings";
import { addDays, chooseWeek, koreaToday, weekStart } from "@/lib/this-week";
import {
  buildApiUrl,
  parseApiPage,
  type ApiPage,
  type ApiParams,
  type ApiTransport,
  type Artist,
  type ArtistDetail,
  type ArtistLeaderboardRow,
  type EpisodeStatus,
  type HomeData,
  type Show,
  type Song,
  type SongDetail,
  type SongLeaderboardRow,
  type Win,
} from "@/lib/api-shared";

const defaultBaseUrl = "http://127.0.0.1:8000/api/v1";
export function getServerApiBaseUrl() {
  return (process.env.DJANGO_API_BASE_URL || defaultBaseUrl).replace(/\/$/, "");
}

export function buildServerApiUrl(path: string, params: ApiParams = {}) {
  return buildApiUrl(getServerApiBaseUrl(), path, params);
}

export async function serverRequestPage<T>(path: string, params?: ApiParams, signal?: AbortSignal) {
  return parseApiPage<T>((await readArchive(buildServerApiUrl(path, params), signal)).data);
}

export const serverTransport: ApiTransport = {
  async requestPage<T>(path: string, params?: ApiParams, signal?: AbortSignal) {
    return parseApiPage<T>((await readPublicView(path, buildServerApiUrl(path, params), signal)).data);
  },
  async requestDetail<T>(path: string, signal?: AbortSignal) {
    return (await readPublicView(path, buildServerApiUrl(path), signal)).data as T;
  },
};

async function serverRequestJson<T>(path: string, signal?: AbortSignal) {
  return (await readArchive(buildServerApiUrl(path), signal)).data as T;
}

function nextPageNumber(next: string, expectedPath: string) {
  let url: URL;
  try { url = new URL(next, getServerApiBaseUrl()); } catch { throw new Error("API returned malformed pagination."); }
  const basePath = new URL(getServerApiBaseUrl()).pathname.replace(/\/$/, "");
  if (url.pathname.replace(/\/$/, "") !== `${basePath}${expectedPath}`) throw new Error("API returned malformed pagination.");
  const raw = url.searchParams.get("page");
  if (!raw || !/^\d+$/.test(raw)) throw new Error("API returned malformed pagination.");
  const page = Number(raw);
  if (!Number.isSafeInteger(page) || page < 1) throw new Error("API returned malformed pagination.");
  return page;
}

export async function collectPages<T>(path: string, params: Record<string, string | number>, load: (page: number) => Promise<ApiPage<T>> = (page) => serverRequestPage<T>(path, { ...params, page })) {
  const results: T[] = [];
  const visited = new Set<number>();
  let pageNumber = 1;
  while (true) {
    if (visited.has(pageNumber) || visited.size >= 1000) throw new Error("API returned malformed pagination.");
    visited.add(pageNumber);
    const page = await load(pageNumber);
    results.push(...page.results);
    if (!page.next) return results;
    pageNumber = nextPageNumber(page.next, path);
  }
}

export const getArtists = (search = "", page = 1, sort: ArtistSort = "wins") => serverRequestPage<Artist>("/artists", { search: search.trim() || undefined, ordering: artistOrderings[sort], page });
// Accepts a slug or the numeric ID that older artist URLs carried.
export const getArtist = (key: string | number) => serverRequestJson<ArtistDetail>(`/artists/${encodeURIComponent(key)}`);
export const getSong = (id: number) => serverRequestJson<SongDetail>(`/songs/${id}`);
export const getSongs = (search = "", page = 1, ordering = "-total_wins,title,artist__name") => serverRequestPage<Song>("/songs", { search: search.trim() || undefined, ordering, page });
export const getArtistSongs = (id: number, page = 1) => serverRequestPage<Song>("/songs", { artist: id, ordering: "-total_wins,title", page });
export const getArtistWins = (id: number, page = 1) => serverRequestPage<Win>("/wins", { artist: id, ordering: "-date", page });
export const getAllArtistSongs = (id: number) => collectPages<Song>("/songs", { artist: id, ordering: "-total_wins,title" });
export const getAllArtistWins = (id: number) => collectPages<Win>("/wins", { artist: id, ordering: "-date" });
export const getAllSongWins = (id: number) => collectPages<Win>("/wins", { song: id, ordering: "-date" });
export const getShows = () => serverRequestPage<Show>("/shows");

export async function warmCanonicalArchivePages() {
  const today = archiveToday();
  const currentYear = today.slice(0, 4);
  const week = currentWeekParams();
  await warmArchive(() => Promise.all([
    serverRequestPage<ArtistLeaderboardRow>("/leaderboards/artists", { limit: 5, date_from: `${currentYear}-01-01`, date_to: today }),
    serverRequestPage<SongLeaderboardRow>("/leaderboards/songs", { limit: 5, date_from: `${currentYear}-01-01`, date_to: today }),
    serverRequestPage<ArtistLeaderboardRow>("/leaderboards/artists", { date_from: `${currentYear}-01-01`, date_to: today, page: 1 }),
    serverRequestPage<SongLeaderboardRow>("/leaderboards/songs", { date_from: `${currentYear}-01-01`, date_to: today, page: 1 }),
    serverRequestPage<Win>("/wins", { page: 1 }),
    serverRequestPage<Win>("/wins", week),
    serverRequestPage<EpisodeStatus>("/episodes", { date_from: week.date_from, date_to: week.date_to }),
    getShows(),
    getArtists(),
    getSongs(),
    serverRequestPage<Win>("/wins", { ordering: "-date", page: 1 }),
  ]));
}

async function safePage<T>(label: string, path: string, params?: Record<string, string | number>) {
  try { return { page: await serverRequestPage<T>(path, params), error: undefined }; }
  catch (error) {
    return { page: { count: 0, next: null, previous: null, results: [] } as ApiPage<T>, error: `${label}: ${error instanceof Error ? error.message : "Could not load data."}` };
  }
}

function currentWeekParams(today = koreaToday()) {
  const start = weekStart(today);
  return { date_from: start, date_to: addDays(start, 6), ordering: "date" };
}

export async function getHomeData(search = "", rankingsPeriod: "year" | "all-time" = "year", today = archiveToday(), koreaDate = koreaToday()): Promise<HomeData> {
  const rankingDates: Record<string, string> = rankingsPeriod === "year" ? { date_from: `${today.slice(0, 4)}-01-01`, date_to: today } : {};
  const { date_from, date_to } = currentWeekParams(koreaDate);
  const [artists, songs, currentWins, latestWins, shows, currentEpisodes, artistResults] = await Promise.all([
    safePage<ArtistLeaderboardRow>("Artist leaderboard", "/leaderboards/artists", { limit: 5, ...rankingDates }),
    safePage<SongLeaderboardRow>("Song leaderboard", "/leaderboards/songs", { limit: 5, ...rankingDates }),
    safePage<Win>("This week", "/wins", currentWeekParams(koreaDate)),
    safePage<Win>("Latest results", "/wins", { page: 1 }),
    safePage<Show>("Music shows", "/shows"),
    safePage<EpisodeStatus>("Episode status", "/episodes", { date_from, date_to }),
    search.trim() ? safePage<Artist>("Artist search", "/artists", { search: search.trim(), ordering: artistOrderings.wins, page: 1 }) : Promise.resolve({ page: { count: 0, next: null, previous: null, results: [] } as ApiPage<Artist>, error: undefined }),
  ]);
  const chosen = chooseWeek(koreaDate, currentWins.page.results, latestWins.page.results, currentEpisodes.page.results);
  const previous = chosen.current ? null : await safePage<EpisodeStatus>("Episode status", "/episodes", { date_from: chosen.start, date_to: chosen.end });
  // A failed request cannot establish zero wins or a missing episode.
  const incomplete = currentWins.error || currentEpisodes.error || shows.error || previous?.error;
  return {
    artists: artists.page.results,
    songs: songs.page.results,
    week: incomplete ? null : previous ? { ...chosen, episodes: previous.page.results } : chosen,
    shows: shows.page.results,
    artistResults: artistResults.page.results.slice(0, 8),
    artistResultCount: artistResults.page.count,
    errors: [artists.error, songs.error, currentWins.error, latestWins.error, shows.error, artistResults.error, currentEpisodes.error, previous?.error].filter((error): error is string => Boolean(error)),
  };
}
