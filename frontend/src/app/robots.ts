import type { MetadataRoute } from "next";
import { siteUrl } from "@/lib/seo";

export default function robots(): MetadataRoute.Robots {
  return {
    rules: [
      { userAgent: ["GPTBot", "ClaudeBot", "CCBot", "Google-Extended"], disallow: "/" },
      { userAgent: "Applebot-Extended", disallow: "/" },
      { userAgent: "__usage_ai-training", disallow: "/" },
      { userAgent: "*", allow: "/", disallow: ["/backend-api/", "/health", "/ingest/"] },
    ],
    sitemap: `${siteUrl}/sitemap.xml`,
    host: siteUrl,
  };
}
