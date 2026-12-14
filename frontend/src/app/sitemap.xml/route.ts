import { readSitemap } from "@/lib/sitemap";

export const dynamic = "force-dynamic";

export async function GET() {
  const time = new Date().toISOString();
  try {
    const { xml, version, published } = await readSitemap();
    const age = Math.max(0, Math.floor((Date.now() - published) / 1000));
    const bytes = Buffer.byteLength(xml);
    console.info(JSON.stringify({ event: "sitemap", time, status: 200, version, age, bytes }));
    return new Response(xml, { headers: {
      "Content-Type": "application/xml; charset=utf-8",
      "Cache-Control": "public, max-age=0, must-revalidate",
      "X-Sitemap-Version": version,
      "X-Sitemap-Age": String(age),
    } });
  } catch {
    // First boot can precede the deploy's warm job. Never cache an empty success.
    console.error(JSON.stringify({ event: "sitemap", time, status: 503, version: null, bytes: 0 }));
    return new Response(null, { status: 503, headers: { "Retry-After": "60", "Cache-Control": "no-store" } });
  }
}
