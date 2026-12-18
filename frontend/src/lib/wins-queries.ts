import { queryOptions } from "@tanstack/react-query";
import { archiveStaleTime, retryArchiveRequest } from "@/lib/query-client";
import type { ApiTransport, Artist, Show, Song } from "@/lib/api-shared";
import type { ListWin } from "@/lib/public-win";
import { normalizeWinsFilters, winsApiParams, type WinsFilters } from "@/lib/wins-filters";

export const queryKeys = {
  shows: ["shows"] as const,
  wins: {
    list: (filters: WinsFilters) => ["wins", "list", normalizeWinsFilters(filters)] as const,
  },
};

export function showsQueryOptions(transport: ApiTransport) {
  return queryOptions({
    queryKey: queryKeys.shows,
    queryFn: ({ signal }) => transport.requestPage<Pick<Show, "id" | "name" | "slug">>("/shows", undefined, signal),
    staleTime: archiveStaleTime,
    retry: retryArchiveRequest,
  });
}

export function winsQueryOptions(filters: WinsFilters, transport: ApiTransport) {
  const normalized = normalizeWinsFilters(filters);
  return queryOptions({
    queryKey: queryKeys.wins.list(normalized),
    queryFn: ({ signal }) => transport.requestPage<ListWin>("/wins", winsApiParams(normalized), signal),
    staleTime: archiveStaleTime,
    retry: retryArchiveRequest,
  });
}

export function selectedArtistQueryOptions(id: string, transport: ApiTransport) {
  return queryOptions({
    queryKey: ["wins", "selected-artist", id],
    queryFn: ({ signal }) => transport.requestDetail<Pick<Artist, "name">>(`/artists/${id}`, signal),
    staleTime: archiveStaleTime,
    retry: retryArchiveRequest,
  });
}

export function selectedSongQueryOptions(id: string, transport: ApiTransport) {
  return queryOptions({
    queryKey: ["wins", "selected-song", id],
    queryFn: ({ signal }) => transport.requestDetail<{ title: Song["title"]; artist: Pick<Artist, "name"> }>(`/songs/${id}`, signal),
    staleTime: archiveStaleTime,
    retry: retryArchiveRequest,
  });
}
