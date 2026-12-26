export type DevDiagScalar = string | number | boolean;

export interface DevDiagEvent {
  t_ms: number;
  layer: 'window' | 'host' | 'engine';
  kind: string;
  id: string;
  fields: Record<string, DevDiagScalar>;
}

export interface DevDiagSnapshot {
  marker: string;
  layer: 'window';
  capacity: number;
  recorded: number;
  dropped: number;
  events: DevDiagEvent[];
}

export interface HostDevDiagReport {
  marker: string;
  layer: 'host';
  capacity: number;
  recorded: number;
  dropped: number;
  events: DevDiagEvent[];
}

export interface DevDiagReport {
  marker: string;
  window: DevDiagSnapshot;
  host: HostDevDiagReport | null;
  events: DevDiagEvent[];
}
