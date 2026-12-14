import Link from "next/link";
import { artistPath } from "@/lib/paths";

// Fixed historical windows keep the comparison stable as current rankings
// change. Counts are for the song within the stated dates, not career totals.
const runs = [
  { slug: "exo", artist: "EXO", song: "Call Me Baby", dates: "5 Apr – 2 May 2015", wins: 18, shows: 6 },
  { slug: "aespa", artist: "aespa", song: "Rich Man", dates: "17 Sept – 12 Oct 2025", wins: 10, shows: 4 },
  { slug: "zico", artist: "Zico", song: "Any Song", dates: "26 Jan – 22 Feb 2020", wins: 10, shows: 3 },
  { slug: "wayv", artist: "WayV", song: "Frequency", dates: "3–6 Dec 2024", wins: 3, shows: 3 },
  { slug: "kiss-of-life", artist: "Kiss of Life", song: "Sticky", dates: "9–17 Jul 2024", wins: 2, shows: 2 },
];

export function WinningRuns() {
  return (
    <section aria-labelledby="winning-runs" className="mt-14">
      <h2 id="winning-runs" className="border-b-2 pb-3 font-heading text-xl font-bold sm:text-2xl">From the archive</h2>
      <div className="mt-5 grid items-start gap-5 lg:grid-cols-[2fr_3fr] lg:gap-12">
        <div>
          <h3 className="text-balance font-heading text-lg font-bold leading-snug sm:text-xl">How do music show wins add up?</h3>
          <p className="mt-2 max-w-prose">EXO’s “Call Me Baby” collected 18 trophies across six shows. Zico’s “Any Song” earned ten across just three, while WayV’s “Frequency” won once on each of three different shows.</p>
          <p className="mt-2">Here’s how five songs from the archive compare.</p>
        </div>
        <table className="w-full border border-border bg-card text-right tabular-nums">
          <caption className="sr-only">Recorded wins and distinct music shows won by each song, from its first award to its last</caption>
          <thead className="bg-surface-berry text-sm text-surface-berry-foreground">
            <tr>
              <th scope="col" className="px-3 py-2 text-left">Artist · Song</th>
              <th scope="col" className="px-2 py-2">Wins</th>
              <th scope="col" className="px-3 py-2">Shows</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {runs.map(run => (
              <tr key={run.slug}>
                <th scope="row" className="px-3 py-2 text-left text-sm font-normal sm:text-base">
                  <Link prefetch={false} className="compact-link-target font-bold text-link-pink underline underline-offset-4" href={artistPath(run)}>{run.artist}</Link> · {run.song}
                  <span className="block text-sm text-muted-foreground">{run.dates}</span>
                </th>
                <td className="px-2 font-heading text-lg font-bold">{run.wins}</td>
                <td className="px-3">{run.shows}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
