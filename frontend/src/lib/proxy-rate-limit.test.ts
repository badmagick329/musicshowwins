import { NextRequest } from "next/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("server-only", () => ({}));
import { proxy } from "../proxy";

function visit(path: string, client: number, headers = {}) {
  return proxy(new NextRequest("https://kpopwins.info" + path, {
    headers: { "x-forwarded-for": "203.0.113.99, 2001:db8::" + client, ...headers },
  }));
}

describe("catalogue delivery", () => {
  it("shares a rolling window across HTML, RSC and browser JSON and isolates denials", async () => {
    vi.useFakeTimers();
    try {
      for (let n = 1; n <= 12; n++) {
        const path = (n % 2 ? "/backend-api" : "") + "/wins?page=" + (n + 1);
        expect((await visit(path, 1, { rsc: "1" })).status).toBe(200);
      }
      const denied = await visit("/backend-api/wins?artist=42", 1);
      expect(denied.status).toBe(429);
      expect(denied.headers.get("cache-control")).toContain("no-store");
      expect(denied.headers.get("retry-after")).toBe("60");
      expect(await denied.json()).toHaveProperty("detail");
      expect((await visit("/wins?artist=42", 1)).status).toBe(429);
      expect((await visit("/wins?artist=42", 2)).status).toBe(200);
      expect((await visit("/wins?page=2&_rsc=b", 1)).status).toBe(200);
      vi.advanceTimersByTime(60_000);
      expect((await visit("/wins?artist=42", 1)).status).toBe(200);
    } finally { vi.useRealTimers(); }
  });

  it("defers fresh deep links in a rotating sweep without shutting out returning fans", async () => {
    await visit("/songs", 3);
    for (let n = 1; n <= 32; n++) await visit("/wins?song=" + n, n + 10);
    const denied = await visit("/wins?song=501", 70, { "next-router-prefetch": "1" });
    expect(denied.status).toBe(429);
    expect(denied.headers.get("retry-after")).toBe("5");
    expect((await visit("/wins?song=501", 71)).status).toBe(200);
    expect((await visit("/wins?song=501", 70)).status).toBe(429);
    vi.useFakeTimers();
    try {
      vi.advanceTimersByTime(5000);
      expect((await visit("/wins?song=501", 70)).status).toBe(200);
    } finally { vi.useRealTimers(); }
    expect((await visit("/wins?song=502", 3)).status).toBe(200);
    expect((await visit("/wins", 72)).status).toBe(200);
  });
});
