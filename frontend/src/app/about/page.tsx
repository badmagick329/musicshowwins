import type { Metadata } from "next";
import { CorrectionForm } from "@/components/correction-form";
import { QueryProvider } from "@/components/query-provider";
import { pageMetadata } from "@/lib/seo";

export const metadata: Metadata = pageMetadata({
  title: "About",
  description: "KpopWins records K-pop music show wins from 2014 onward. Share feedback and suggestions for the archive.",
  path: "/about",
});

export default function AboutPage() {
  return (
    <main className="page-enter mx-auto max-w-4xl px-5 pb-10 pt-10 lg:px-8 lg:pt-14">
      <section className="max-w-3xl">
        <h1 className="font-heading text-4xl font-bold tracking-tight sm:text-[44px]">About KpopWins</h1>
        <p className="mt-5 text-base leading-relaxed text-muted-foreground sm:text-lg">KpopWins is a fan-made record of K-pop music show wins. Coverage starts in 2014. SHOW K-POP joined as the seventh weekly show on 19 October 2026.</p>
        <h2 className="mt-8 font-heading text-2xl font-bold">How we check results</h2>
        <p className="mt-4 text-base leading-relaxed text-muted-foreground">We add a new win when the show announces the winner or two independent news reports agree on the artist, song and date. If sources disagree, we review the result before adding it to the totals.</p>
        <p className="mt-4 text-base leading-relaxed text-muted-foreground">We use Wikipedia to fill in past results and cross-check the archive. Work by <a href="https://en.wikipedia.org/" target="_blank" rel="noopener noreferrer" className="underline underline-offset-2 hover:text-foreground">Wikipedia contributors</a> is available under <a href="https://creativecommons.org/licenses/by-sa/4.0/" target="_blank" rel="noopener noreferrer" className="underline underline-offset-2 hover:text-foreground">CC BY-SA 4.0</a>.</p>
      </section>
      <section id="feedback" className="mt-14 scroll-mt-6" aria-labelledby="feedback-heading">
        <h2 id="feedback-heading" className="border-b-2 pb-3 font-heading text-2xl font-bold">Share feedback</h2>
        <p className="mt-4 max-w-2xl leading-relaxed text-muted-foreground">Have an idea, found something confusing, or wish the site did something differently? Tell us below. Corrections and missing video links are welcome too.</p>
        <QueryProvider><CorrectionForm /></QueryProvider>
      </section>
    </main>
  );
}
