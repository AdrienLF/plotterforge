// The two fetch helpers every API module shares. Both throw the server's
// `error` field rather than a bare status, so callers can surface what actually
// went wrong.

async function responseError(response: Response) {
  const payload = (await response.json().catch(() => ({}))) as { error?: string };
  return payload.error || response.statusText;
}

export async function jget<Payload>(url: string): Promise<Payload> {
  const r = await fetch(url);
  if (!r.ok) throw new Error(await responseError(r));
  return r.json() as Promise<Payload>;
}

export async function jpost<Payload, Body = unknown>(
  url: string,
  body?: Body,
  method = "POST",
): Promise<Payload> {
  const r = await fetch(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) throw new Error(await responseError(r));
  return r.json() as Promise<Payload>;
}

// Svelte's deeply reactive state is a Proxy, which structuredClone rejects.
// Generator settings are JSON data already, so serialize them when crossing
// between API payloads, composition snapshots, and reactive state.
export function cloneData<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}
