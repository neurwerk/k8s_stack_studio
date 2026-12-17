import { apiGet } from "@/lib/api/client";

export type MonitoringWindow = "1h" | "24h" | "7d";

interface Traffic {
  requests: number | null;
  rejected: number | null;
  errors: number | null;
}

export interface Sample extends Traffic {
  time: number;
  streams: number | null;
  analyses: number | null;
  queued: number | null;
  cpu: number | null;
  memory: number | null;
  watts: number | null;
}

interface GPU {
  index: number;
  model: string | null;
  history: (number | null)[];
  average: number | null;
  high_percent: number | null;
  partial: boolean;
}

export interface ServerReadings {
  id: string;
  name: string;
  kind: "physical" | "vm";
  host: string | null;
  node: boolean;
  proxmox: boolean;
  online: boolean | null;
  receive_bytes_per_second: number | null;
  transmit_bytes_per_second: number | null;
  read_bytes_per_second: number | null;
  write_bytes_per_second: number | null;
  filesystems?: { mountpoint: string; available_bytes: number; usable_bytes: number }[];
  gpu: boolean;
  power: boolean;
  gpus: GPU[];
  cpu: number | null;
  memory: number | null;
  watts: number | null;
  power_average_seconds: number | null;
  kwh: number | null;
}

export interface Overview {
  today: string;
  partial: boolean;
  traffic_complete: boolean;
  totals: Traffic;
  current: Traffic;
  samples: Sample[];
  servers: ServerReadings[];
  electricity: { currency: string; price_per_kwh: number } | null;
}

export function fetchMonitoring(window: MonitoringWindow, signal: AbortSignal) {
  return apiGet<Overview>("/monitoring", { window }, signal);
}
