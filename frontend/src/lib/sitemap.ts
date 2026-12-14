import "server-only";
import { createHash, randomUUID } from "node:crypto";
import { readFile, rename, unlink, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { buildServerApiUrl, internalRequestHeaders } from "@/lib/api-server";
import { siteUrl } from "@/lib/seo";

const hubs = ["/", "/artists", "/songs", "/wins", "/shows", "/about", "/rankings"];
const digest = (xml: string) => createHash("sha256").update(xml).digest("hex");
type Snapshot = { xml: string; version: string; published: number };

function detailPaths(items: unknown, kind: "artists" | "songs") {
  if (!Array.isArray(items) || !items.length) throw new Error(`Missing sitemap ${kind}`);
  const ids = new Set<number>();
  return items.map((item) => {
    if (!Number.isSafeInteger(item?.id) || item.id < 1 || ids.has(item.id)) {
      throw new Error(`Invalid sitemap ${kind} ID`);
    }
    ids.add(item.id);
    if (kind === "songs") return `/songs/${item.id}`;
    // Only canonical slug characters can reach XML. Numeric IDs redirect.
    const slug = item.slug;
    if (typeof slug !== "string" || !/^[a-z0-9_-]{1,200}$/.test(slug) || /^\d+$/.test(slug)) {
      throw new Error("Invalid artist slug");
    }
    return `/artists/${slug}`;
  });
}

async function generate(publicRead: boolean): Promise<Snapshot> {
  const headers = internalRequestHeaders();
  if (publicRead) headers["X-KpopWins-Public-Read"] = "1";
  const response = await fetch(buildServerApiUrl("/sitemap"), {
    headers, cache: "no-store", redirect: "error", signal: AbortSignal.timeout(8000),
  });
  if (response.status !== 200) throw new Error(`Sitemap source returned ${response.status}`);
  const source = await response.json();
  const artists = detailPaths(source?.artists, "artists");
  const songs = detailPaths(source?.songs, "songs");
  const paths = [...hubs, ...artists, ...songs];
  if (response.headers.get("X-Sitemap-Counts") !== `${artists.length},${songs.length}` ||
      new Set(paths).size !== paths.length || paths.length > 50000) {
    throw new Error("Incomplete or duplicate sitemap");
  }
  const xml = [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ...paths.map(path => `<url><loc>${siteUrl}${path}</loc></url>`),
    '</urlset>', '',
  ].join("\n");
  return { xml, version: digest(xml), published: Date.now() };
}

// Only authenticated warming writes. A reader sees the previous complete
// snapshot until the new one is closed and renamed on the same volume.
export async function publishSitemap() {
  const directory = process.env.SITEMAP_DIRECTORY;
  if (!directory) return;
  const snapshot = await generate(false);
  const temp = join(directory, `sitemap-${randomUUID()}.tmp`);
  try {
    await writeFile(temp, JSON.stringify(snapshot), { flag: "wx" });
    await rename(temp, join(directory, "sitemap.json"));
  } finally {
    await unlink(temp).catch(() => {});
  }
}

export async function readSitemap(): Promise<Snapshot> {
  const directory = process.env.SITEMAP_DIRECTORY;
  if (!directory) return generate(true);
  const snapshot = JSON.parse(await readFile(join(directory, "sitemap.json"), "utf8"));
  if (!Number.isSafeInteger(snapshot.published) || typeof snapshot.xml !== "string" ||
      !snapshot.xml.endsWith("</urlset>\n") || digest(snapshot.xml) !== snapshot.version) {
    throw new Error("Damaged sitemap snapshot");
  }
  return snapshot;
}
