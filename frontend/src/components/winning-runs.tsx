import Link from "next/link";
import { artistPath } from "@/lib/paths";

// Fixed historical windows keep the comparison stable as current rankings
// change. Counts are for the song within the stated dates, not career totals.
const runs = [
  { slug: "wayv", artist: "WayV", song: "Frequency", dates: "3–6 Dec 2024", wins: 3, shows: 3 },
  { slug: "kiss-of-life", artist: "Kiss of Life", song: "Sticky", dates: "9–17 Jul 2024", wins: 2, shows: 2 },
  { slug: "aespa", artist: "aespa", song: "Rich Man", dates: "17 Sept – 12 Oct 2025", wins: 10, shows: 4 },
  { slug: "zico", artist: "Zico", song: "Any Song", dates: "26 Jan – 22 Feb 2020", wins: 10, shows: 3 },
  { slug: "exo", artist: "EXO", song: "Call Me Baby", dates: "5 Apr – 2 May 2015", wins: 18, shows: 6 },
];

export function WinningRuns() {
  return (
    <section aria-labelledby="winning-runs" className="mt-14">
      <h2 id="winning-runs" className="border-b-2 pb-3 font-heading text-xl font-bold sm:text-2xl">Five winning runs</h2>
      <p className="my-4 max-w-2xl">“Rich Man” and “Any Song” each won ten trophies. One reached that total across four shows, the other across three. Here’s how five songs compare from their first recorded win to their last.</p>
      <ul className="divide-y divide-border">
        {runs.map(run => (
          <li key={run.slug} className="grid items-baseline gap-1 py-3 sm:grid-cols-[2fr_1.5fr_1.5fr] sm:gap-4">
            <span><Link prefetch={false} className="compact-link-target font-bold text-link-pink underline underline-offset-4" href={artistPath(run)}>{run.artist}</Link> · {run.song}</span>
            <span className="text-sm tabular-nums text-muted-foreground">{run.dates}</span>
            <span className="text-sm font-semibold tabular-nums sm:text-right">{run.wins} wins across {run.shows} shows</span>
          </li>
        ))}
      </ul>
    </section>
  );
}
