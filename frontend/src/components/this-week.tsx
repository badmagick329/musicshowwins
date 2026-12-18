import { videoProps } from "@/lib/public-win";
import Link from "next/link";
import type { ArchiveWeek, Show } from "@/lib/api-shared";
import { FactLabel, WinNotice } from "@/components/data-display";
import { MobileWinVideoDisclosure } from "@/components/win-videos";
import { buildWeek, EPISODE_STATUS_TEXT, formatSlotDay, formatWeekRange } from "@/lib/this-week";
import { cardFacts } from "@/lib/win-facts";
import { cn } from "@/lib/utils";
import { artistPath } from "@/lib/paths";

export function ThisWeek({ week, shows, today }: { week: ArchiveWeek; shows: Show[]; today: string }) {
  const slots = buildWeek(week, shows, today);
  const range = formatWeekRange(week.start, week.end);
  // Award dates survive late imports and corrections. A render time or a
  // preannounced cancellation would make an old result look newly verified.
  const latest = week.wins.reduce((date, win) => win.date > date ? win.date : date, "");
  const wins = week.wins.length;
  return (
    <section id="this-week" className="mt-14 scroll-mt-6">
      <div className="mb-3 flex items-baseline justify-between gap-3 border-b-2 pb-3">
        <h2 className="font-heading text-xl font-bold tracking-tight sm:text-2xl">
          {week.current ? "This week" : "Previous results"}{" "}
          <span className="block text-base font-semibold sm:inline sm:text-xl">{range} (KST)</span>
        </h2>
        <Link href="/wins" className="compact-link-target shrink-0 text-sm font-bold text-link-pink">View all wins</Link>
      </div>
      {!week.current && <p className="mb-2 text-sm">No results yet this week. These wins are from an earlier week.</p>}
      <p className="mb-4 flex flex-wrap items-baseline gap-x-3 text-sm text-muted-foreground">
        <span>{slots.length} {slots.length === 1 ? "show" : "shows"} · {wins} {wins === 1 ? "win" : "wins"} recorded</span>
        {latest && <span>Latest award <time dateTime={latest}>{formatSlotDay(latest)}</time></span>}
        <Link href="/about" className="compact-link-target font-bold text-link-pink underline underline-offset-4">Result sources</Link>
      </p>
      <ol aria-label="Music show results by broadcast day" className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {slots.map((slot) => (
          <li key={slot.slug} className={cn("show-strip-cell min-w-0 wrap-anywhere border border-border bg-card px-4 pb-3", `show-${slot.slug}`)}>
            <p className="flex items-baseline justify-between gap-3 text-sm">
              <span className="font-semibold">{slot.name}</span>
              {slot.wins.length <= 1 && <time dateTime={slot.date} className="tabular-nums text-muted-foreground">{formatSlotDay(slot.date)}</time>}
            </p>
            {slot.status === "won" ? slot.wins.map((win) => {
              const facts = cardFacts(win);
              return (
                <div key={win.id} className="mt-1.5">
                  {slot.wins.length > 1 && <time className="text-sm" dateTime={win.date}>{formatSlotDay(win.date)}</time>}
                  <p className="leading-snug"><Link prefetch={false} href={`/songs/${win.song.id}`} className="compact-link-target font-heading text-lg font-bold">{win.song.title}</Link><span aria-hidden="true" className="text-muted-foreground"> · </span><Link prefetch={false} href={artistPath(win.song.artist)} className="compact-link-target text-sm">{win.song.artist.name}</Link></p>
                  {(facts.count || facts.tag) && <p className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground">{facts.count && <span>{facts.count}</span>}{facts.tag && <FactLabel>{facts.tag}</FactLabel>}</p>}
                  <WinNotice win={win} />
                  <MobileWinVideoDisclosure win={videoProps(win)} overlay className="mt-2.5 items-start" />
                </div>
              );
            }) : (
              <div className="mt-1 text-sm text-muted-foreground">
                {slot.status === "upcoming" ? (slot.date === today ? "Awaiting result" : "Upcoming") : slot.status === "no-result" ? (week.current ? "No result yet" : "No result recorded") : EPISODE_STATUS_TEXT[slot.status]}
              </div>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}
