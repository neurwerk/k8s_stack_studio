import { apiGet } from "./client";

export interface DownloadEntry {
  title: string;
  description: string;
}

export function fetchDownloads(signal: AbortSignal): Promise<Record<string, DownloadEntry>> {
  return apiGet("/downloads", undefined, signal);
}
