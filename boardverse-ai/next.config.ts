import type { NextConfig } from "next";

const BACKEND_INTERNAL_ORIGIN = (
  process.env.BACKEND_INTERNAL_URL?.trim() || "http://127.0.0.1:8000"
).replace(/\/+$/, "");

const nextConfig: NextConfig = {
  cacheComponents: true,
  partialPrefetching: true,
  async rewrites() {
    return [
      {
        source: "/api/v1/video/:videoId/frames/:frameId/:kind",
        destination: `${BACKEND_INTERNAL_ORIGIN}/api/v1/video/:videoId/frames/:frameId/:kind`,
      },
      {
        source: "/api/v1/video/:videoId/ocr/results/:frameId/processed-image",
        destination: `${BACKEND_INTERNAL_ORIGIN}/api/v1/video/:videoId/ocr/results/:frameId/processed-image`,
      },
      {
        source: "/api/v1/video/:videoId/ocr/results/:frameId/mask-image",
        destination: `${BACKEND_INTERNAL_ORIGIN}/api/v1/video/:videoId/ocr/results/:frameId/mask-image`,
      },
      {
        source: "/api/v1/video/:videoId/ocr/results/:frameId/equation-crop",
        destination: `${BACKEND_INTERNAL_ORIGIN}/api/v1/video/:videoId/ocr/results/:frameId/equation-crop`,
      },
      {
        source: "/api/v1/notes/:videoId/frames/:frameId/clean-image",
        destination: `${BACKEND_INTERNAL_ORIGIN}/api/v1/notes/:videoId/frames/:frameId/clean-image`,
      },
      {
        source: "/api/v1/notes/:videoId/pdf/preview",
        destination: `${BACKEND_INTERNAL_ORIGIN}/api/v1/notes/:videoId/pdf/preview`,
      },
      {
        source: "/api/v1/notes/:videoId/pdf/download",
        destination: `${BACKEND_INTERNAL_ORIGIN}/api/v1/notes/:videoId/pdf/download`,
      },
      {
        source: "/api/v1/:path*",
        destination: `${BACKEND_INTERNAL_ORIGIN}/api/v1/:path*`,
      },
    ];
  },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
