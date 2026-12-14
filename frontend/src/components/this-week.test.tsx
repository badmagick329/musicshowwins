// @vitest-environment jsdom

import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import type { ArchiveWeek, Show, Win } from "@/lib/api-shared";
import { BROADCAST_SCHEDULE } from "@/lib/this-week";
import { ThisWeek } from "./this-week";

afterEach(cleanup);

const shows: Show[] = BROADCAST_SCHEDULE.map(({ slug, name, weekday }) => ({
  id: weekday, slug, name, active: true, total_wins: 0,
  first_win_date: null, latest_win_date: null, latest_win: null,
}));

function result(day: number, name: string, title: string, songWin: number, showWin: number, artistWin: number): Win {
  const date = `2026-12-${String(day).padStart(2, "0")}`;
  return {
    id: day, date, show: shows[day - 7], performed: null, references: [],
    review_status: "verified",
    song: {
      id: day, title, artist: { id: day, name, slug: name.toLowerCase() },
      total_wins: songWin, winning_shows: 1, latest_win_date: date,
    },
    milestones: { artist_win: artistWin, song_win: songWin, song_show_win: showWin },
  };
}

it("shows all four Dec 7–13 winners and the three no-broadcast dates", () => {
  const week: ArchiveWeek = {
    start: "2026-12-07", end: "2026-12-13", current: true,
    wins: [
      result(7, "A2O Lite", "Neon", 12, 3, 12),
      result(9, "Illit", "You're Under Arrest", 7, 1, 28),
      result(11, "Exo-KaSe", "Waking Up the City", 1, 1, 1),
      result(12, "Illit", "You're Under Arrest", 8, 2, 29),
    ],
    episodes: [
      { show: "the-show", date: "2026-12-08", status: "not_aired" },
      { show: "m-countdown", date: "2026-12-10", status: "not_aired" },
      { show: "inkigayo", date: "2026-12-13", status: "not_aired" },
    ],
  };
  render(<ThisWeek week={week} shows={shows} today={week.end} />);
  expect(screen.getByText("7 shows · 4 wins recorded")).toBeTruthy();
  expect(screen.getByText("Latest award").querySelector("time")?.dateTime).toBe("2026-12-12");
  expect(screen.getByRole("link", { name: "Result sources" }).getAttribute("href")).toBe("/about");
  const slots = screen.getAllByRole("listitem");
  expect(slots).toHaveLength(7);
  expect(screen.queryByText(/^(Verified|Recorded)$/)).toBeNull();
  const monday = within(slots[0]);
  expect(monday.getByText("Triple crown · SHOW K-POP")).toBeTruthy();
  expect(monday.getByRole("link", { name: "Neon" }).getAttribute("href")).toBe("/songs/7");
  expect(screen.getAllByText("No broadcast")).toHaveLength(3);
  expect(within(slots[2]).getByText("7th recorded win for You're Under Arrest")).toBeTruthy();
  expect(within(slots[4]).getByText("Waking Up the City")).toBeTruthy();
  expect(within(slots[5]).getByText("8th recorded win for You're Under Arrest")).toBeTruthy();
});

it("distinguishes missing footage, an absent act and unresolved dates", () => {
  const week: ArchiveWeek = {
    start: "2026-12-07", end: "2026-12-13", current: true,
    wins: [
      { ...result(7, "Artist", "Online", 1, 1, 1), online_only: true },
      { ...result(11, "Artist", "Absent", 1, 1, 2), performed: false },
    ],
    episodes: [
      { show: "the-show", date: "2026-12-08", status: "cancelled" },
      { show: "m-countdown", date: "2026-12-10", status: "postponed" },
      { show: "music-core", date: "2026-12-12", status: "no_winner" },
      { show: "inkigayo", date: "2026-12-13", status: "under_review" },
    ],
  };
  render(<ThisWeek week={week} shows={shows} today={week.end} />);
  const slots = screen.getAllByRole("listitem");
  const monday = within(slots[0]);
  expect(monday.getByText("Online-only award")).toBeTruthy();
  expect(monday.getByText("No video available")).toBeTruthy();
  expect(monday.queryByText("Search YouTube")).toBeNull();
  expect(within(slots[1]).getByText("Cancelled")).toBeTruthy();
  expect(within(slots[2]).getByText("No result yet")).toBeTruthy();
  expect(within(slots[3]).getByText("Postponed")).toBeTruthy();
  expect(within(slots[4]).getByText("Absent from broadcast")).toBeTruthy();
  expect(within(slots[5]).getByText("No winner announced")).toBeTruthy();
  expect(within(slots[6]).getByText("Result under review")).toBeTruthy();
});

it("updates the dated award and ordinal when a delayed result is corrected", () => {
  const week: ArchiveWeek = {
    start: "2026-12-07", end: "2026-12-13", current: true, wins: [],
    episodes: [{ show: "inkigayo", date: "2026-12-13", status: "not_aired" }],
  };
  const renderWeek = (wins: Win[]) => <ThisWeek week={{ ...week, wins }} shows={shows} today="2026-12-12" />;
  const view = render(renderWeek([]));
  expect(screen.getByText("7 shows · 0 wins recorded")).toBeTruthy();
  expect(screen.queryByText("Latest award")).toBeNull();
  expect(screen.getByText("Awaiting result")).toBeTruthy();
  const saturday = result(12, "Illit", "You're Under Arrest", 7, 2, 28);
  view.rerender(renderWeek([saturday]));
  expect(screen.getByText(/7th recorded win/)).toBeTruthy();
  view.rerender(renderWeek([
    result(12, "Illit", "You're Under Arrest", 8, 2, 29),
    result(9, "Illit", "You're Under Arrest", 7, 1, 28),
  ]));
  expect(screen.getByText("7 shows · 2 wins recorded")).toBeTruthy();
  expect(screen.getByText("Latest award").querySelector("time")?.dateTime).toBe("2026-12-12");
  expect(within(screen.getAllByRole("listitem")[5]).getByText(/8th recorded win/)).toBeTruthy();
});
