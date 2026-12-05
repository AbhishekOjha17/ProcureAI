"use client";
// Browser-side calls always go through the Next.js proxy (same origin, cookie auth).
export async function api<T = any>(path: string, init?: RequestInit & { json?: unknown }): Promise<T> {
  const opts: RequestInit = { ...init, cache: "no-store" };
  if (init?.json !== undefined) {
    opts.method = opts.method || "POST";
    opts.headers = { "Content-Type": "application/json" };
    opts.body = JSON.stringify(init.json);
  }
  const r = await fetch(`/api/proxy/${path.replace(/^\//, "")}`, opts);
  if (r.status === 401) { window.location.href = "/login"; throw new Error("not logged in"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `request failed (${r.status})`);
  return data as T;
}

export const inr = (n?: number | null) =>
  n == null ? "—" : "₹" + Math.round(n).toLocaleString("en-IN");
export const pct = (n?: number | null, d = 0) => (n == null ? "—" : `${(n * 100).toFixed(d)}%`);

export async function waitForJob(jobId: string, timeoutMs = 60000): Promise<any> {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    const j = await api(`jobs/${jobId}`);
    if (!["queued", "running"].includes(j.status)) return j;
    await new Promise((r) => setTimeout(r, 700));
  }
  throw new Error("job is taking too long");
}

// Run one skill as a traced job (shows in Agent anatomy; proposals become approvals). Returns the step's envelope.
export async function runSkill(skill: string, input: Record<string, unknown>, onJob?: (id: string) => void): Promise<{ env: any; jobId: string }> {
  const { job_id } = await api("jobs", { json: { template: "single", args: { skill, input } } });
  onJob?.(job_id);
  const j = await waitForJob(job_id, 120000);
  const step = (j.steps || [])[0];
  if (!step?.output) throw new Error(step?.error || `the ${skill} step did not finish (${j.status})`);
  return { env: step.output, jobId: job_id };
}

export async function upload(path: string, form: FormData): Promise<any> {
  const r = await fetch(`/api/proxy/${path}`, { method: "POST", body: form });
  if (r.status === 401) { window.location.href = "/login"; throw new Error("not logged in"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `upload failed (${r.status})`);
  return data;
}
