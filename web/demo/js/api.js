/**
 * Acceso a la API del dashboard (dashboard.py).
 *
 * - fetchState():  GET /api/state   -> snapshot real de Docker
 * - runAction():   GET /api/run     -> salida en vivo (SSE) de demo_redes.py
 */

const STATE_URL = "/api/state";
const RUN_URL = "/api/run";

export async function fetchState() {
  const res = await fetch(STATE_URL, { cache: "no-store" });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function addPc() {
  const res = await fetch("/api/pcs", { method: "POST" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

export async function removePc(name) {
  const res = await fetch(`/api/pcs/${encodeURIComponent(name)}`, { method: "DELETE" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

/**
 * Ejecuta una acción real del laboratorio y transmite su consola.
 *
 * @param {string} action  dora | traffic | dnat | dhcp | nat | conntrack | ping ...
 * @param {{onLine?: Function, onDone?: Function, onError?: Function}} handlers
 * @returns {EventSource}
 */
export function runAction(action, { onLine, onDone, onError } = {}) {
  const source = new EventSource(`${RUN_URL}?action=${encodeURIComponent(action)}`);
  let finished = false;

  source.onmessage = (event) => {
    let payload;
    try {
      payload = JSON.parse(event.data);
    } catch {
      return;
    }
    if (payload.line !== undefined) onLine?.(payload.line);
    if (payload.done) {
      finished = true;
      source.close();
      onDone?.(payload.code);
    }
  };

  source.onerror = () => {
    if (finished) return;
    source.close();
    onError?.();
  };

  return source;
}
