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
    expect(html).toContain("official music show charts and news reports");
    expect(html).toContain("Wikipedia helps us fill in past results.");
    expect(html).not.toContain("two independent news reports");
    expect(html).toContain("Share feedback");
    expect(html).toContain("data-correction-form");
    expect(html).not.toContain("Support KpopWins");
    expect(html).not.toContain("Buy me a coffee");
  });
});
