export type ApiPage<T> = {
  count: number;
  next: string | null;
  previous: string | null;
  results: T[];
};

export type ApiParams = Record<string, string | number | undefined>;

export type Artist = {
  id: number;
  slug: string;
  name: string;
  total_wins: number;
  winning_songs: number;
  latest_win_date: string | null;
};
export type Song = { id: number; title: string; artist: Pick<Artist, "id" | "slug" | "name">; total_wins: number; latest_win_date: string | null; winning_shows: number };
// The API decides which pages have enough substance for search engines.
// debut is "YYYY", "YYYY-MM" or "YYYY-MM-DD", or "" when no reviewed source exists.
export type ArtistDetail = Artist & { indexable: boolean; debut: string; debut_solo: boolean };
export type SongDetail = Song & { indexable: boolean };
export type ShowSummary = { id: number; slug: string; name: string; active: boolean };
export type Show = ShowSummary & {
  id: number;
  slug: string;
  name: string;
  active: boolean;
  total_wins: number;
  first_win_date: string | null;
  latest_win_date: string | null;
  latest_win: {
    id: number;
    date: string;
    song: Pick<Song, "id" | "title"> & { artist: Pick<Artist, "id" | "slug" | "name"> };
  } | null;
};
export type CorrectionReport = {
  page_or_record: string;
  correction: string;
  supporting_source: string;
  contact: string;
  website: string;
};
export type WinReference = {
  id: number;
  reference_type: "video" | "article" | "other";
  provider: string;
  external_id: string;
  url: string;
  title: string;
  publisher_name: string;
  is_official: boolean;
  artist_channel: boolean;
  published_at: string | null;
  last_verified_at: string | null;
};
export type WinMoment = { heading: string; body: string; citations: WinReference[] };
// Catalogue-wide ordinals (coverage starts in 2014), independent of list filters.
export type WinMilestones = { song_win: number; song_show_win: number; artist_win: number };
export type ResultSource = { publisher: string; url: string };
export type Win = {
  id: number; date: string; show: ShowSummary; song: Song; performed: boolean | null;
  references: WinReference[]; moment?: WinMoment | null; milestones: WinMilestones;
  online_only?: boolean;
  review_status?: "verified" | "under_review" | "recorded";
  sources?: ResultSource[];
};
export type ArtistLeaderboardRow = { rank: number; wins: number; artist: Pick<Artist, "id" | "slug" | "name"> };
export type SongLeaderboardRow = { rank: number; wins: number; song: Pick<Song, "id" | "title" | "artist"> };
// An episode the source lists without a winner; a win on the same day always takes precedence.
export type EpisodeStatus = {
  show: string;
  date: string;
  status: "not_aired" | "special" | "no_winner" | "under_review" | "postponed" | "cancelled";
  sources?: ResultSource[];
};
export type ArchiveWeek = { start: string; end: string; current: boolean; wins: Win[]; episodes: EpisodeStatus[] };
export type HomeData = {
  artists: ArtistLeaderboardRow[];
  songs: SongLeaderboardRow[];
  week: ArchiveWeek;
  shows: Show[];
  artistResults: Artist[];
  artistResultCount: number;
  errors: string[];
};

export class ApiRequestError extends Error {
  constructor(public status: number, message = `API request failed (${status}).`) {
    super(message);
    this.name = "ApiRequestError";
  }
}

export function serializeApiParams(params: ApiParams = {}) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") search.set(key, String(value));
  }
  return search;
}

export function buildApiUrl(baseUrl: string, path: string, params: ApiParams = {}) {
  const url = new URL(`${baseUrl.replace(/\/$/, "")}${path}`);
  url.search = serializeApiParams(params).toString();
  return url.toString();
}

export function parseApiPage<T>(value: unknown): ApiPage<T> {
  if (!value || typeof value !== "object") throw new Error("API returned an invalid page.");
  const page = value as Record<string, unknown>;
  const validLink = (link: unknown) => link === null || typeof link === "string";
  if (!Array.isArray(page.results) || typeof page.count !== "number" || !Number.isInteger(page.count) || page.count < 0 || !validLink(page.next) || !validLink(page.previous)) {
    throw new Error("API returned an invalid page.");
  }
  return page as ApiPage<T>;
}

export type RequestJsonOptions = RequestInit & {
  next?: { revalidate?: number | false; tags?: string[] };
};

export async function requestJson<T>(url: string, signal?: AbortSignal, options: RequestJsonOptions = { cache: "no-store" }) {
  const response = await fetch(url, { ...options, signal });
  if (!response.ok) throw new ApiRequestError(response.status);
  return (await response.json()) as T;
}

export type ApiTransport = {
  requestPage<T>(path: string, params?: ApiParams, signal?: AbortSignal): Promise<ApiPage<T>>;
  requestDetail<T>(path: string, signal?: AbortSignal): Promise<T>;
};

export function parsePositivePage(value: string | string[] | undefined) {
  if (typeof value !== "string" || !/^\d+$/.test(value)) return 1;
  const page = Number(value);
  return Number.isSafeInteger(page) && page > 0 ? page : 1;
}
