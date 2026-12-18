import { createHmac } from "node:crypto";
import { isIP } from "node:net";
import { DatabaseSync } from "node:sqlite";
import { join } from "node:path";
import type { NextRequest } from "next/server";

// All Next workers in one standalone container share this transient ledger.
// A deployment clears it. The database-backed budget for cache misses remains
// independent, including across replicas.
let db: DatabaseSync | undefined;
function ledger() {
  if (db) return db;
  const store = new DatabaseSync(process.env.NODE_ENV === "test" ? ":memory:" : join(process.cwd(), ".next", "delivery.sqlite"));
  store.exec(`
    PRAGMA busy_timeout=1000;
    PRAGMA journal_mode=WAL;
    PRAGMA synchronous=NORMAL;
    CREATE TABLE IF NOT EXISTS reads (
      time INTEGER NOT NULL, client TEXT NOT NULL, target TEXT NOT NULL, kind TEXT NOT NULL,
      deferred INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS client_time ON reads(client, time);
    CREATE INDEX IF NOT EXISTS kind_time ON reads(kind, time);
    CREATE INDEX IF NOT EXISTS expiry ON reads(time);
  `);
  db = store;
  return db;
}

function fingerprint(value: string) {
  return createHmac("sha256", process.env.INTERNAL_API_SECRET || "local").update(value).digest("hex").slice(0, 24);
}

function classify(request: NextRequest) {
  const { pathname, searchParams } = request.nextUrl;
  const path = pathname.replace(/^\/backend-api/, "").replace(/\/$/, "");
  const page = Number(searchParams.get("page")) || 1;
  const song = searchParams.get("song")?.trim();
  const artist = searchParams.get("artist")?.trim();
  // Ignore RSC tokens, tracking parameters and query order. Prefetch headers
  // are client-controlled and cannot exempt a read that contains actual data.
  if (path === "/wins" && (song || artist || page > 1 || searchParams.get("search") ||
      searchParams.get("show") || searchParams.get("year") || searchParams.get("date_from") || searchParams.get("date_to"))) {
    const key = ["song", "artist", "search", "show", "year", "date_from", "date_to"]
      .map(k => searchParams.get(k)?.trim() || "");
    return { kind: "wins", target: fingerprint(JSON.stringify([page, ...key])) };
  }
  return { kind: "archive", target: fingerprint(path + ":" + page) };
}

export function deliveryRetry(request: NextRequest, now = Date.now()): number {
  if (process.env.ARCHIVE_DELIVERY_LIMITS === "off") return 0;
  const forwarded = request.headers.get("x-forwarded-for")?.split(",").at(-1)?.trim() || "";
  const client = fingerprint(isIP(forwarded) ? forwarded : "shared");
  const { kind, target } = classify(request);
  const store = ledger();
  store.exec("BEGIN IMMEDIATE");
  try {
    store.prepare("DELETE FROM reads WHERE time <= ?").run(now - 180_000);
    const recent = store.prepare("SELECT time, kind, target, deferred FROM reads WHERE client=? AND time>? ORDER BY time")
      .all(client, now - 60_000);
    const hold = recent.find(row => row.deferred && row.target === target && Number(row.time) + 5000 > now);
    if (hold) return Math.ceil((Number(hold.time) + 5000 - now) / 1000);
    const same = recent.filter(row => row.kind === kind);
    const distinct = new Set(same.map(row => row.target));
    const broad = !distinct.has(target) && distinct.size >= (kind === "wins" ? 12 : 48);
    if (recent.length >= 120 || broad) {
      const first = recent.length >= 120 ? recent[0] : same[0];
      return Math.max(1, Math.ceil((Number(first.time) + 60_000 - now) / 1000));
    }

    let retry = 0;
    if (kind === "wins" && !recent.length) {
      // A rotating sweep is many first visits to different deep links. Defer
      // only new targets during the burst. A retry, a second visitor to that
      // link and fans already navigating the archive all retain access.
      const burst = store.prepare(`SELECT count(DISTINCT client) AS clients,
        count(DISTINCT target) AS targets, max(target = ?) AS seen
        FROM reads WHERE kind='wins'`).get(target)!;
      if (!burst.seen && Number(burst.clients) >= 16 && Number(burst.targets) >= 32) retry = 5;
    }
    store.prepare("INSERT INTO reads VALUES (?, ?, ?, ?, ?)").run(now, client, target, kind, Number(retry > 0));
    // Bound state even if every request uses a fresh address.
    store.exec("DELETE FROM reads WHERE rowid <= (SELECT max(rowid) FROM reads) - 16000");
    return retry;
  } finally {
    store.exec("COMMIT");
  }
}
