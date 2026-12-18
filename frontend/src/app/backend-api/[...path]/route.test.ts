import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

import { GET, POST } from "./route";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function context(...path: string[]) {
  return { params: Promise.resolve({ path }) };
}

describe("backend API proxy", () => {
  it("uses the server API default for browser requests when no URL is configured", async () => {
    vi.stubEnv("DJANGO_API_BASE_URL", "");
    const fetchMock = vi.fn(async (input: string | URL | Request) => {
      void input;
      return new Response('{"count":0,"next":null,"previous":null,"results":[]}', { headers: { "Content-Type": "application/json" } });
    });
    vi.stubGlobal("fetch", fetchMock);
    const response = await GET(new NextRequest("http://localhost:3000/backend-api/leaderboards/artists?date_from=2026-01-01"), context("leaderboards", "artists"));
    expect(response.status).toBe(200);
    expect(String(fetchMock.mock.calls[0]?.[0])).toBe("http://127.0.0.1:8000/api/v1/leaderboards/artists?date_from=2026-01-01&page=1");
  });

  it("proxies GET requests with query strings and preserves status and content type", async () => {
    vi.stubEnv("DJANGO_API_BASE_URL", "http://backend:8000/api/v1");
    vi.stubEnv("INTERNAL_API_SECRET", "internal-secret");
    const fetchMock = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      void input;
      void init;
      return new Response(JSON.stringify({
        count: 101,
        previous: null,
        results: Array.from({ length: 100 }, (_, id) => ({
          id, song: { id, title: "Song", artist: { name: "Artist" }, total_wins: 5 }, show: { slug: "test" },
          references: [{ reference_type: "video", url: "https://example.org", external_id: "hidden" }],
          milestones: { song_win: 2 }, moment: { body: "hidden" },
        })),
        next: "https://backend:8000/api/v1/wins?page=3",
      }), {
        status: 206,
        headers: { "Content-Type": "application/json; charset=utf-8" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(
      new NextRequest("https://kpopwins.info/backend-api/wins?page=2&show=music-bank", {
        headers: {
          "x-forwarded-for": "203.0.113.25",
          "x-real-ip": "203.0.113.25",
        },
      }),
      context("wins"),
    );

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, options] = fetchMock.mock.calls[0]!;
    expect(options).toBeDefined();
    if (!options) throw new Error("Expected proxy request options");
    const headers = new Headers(options.headers);
    expect(String(url)).toBe("http://backend:8000/api/v1/wins?show=music-bank&ordering=-date&page=1");
    expect(headers.get("X-Forwarded-Proto")).toBe("https");
    expect(headers.get("X-KpopWins-Internal-Key")).toBe("internal-secret");
    expect(headers.get("X-KpopWins-Public-Read")).toBe("1");
    expect(headers.has("X-Forwarded-For")).toBe(false);
    expect(headers.has("X-Real-IP")).toBe(false);
    expect(options.cache).toBe("no-store");
    expect(headers.has("cookie")).toBe(false);
    expect(headers.has("host")).toBe(false);
    expect(response.status).toBe(206);
    expect(response.headers.get("content-type")).toBe("application/json; charset=utf-8");
    const body = await response.text();
    const data = JSON.parse(body);
    expect(data).toMatchObject({
      count: 101,
      next: "/backend-api/wins?show=music-bank&ordering=-date&page=3",
      previous: "/backend-api/wins?show=music-bank&ordering=-date&page=1",
    });
    expect(data.results.map((row: { id: number }) => row.id)).toEqual(Array.from({ length: 20 }, (_, i) => i + 20));
    expect(data.results[0].references).toEqual([{ reference_type: "video", url: "https://example.org" }]);
    expect(body).not.toMatch(/hidden|total_wins/);
    expect(body).not.toContain("backend:8000");
  });

  it("passes through correction throttling without caching a visitor's denial", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ detail: "Wait" }, { status: 429, headers: { "Retry-After": "17" } })));
    const response = await POST(new NextRequest("https://kpopwins.info/backend-api/corrections", { method: "POST", body: "{}" }), context("corrections"));
    expect(response.status).toBe(429);
    expect(response.headers.get("retry-after")).toBe("17");
    expect(response.headers.get("cache-control")).toContain("no-store");
  });

  it("proxies POST bodies and their content type", async () => {
    vi.stubEnv("DJANGO_API_BASE_URL", "http://backend:8000/api/v1");
    const fetchMock = vi.fn(async (_url: URL, options: RequestInit) => {
      expect(options.headers instanceof Headers && options.headers.get("Content-Type")).toBe("application/json");
      expect(options.headers instanceof Headers && options.headers.has("X-KpopWins-Internal-Key")).toBe(false);
      expect(options.headers instanceof Headers && options.headers.get("X-Forwarded-For")).toBe("203.0.113.25");
      expect(options.headers instanceof Headers && options.headers.get("X-Real-IP")).toBe("203.0.113.25");
      expect(options.cache).toBe("no-store");
      expect(new TextDecoder().decode(options.body as ArrayBuffer)).toBe('{"record":"fixed"}');
      return new Response('{"detail":"accepted"}', {
        status: 202,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(
      new NextRequest("https://kpopwins.info/backend-api/corrections", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Cookie: "private=value",
          "X-Forwarded-For": "203.0.113.25",
          "X-Real-IP": "203.0.113.25",
        },
        body: '{"record":"fixed"}',
      }),
      context("corrections"),
    );

    expect(response.status).toBe(202);
    expect(await response.json()).toEqual({ detail: "accepted" });
  });

  it.each([undefined, "1", "invalid", "-1", "0"])('bounds streamed POST bytes with content-length %s', async (declaredLength) => {
    const cancel = vi.fn();
    let chunks = 0;
    const body = new ReadableStream<Uint8Array>({
      pull(controller) {
        chunks += 1;
        controller.enqueue(new Uint8Array(16385));
      },
      cancel,
    });
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const headers = new Headers({ "Content-Type": "application/json" });
    if (declaredLength !== undefined) headers.set("Content-Length", declaredLength);
    const response = await POST(new NextRequest("https://kpopwins.info/backend-api/corrections", {
      method: "POST", headers, body, duplex: "half",
    } as ConstructorParameters<typeof NextRequest>[1]), context("corrections"));

    expect(response.status).toBe(413);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(cancel).toHaveBeenCalledOnce();
    expect(chunks).toBeLessThanOrEqual(3);
  });

  it("rejects excessive declared length before reading the stream", async () => {
    const cancel = vi.fn();
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("https://kpopwins.info/backend-api/corrections", {
      method: "POST", headers: { "Content-Length": "32769" },
      body: new ReadableStream({ cancel }), duplex: "half",
    } as ConstructorParameters<typeof NextRequest>[1]);
    const reader = vi.spyOn(request.body!, "getReader");

    const response = await POST(request, context("corrections"));

    expect(response.status).toBe(413);
    expect(reader).not.toHaveBeenCalled();
    expect(cancel).toHaveBeenCalledOnce();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each(["", "{}", "malformed JSON", "x".repeat(32768)])("forwards bounded body case %# for backend validation", async (body) => {
    const fetchMock = vi.fn(async (_url: URL, options: RequestInit) => {
      expect(new TextDecoder().decode(options.body as ArrayBuffer)).toBe(body);
      return new Response("{}", { status: 400 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(new NextRequest("https://kpopwins.info/backend-api/corrections", {
      method: "POST", body,
    }), context("corrections"));

    expect(response.status).toBe(400);
    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it("accepts maximum-length correction fields serialized with surrogate escapes", async () => {
    const report = {
      page_or_record: "😀".repeat(300), correction: "😀".repeat(1000),
      supporting_source: "https://example.com/" + "😀".repeat(480),
      contact: "😀".repeat(200), website: "😀".repeat(300),
    };
    const body = JSON.stringify(report).replace(/[\u007f-\uffff]/g, (character) => `\\u${character.charCodeAt(0).toString(16).padStart(4, "0")}`);
    expect(new TextEncoder().encode(body).byteLength).toBeGreaterThan(16384);
    const fetchMock = vi.fn(async (_url: URL, options: RequestInit) => {
      expect(JSON.parse(new TextDecoder().decode(options.body as ArrayBuffer))).toEqual(report);
      return Response.json({ detail: "Report accepted." }, { status: 202 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(new NextRequest("https://kpopwins.info/backend-api/corrections", {
      method: "POST", headers: { "Content-Type": "application/json" }, body,
    }), context("corrections"));

    expect(response.status).toBe(202);
    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it("does not proxy writes to other backend endpoints", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const response = await POST(new NextRequest("https://kpopwins.info/backend-api/artists", {
      method: "POST", body: "{}",
    }), context("artists"));
    expect(response.status).toBe(404);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([["artists"], ["artists", "twice"], ["episodes"], ["sitemap"], ["corrections"], [".."], ["."], ["wins", ""]])("rejects unsafe path segments %j without fetching", async (...path) => {
    vi.stubEnv("DJANGO_API_BASE_URL", "http://backend:8000/api/v1");
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(new NextRequest("https://kpopwins.info/backend-api/wins"), context(...path));

    expect(response.status).toBe(404);
    expect(await response.json()).toEqual({ detail: "Not found." });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("returns a generic failure without exposing the internal URL", async () => {
    vi.stubEnv("DJANGO_API_BASE_URL", "http://backend:8000/api/v1");
    vi.stubGlobal("fetch", vi.fn(async () => { throw new Error("connect ECONNREFUSED http://backend:8000"); }));

    const response = await GET(
      new NextRequest("https://kpopwins.info/backend-api/wins"),
      context("wins"),
    );
    const body = await response.text();

    expect(response.status).toBe(502);
    expect(body).toContain("Backend service unavailable");
    expect(body).not.toContain("backend:8000");
    expect(body).not.toContain("DJANGO_API_BASE_URL");
  });
});
