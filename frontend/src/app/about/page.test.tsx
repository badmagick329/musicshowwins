import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("@/components/correction-form", () => ({ CorrectionForm: () => <form data-correction-form /> }));

import AboutPage from "./page";

afterEach(() => vi.unstubAllEnvs());

describe("AboutPage", () => {
  it("contains the public archive and correction copy", () => {
    vi.stubEnv("SUPPORT_URL", "https://support.example/kpopwins");
    const html = renderToStaticMarkup(<AboutPage />);
    expect(html).toContain("KpopWins is a fan-made record of K-pop music show wins. Coverage starts in 2014. SHOW K-POP joined as the seventh weekly show on 19 October 2026.");
    expect(html).not.toContain("older records may be incomplete or disputed");
    expect(html).toContain('href="https://creativecommons.org/licenses/by-sa/4.0/"');
    expect(html).toContain("How we check results");
    expect(html).toContain("the show announces the winner or two independent news reports agree");
    expect(html).toContain("If sources disagree, we review the result");
    expect(html).toContain("We use Wikipedia to fill in past results and cross-check the archive.");
    expect(html).toContain("Share feedback");
    expect(html).toContain("data-correction-form");
    expect(html).not.toContain("Support KpopWins");
    expect(html).not.toContain("Buy me a coffee");
  });
});
