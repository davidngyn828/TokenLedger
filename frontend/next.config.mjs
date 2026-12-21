/** The browser only ever talks to this Next server; /api/* is proxied to the FastAPI backend (no CORS needed). */
const API_URL = process.env.API_URL || "http://localhost:8000";

/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "standalone",
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API_URL}/:path*` }];
  },
};
export default nextConfig;
