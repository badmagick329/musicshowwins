import { NextResponse, type NextRequest } from "next/server";
import { getServerApiBaseUrl } from "@/lib/api-server";
import { ArchiveRequestError, readPublicArchiveUncached } from "@/lib/archive-read";
import { ApiRequestError } from "@/lib/api-shared";
import { deliveryRetry } from "@/lib/proxy-rate-limit";

function limited(request: NextRequest, seconds: string) {
  const headers = { "Cache-Control": "private, no-store", "Retry-After": seconds };
  if (request.nextUrl.pathname.startsWith("/backend-api/") || request.headers.has("rsc")) {
    return NextResponse.json({ detail: "Too many requests. Please retry shortly." }, { status: 429, headers });
  }
  return new NextResponse(
    `<!doctype html><html lang="en"><meta name="viewport" content="width=device-width"><title>Try again shortly | KpopWins</title><main><h1>Give the archive a moment</h1><p>Please wait ${Number(seconds)} seconds, then <a href="">try again</a>.</p></main></html>`,
    { status: 429, headers: { ...headers, "Content-Type": "text/html; charset=utf-8" } },
  );
}

// Artist pages stream behind a loading screen, so a redirect from the page can
// only reach browsers as a meta refresh. Old numeric links get a real 308 here.
export async function proxy(request: NextRequest) {
  if (request.method !== "GET") return NextResponse.next();
  const retry = deliveryRetry(request);
  if (retry) return limited(request, String(retry));
  if (!/^\/artists\/\d+$/.test(request.nextUrl.pathname)) return NextResponse.next();
  const id = request.nextUrl.pathname.split("/")[2];
  let data: unknown;
  try {
    data = (await readPublicArchiveUncached(`${getServerApiBaseUrl()}/artists/${id}`, request.signal)).data;
  } catch (error) {
    if (error instanceof ApiRequestError && error.status === 404) return NextResponse.next();
    if (error instanceof ArchiveRequestError && error.status === 429) {
      return limited(request, error.retryAfter ?? "60");
    }
    throw error;
  }
  const slug = data && typeof data === "object" && "slug" in data ? data.slug : undefined;
  if (typeof slug !== "string" || !/^[a-z0-9_-]{1,200}$/.test(slug)) throw new Error("API returned an invalid artist slug.");
  const target = request.nextUrl.clone();
  target.pathname = `/artists/${slug}`;
  return NextResponse.redirect(target, 308);
}

export const config = {
  matcher: ["/", "/artists/:path*", "/songs/:path*", "/wins", "/rankings", "/shows", "/backend-api/:path*"],
};
