import type { MountKind, SitePlan } from './siteplan/schema.ts';

export type ContainerStatus = 'occupied' | 'empty' | 'unknown' | 'unrecorded';

export type SpatialCoord = {
  level_id: string;
  x_m: number;
  y_m: number;
  z_m?: number | null;
  mount?: MountKind | null;
};

export type Category = {
  id: number;
  name: string;
  description: string;
  container_count: number;
  created_at: string;
};

export type Container = {
  id: string;
  kind: string;
  label: string;
  labelled: boolean;
  status: ContainerStatus;
  categories: string[];
  notes: string;
  location_segments: string[];
  location_path: string;
  spatial: SpatialCoord | null;
  attrs: Record<string, string>;
  updated_at: string;
  updated_by: string;
};

export type SitePlanState = {
  plan: SitePlan | null;
  plan_id: string | null;
  revision: number;
  updated_at: string | null;
  synced_at: string | null;
  editor_url: string | null;
  upstream_configured: boolean;
  stale: boolean;
  error: string | null;
};

export type StorageStats = {
  total_containers: number;
  occupied: number;
  empty: number;
  unknown: number;
  unrecorded: number;
  labelled: number;
  placed: number;
  categories: number;
};

export type ViewerInfo = {
  role: 'admin' | 'viewer';
  can_edit: boolean;
  auth_required: boolean;
};

export type StorageSnapshot = {
  categories: Category[];
  containers: Container[];
  siteplan: SitePlanState;
  stats: StorageStats;
  viewer: ViewerInfo;
};
