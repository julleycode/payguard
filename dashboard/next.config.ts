import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  async rewrites() {
    return [
      {
        source: "/dashboard/:path*",
        destination: "http://127.0.0.1:8000/dashboard/:path*",
      },
    ];
  },
};

export default nextConfig;
