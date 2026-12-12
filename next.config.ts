import path from "node:path";
import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  outputFileTracingRoot: path.join(__dirname),
  async rewrites() {
    if (process.env.NODE_ENV === "development") {
      return [
        {
          source: "/api/v1/:path*",
          destination: "http://127.0.0.1:8000/api/v1/:path*",
        },
        {
          source: "/api/mcp/:path*",
          destination: "http://127.0.0.1:8000/api/mcp/:path*",
        },
      ];
    }
    return [];
  },
};

export default nextConfig;
