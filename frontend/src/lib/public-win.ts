import type { Win } from "./api-shared";

export function artistLink({ id, name, slug }: Win["song"]["artist"]) {
  return { id, name, slug };
}

export function songLink({ id, title, artist }: Pick<Win["song"], "id" | "title" | "artist">) {
  return { id, title, artist: artistLink(artist) };
}

export function showOption({ id, name, slug }: Win["show"]) {
  return { id, name, slug };
}

// Client controls need video links but never the verification or ingestion metadata.
export function videoProps({ id, date, song, show, performed, online_only, references }: Win) {
  return {
    id, date, performed, online_only, song: songLink(song), show: showOption(show),
    references: references.filter((ref) => ref.reference_type === "video")
      .map(({ id, reference_type, url, title, publisher_name, is_official, artist_channel }) =>
        ({ id, reference_type, url, title, publisher_name, is_official, artist_channel })),
  };
}

export function listWin(win: Win) {
  const { song_win, song_show_win, artist_win } = win.milestones;
  return { ...videoProps(win), review_status: win.review_status, milestones: { song_win, song_show_win, artist_win } };
}

export function historyWin(win: Win) {
  const { moment } = win;
  return {
    ...listWin(win),
    moment: moment && {
      heading: moment.heading, body: moment.body,
      citations: moment.citations.map(({ id, url, publisher_name, provider, title }) => ({ id, url, publisher_name, provider, title })),
    },
  };
}

export type VideoProps = Omit<ReturnType<typeof videoProps>, "online_only"> & Pick<Win, "online_only">;
export type ListWin = VideoProps & Pick<Win, "milestones" | "review_status">;
export type HistoryWin = ListWin & Partial<Pick<ReturnType<typeof historyWin>, "moment">>;
