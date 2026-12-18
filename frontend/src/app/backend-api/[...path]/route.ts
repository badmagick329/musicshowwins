import type { NextRequest } from "next/server";
import { getServerApiBaseUrl } from "@/lib/api-server";
import { ArchiveRequestError } from "@/lib/archive-read";
import { ApiRequestError } from "@/lib/api-shared";
import { readPublicView } from "@/lib/public-archive";

type RouteContext = { params: Promise<{ path: string[] }> };
// Covers all 2,300 permitted characters even as twelve-byte surrogate escapes.
const MAX_CORRECTION_BODY_BYTES = 32_768;

class BodyTooLarge extends Error {}

async function correctionBody(request: NextRequest) {
  const declaredLength = request.headers.get("content-length");
  if (declaredLength && /^\d+$/.test(declaredLength) && Number(declaredLength) > MAX_CORRECTION_BODY_BYTES) {
    void request.body?.cancel().catch(() => {});
    throw new BodyTooLarge();
  }
  if (!request.body) return new ArrayBuffer(0);

  const reader = request.body.getReader();
  const bytes = new Uint8Array(MAX_CORRECTION_BODY_BYTES);
  let size = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) return bytes.buffer.slice(0, size);
      if (value.byteLength > MAX_CORRECTION_BODY_BYTES - size) {
        void reader.cancel().catch(() => {});
        throw new BodyTooLarge();
      }
      bytes.set(value, size);
      size += value.byteLength;
    }
  } finally {
    reader.releaseLock();
  }
}

function upstreamUrl(request: NextRequest, path: string[]) {
  if (path.some((segment) => segment === "" || segment === "." || segment === "..")) return null;
  const configured = getServerApiBaseUrl();
  const base = new URL(configured.endsWith("/") ? configured : `${configured}/`);
  if (base.protocol !== "http:" && base.protocol !== "https:") {
    throw new Error("Backend is unavailable");
  }
  const encodedPath = path.map(encodeURIComponent).join("/");
  const upstream = new URL(encodedPath, base);
  const basePath = base.pathname.endsWith("/") ? base.pathname : `${base.pathname}/`;
  if (!upstream.pathname.startsWith(basePath)) return null;
  upstream.search = request.nextUrl.search;
  return upstream;
}

function sanitizedText(value: string) {
  const configured = getServerApiBaseUrl();
  const base = new URL(configured.endsWith("/") ? configured.slice(0, -1) : configured);
  const basePath = base.pathname.replace(/\/$/, "");
  let result = value;
  for (const protocol of ["http:", "https:"]) {
    result = result.replaceAll(`${protocol}//${base.host}${basePath}`, "/backend-api");
    result = result.replaceAll(`${protocol}//${base.host}`, "");
  }
  return result;
}

function failure(status: number, detail: string, retryAfter?: string | null) {
  const headers = new Headers({ "Cache-Control": "private, no-store" });
  if (retryAfter) headers.set("Retry-After", retryAfter);
  return Response.json({ detail }, { status, headers });
}

async function proxy(request: NextRequest, context: RouteContext) {
  try {
    const { path } = await context.params;
    if (request.method !== "GET" && (request.method !== "POST" || (path.length !== 1 || path[0] !== "corrections"))) {
      return failure(404, "Not found.");
    }
    const target = upstreamUrl(request, path);
    if (!target) return failure(404, "Not found.");
    if (request.method === "GET") {
      const upstream = await readPublicView(`/${path.map(encodeURIComponent).join("/")}`, target.href, request.signal);
      return new Response(sanitizedText(JSON.stringify(upstream.data)), {
        status: upstream.status,
        headers: { "Content-Type": upstream.contentType || "application/json", "Cache-Control": "private, no-store" },
      });
    }
    const headers = new Headers({ "X-Forwarded-Proto": "https" });
    const forwardedFor = request.headers.get("x-forwarded-for");
    const realIp = request.headers.get("x-real-ip");
    if (forwardedFor) headers.set("X-Forwarded-For", forwardedFor);
    if (realIp) headers.set("X-Real-IP", realIp);
    const contentType = request.headers.get("content-type");
    if (contentType) headers.set("Content-Type", contentType);

    const upstream = await fetch(target, {
      method: request.method,
      headers,
      body: await correctionBody(request),
      credentials: "omit",
      cache: "no-store",
      redirect: "manual",
    });
    const responseHeaders = new Headers({ "Cache-Control": "private, no-store" });
    const retryAfter = upstream.headers.get("retry-after");
    if (retryAfter) responseHeaders.set("Retry-After", retryAfter);
    const upstreamContentType = upstream.headers.get("content-type");
    if (upstreamContentType) responseHeaders.set("Content-Type", upstreamContentType);
    const isText = upstreamContentType?.includes("json") || upstreamContentType?.startsWith("text/");
    const body = upstream.status === 204 || upstream.status === 304
      ? null
      : isText
        ? sanitizedText(await upstream.text())
        : upstream.body;
    return new Response(body, {
      status: upstream.status,
      headers: responseHeaders,
    });
  } catch (error) {
    if (error instanceof ApiRequestError) {
      const detail = error.status === 429 ? "Too many requests." : error.status === 404 ? "Not found." : "Backend request failed.";
      return failure(error.status, detail, error instanceof ArchiveRequestError ? error.retryAfter : null);
    }
    if (error instanceof BodyTooLarge) {
      return failure(413, "Request body too large.");
    }
    return failure(502, "Backend service unavailable.");
  }
}

export const GET = proxy;
export const POST = proxy;
