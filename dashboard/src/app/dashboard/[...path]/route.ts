// Forwards dashboard calls to the PayGuard API and adds the API key on the server.
// Access to this route is checked in src/proxy.ts.

export const dynamic = "force-dynamic";

const BACKEND = process.env.PAYGUARD_API_URL || "http://127.0.0.1:8000";

async function forward(request: Request) {
  const { pathname, search } = new URL(request.url);
  const headers = new Headers({ "X-API-Key": process.env.PAYGUARD_API_KEY || "" });
  for (const name of ["accept", "content-type"]) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }

  try {
    const upstream = await fetch(new URL(pathname + search, BACKEND), {
      method: request.method,
      headers,
      body: request.method === "GET" ? undefined : await request.text(),
      cache: "no-store",
      signal: request.signal,
    });
    return new Response(upstream.body, {
      status: upstream.status,
      headers: {
        "Content-Type": upstream.headers.get("content-type") || "application/json",
        "Cache-Control": "no-store, no-transform",
      },
    });
  } catch {
    return Response.json({ detail: "PayGuard API unreachable" }, { status: 502 });
  }
}

export { forward as GET, forward as PATCH, forward as POST };
