import { afterEach, describe, expect, it, vi } from "vitest";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import robots from "./robots";
import { GET as sitemap } from "./sitemap.xml/route";
import { POST } from "./api/revalidate/route";
import { GET as llms } from "./llms.txt/route";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("SEO and agent discovery routes", () => {
  it("opts out of training while allowing public crawling outside internal endpoints", () => {
    expect(robots()).toEqual({
      rules: [
        { userAgent: ["GPTBot", "ClaudeBot", "CCBot", "Google-Extended"], disallow: "/" },
        { userAgent: "Applebot-Extended", disallow: "/" },
        { userAgent: "__usage_ai-training", disallow: "/" },
        { userAgent: "*", allow: "/", disallow: ["/backend-api/", "/health", "/ingest/"] },
      ],
      sitemap: "https://kpopwins.info/sitemap.xml",
      host: "https://kpopwins.info",
    });
  });

  it("lists canonical static and entity pages", async () => {
    const fetchMock = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      void input;
      void init;
      return Response.json({
        artists: [{ id: 3, slug: "aespa", latest_win_date: "2026-08-31" }],
        songs: [{ id: 7, latest_win_date: "2026-08-30" }],
      }, { headers: { "X-Sitemap-Counts": "1,1" } });
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await sitemap();
    expect(response.headers.get("content-type")).toContain("application/xml");
    const body = await response.text();
    expect(body).not.toContain("lastmod");
    expect([...body.matchAll(/<loc>([^<]+)<\/loc>/g)].map(match => match[1])).toEqual(
      ["/", "/artists", "/songs", "/wins", "/shows", "/about", "/rankings", "/artists/aespa", "/songs/7"]
        .map(path => "https://kpopwins.info" + path),
    );
    expect(fetchMock).toHaveBeenCalledOnce();
    const [url, options] = fetchMock.mock.calls[0]!;
    expect(String(url)).toContain("/api/v1/sitemap");
    expect(new Headers(options?.headers).get("X-Forwarded-Proto")).toBe("https");
    expect(new Headers(options?.headers).get("X-KpopWins-Public-Read")).toBe("1");
  });

  it("fails generation instead of publishing a partial sitemap", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 503 })));
    expect((await sitemap()).status).toBe(503);
  });

  it("publishes only complete warm responses and removes retired entries on refresh", async () => {
    const dir = await mkdtemp(join(tmpdir(), "sitemap-"));
    vi.stubEnv("SITEMAP_DIRECTORY", dir);
    vi.stubEnv("CACHE_REVALIDATION_SECRET", "test");
    const warm = () => POST(new Request("http://localhost/api/revalidate?action=warm", {
      method: "POST", headers: { Authorization: "Bearer test" },
    }));
    const artist = { id: 1, slug: "aespa" };
    const songs = [{ id: 2 }, { id: 3 }];
    const source = (artists = [artist], entries = songs, counts = `${artists.length},${entries.length}`) =>
      Response.json({ artists, songs: entries }, { headers: { "X-Sitemap-Counts": counts } });
    let upstream = source();
    const fetchMock = vi.fn(async (url: string) => url.endsWith("/sitemap")
      ? upstream : Response.json({ count: 0, next: null, previous: null, results: [] }));
    vi.stubGlobal("fetch", fetchMock);
    try {
      expect((await sitemap()).status).toBe(503);
      expect((await warm()).status).toBe(200);
      fetchMock.mockClear();
      const response = await sitemap();
      const good = await response.text();
      expect(good).toContain("/songs/3");
      expect(response.headers.get("x-sitemap-version")).toMatch(/^[a-f0-9]{64}$/);
      expect(response.headers.get("x-sitemap-age")).toMatch(/^\d+$/);
      expect(fetchMock).not.toHaveBeenCalled();
      for (const bad of [
        new Response(null, { status: 503 }), new Response("{"), source([]), source([artist], []),
        source([{ id: 1, slug: "7" }]), source([{ id: 1, slug: "a&b" }]),
        source([artist, { ...artist, id: 2 }]), source([artist], [{ id: -1 }]),
        source([artist], [songs[0], songs[0]]), source([artist], [songs[0]], "1,2"),
      ]) {
        upstream = bad;
        expect((await warm()).status).toBe(502);
        expect(await (await sitemap()).text()).toBe(good);
      }
      upstream = source([artist], [songs[0]]);
      expect((await warm()).status).toBe(200);
      const updated = await (await sitemap()).text();
      expect(updated).toContain("/songs/2");
      expect(updated).not.toContain("/songs/3");
      await writeFile(join(dir, "sitemap.json"), "{}");
      expect((await sitemap()).status).toBe(503);
    } finally {
      await rm(dir, { recursive: true });
    }
  });

  it("publishes concise agent guidance as markdown", async () => {
    const response = llms();
    const body = await response.text();
    expect(response.headers.get("content-type")).toContain("text/markdown");
    expect(body).toContain("# KpopWins");
    expect(body).toContain("https://kpopwins.info/sitemap.xml");
    expect(body).toContain("Query-string URLs are filtered, sorted, or year-specific views");
  });
});
