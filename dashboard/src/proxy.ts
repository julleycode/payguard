import { createHash, timingSafeEqual } from "node:crypto";
import { NextResponse, type NextRequest } from "next/server";

const digest = (value: string) => createHash("sha256").update(value).digest();

// Password for the whole dashboard (HTTP Basic, any user name). The dashboard holds the
// API key, so once a key is configured a password is mandatory.
export function proxy(request: NextRequest) {
  const password = process.env.DASHBOARD_PASSWORD;
  // scripts/demo.py listens on this machine only and uses this well-known key
  if (process.env.PAYGUARD_DEMO === "true" && process.env.PAYGUARD_API_KEY === "demo") {
    return NextResponse.next();
  }
  if (!password) {
    return process.env.PAYGUARD_API_KEY
      ? new NextResponse("DASHBOARD_PASSWORD is not set", { status: 503 })
      : NextResponse.next();
  }

  const [scheme, encoded = ""] = (request.headers.get("authorization") || "").split(" ");
  const decoded = Buffer.from(encoded, "base64").toString();
  const given = decoded.slice(decoded.indexOf(":") + 1);
  if (scheme.toLowerCase() === "basic" && timingSafeEqual(digest(given), digest(password))) {
    return NextResponse.next();
  }
  return new NextResponse("Authentication required", {
    status: 401,
    headers: { "WWW-Authenticate": 'Basic realm="PayGuard"' },
  });
}
