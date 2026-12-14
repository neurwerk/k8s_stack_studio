import type { McpCatalogEntry, McpConnectionStatus, McpTool, McpCheckResult } from "./api/mcp";

export interface CheckState {
  result?: McpCheckResult;
  error?: string;
  checkedAt?: string;
  running?: boolean;
}

export interface IntegrationChecks {
  tools: McpTool[] | null;
  checks: Record<string, CheckState>;
  busy: boolean;
  message: string;
  retryUntil: number;
}

interface Driver {
  tools: (id: string, signal: AbortSignal) => Promise<McpTool[]>;
  check: (id: string, check: string, signal: AbortSignal) => Promise<McpCheckResult>;
  error: (error: unknown) => { message: string; retryAfter?: number };
}

export function skipReason(item: McpCatalogEntry, connection?: McpConnectionStatus): string {
  if (!item.permitted) return "permission";
  if (item.publication && item.publication.state !== "published") return "unpublished";
  if (item.authentication_model === "individual-authentication") {
    if (!connection || connection.message) return "statusUnavailable";
    if (connection.status === "connect required") return "needConnection";
    if (!["connected", "refresh pending"].includes(connection.status)) return "statusUnavailable";
  }
  return "";
}

export function needsMcpMetadataRefresh(item: McpCatalogEntry, connection: McpConnectionStatus | undefined,
  connectionsEnabled: boolean, connectionError: string): boolean {
  return item.permitted && (item.publication?.state === "unavailable" ||
    item.authentication_model === "individual-authentication" && connectionsEnabled &&
    (!!connectionError || !connection || !!connection.message || connection.status === "status unavailable"));
}

export function checkSummary(state: IntegrationChecks | undefined, t: (key: string, values?: Record<string, number>) => string): { label: string; failed: boolean } {
  if (!state) return { label: t("notChecked"), failed: false };
  const values = Object.values(state.checks);
  const failed = values.filter((value) => value.result?.status === "failed").length;
  const unavailable = values.filter((value) => !!value.error).length;
  const total = state.tools?.reduce((count, tool) => count + Object.keys(tool.checks).length, 0) ?? 0;
  const details: string[] = [];
  if (failed) details.push(t("nFailed", { n: failed, total }));
  if (unavailable) details.push(failed ? t("unavailableCount", { n: unavailable }) : t("nUnavailable", { n: unavailable, total }));
  if (state.busy) details.push(t("checking"));
  if (details.length) return { label: details.join(" · "), failed: failed > 0 };
  if (state.message) return { label: t(state.message), failed: false };
  if (!state.tools) return { label: t("notChecked"), failed: false };
  if (!total) return { label: t("noChecks"), failed: false };
  const passed = values.filter((value) => value.result?.status === "passed").length;
  const label = passed === total ? t("passed", { n: total }) : values.length
    ? t("completed", { n: passed, total }) : t("notChecked");
  return { label, failed: false };
}

// One controller per page visit. Three integration workers; tool calls within each
// integration are sequential. Refresh supersedes results, never overlaps its old run.
export class McpChecks {
  states: Record<string, IntegrationChecks> = {};
  private driver: Driver;
  private changed: (() => void) | null = null;
  private controller: AbortController | null = null;
  private versions = new Map<string, string>();
  private eligible = new Set<string>();
  private expanded = new Set<string>();
  private generations = new Map<string, number>();
  private queue = new Set<string>();
  private running = new Set<string>();
  private requested = new Set<string>();
  private cooldown = 0;

  constructor(driver: Driver) { this.driver = driver; }

  start(changed: () => void) {
    this.changed = changed;
    this.controller = new AbortController();
  }

  stop() {
    this.controller?.abort();
    this.controller = null;
    this.queue.clear();
    this.running.clear();
    this.versions.clear();
    this.eligible.clear();
    this.requested.clear();
    this.changed = null;
  }

  sync(items: McpCatalogEntry[], connections: Record<string, McpConnectionStatus>, revisions: Record<string, number>, pending: Record<string, boolean> = {}) {
    const ids = new Set(items.map((item) => item.id));
    for (const id of this.versions.keys()) {
      if (ids.has(id)) continue;
      this.queue.delete(id);
      this.eligible.delete(id);
      this.expanded.delete(id);
      this.versions.delete(id);
      this.generations.set(id, (this.generations.get(id) ?? 0) + 1);
      this.states = Object.fromEntries(Object.entries(this.states).filter(([key]) => key !== id));
    }
    for (const item of items) {
      const reason = pending[item.id] ? "refresh" : skipReason(item, connections[item.id]);
      const version = `${String(revisions[item.id] ?? 0)}:${reason}`;
      if (this.versions.get(item.id) === version) continue;
      this.versions.set(item.id, version);
      this.requested.delete(item.id);
      this.generations.set(item.id, (this.generations.get(item.id) ?? 0) + 1);
      const retryUntil = this.states[item.id]?.retryUntil ?? 0;
      const busy = !reason && this.expanded.has(item.id);
      this.states[item.id] = { tools: null, checks: {}, busy, message: reason, retryUntil };
      this.queue.delete(item.id);
      if (busy) this.queue.add(item.id);
      if (reason) this.eligible.delete(item.id);
      else this.eligible.add(item.id);
    }
    this.changed?.();
    // Deferring also makes React's setup/cleanup/setup replay start no requests.
    queueMicrotask(() => { this.pump(); });
  }

  toggle(id: string) {
    if (this.expanded.delete(id)) return;
    this.expanded.add(id);
    if (!this.states[id]?.tools) this.recheck(id, false);
  }

  recheck(id: string, invoke = true) {
    const state = this.states[id];
    if (!this.eligible.has(id) || !state || state.busy || Date.now() < state.retryUntil) return;
    this.generations.set(id, (this.generations.get(id) ?? 0) + 1);
    this.states[id] = { ...state, checks: {}, busy: true, message: "" };
    if (invoke) this.requested.add(id);
    this.queue.add(id);
    this.changed?.();
    this.pump();
  }

  private pump() {
    const controller = this.controller;
    if (!controller) return;
    for (const id of this.queue) {
      if (this.running.size >= 3) break;
      if (this.running.has(id)) continue;
      this.queue.delete(id);
      this.running.add(id);
      void this.run(id, controller).finally(() => {
        // An obsolete mount must not release a worker from the next mount.
        if (this.controller !== controller) return;
        this.running.delete(id);
        this.pump();
      });
    }
  }

  private async run(id: string, controller: AbortController) {
    const invoke = this.requested.delete(id);
    const generation = this.generations.get(id);
    const current = () => !controller.signal.aborted && generation === this.generations.get(id);
    const state = this.states[id];
    if (!state) return;
    const ready = async () => {
      while (current() && Date.now() < this.cooldown) {
        await new Promise<void>((resolve) => {
          const done = () => { clearTimeout(timer); controller.signal.removeEventListener("abort", done); resolve(); };
          const timer = setTimeout(done, this.cooldown - Date.now());
          controller.signal.addEventListener("abort", done, { once: true });
        });
      }
      return current();
    };
    const failure = (error: unknown) => {
      const value = this.driver.error(error);
      if (value.retryAfter !== undefined) {
        this.cooldown = Math.max(this.cooldown, Date.now() + value.retryAfter * 1000);
        state.retryUntil = this.cooldown;
      }
      return value.message;
    };
    try {
      if (!await ready()) return;
      const tools = await this.driver.tools(id, controller.signal);
      if (!current()) return;
      state.tools = tools;
      this.changed?.();
      // Expanding a row never invokes tools, including paid checks.
      if (!invoke) return;
      for (const [checkId] of tools.flatMap((tool) => Object.entries(tool.checks))) {
        if (!await ready()) return;
        state.checks[checkId] = { running: true };
        this.changed?.();
        try {
          const result = await this.driver.check(id, checkId, controller.signal);
          if (!current()) return;
          state.checks[checkId] = { result };
        } catch (error) {
          if (!current()) return;
          state.checks[checkId] = { error: failure(error), checkedAt: new Date().toISOString() };
        }
        this.changed?.();
      }
    } catch (error) {
      if (current()) state.message = failure(error);
    } finally {
      if (current()) { state.busy = false; this.changed?.(); }
    }
  }
}
