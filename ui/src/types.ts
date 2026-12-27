export interface LocalGpuInfo {
  index: number;
  name: string;
  vram_total_mib: number;
  vram_used_mib: number;
  vram_free_mib: number;
  vram_total_gb: number;
  vram_used_gb: number;
  vram_free_gb: number;
  utilization_pct: number | null;
  temperature_c: number | null;
  driver_version: string;
  power_draw_w: number | null;
  power_limit_w: number | null;
}

export interface LocalPythonEnv {
  executable: string;
  source: string;
  version?: string | null;
  torch_available?: boolean;
  torch_version?: string | null;
  cuda_available?: boolean;
}

export interface LocalSnapshot {
  available: boolean;
  host_os: string;
  python_version: string;
  cpu_count: number;
  ram_total_gb: number;
  ram_used_gb: number;
  gpus: LocalGpuInfo[];
  primary: LocalGpuInfo | null;
  processes: Array<{ pid: number | null; process_name: string; used_memory_mib: number | null }>;
  error: string | null;
  python_env?: LocalPythonEnv;
  kernel_active?: boolean;
}

export interface CatalogModel {
  accelerator: string;
  category: "cpu" | "gpu" | "tpu";
  vram_gb: number;
  vram: string;
  ram_standard: string;
  ram_high_mem: string | null;
  supports_high_mem: boolean;
  rate_standard: number | null;
  rate_high_mem: number | null;
  rate_standard_source: string;
  rate_high_mem_source: string;
  rate_observed_at: string | null;
  eligible: boolean;
  est_max_hours: number | null;
  est_high_mem_hours: number | null;
  note: string;
}

export interface RuntimeSpecs {
  hostname?: string | null;
  cwd?: string | null;
  probed_at?: string | null;
  python?: string;
  python_version?: string | null;
  cpu_count?: number;
  cuda?: string | null;
  cuda_version?: string | null;
  torch?: string | null;
  torch_version?: string | null;
  ram_total_gb?: number | null;
  ram_used_gb?: number | null;
  disk_total_gb?: number | null;
  disk_used_gb?: number | null;
  gpu_name?: string | null;
  gpu_vram_used_gb?: number | null;
  gpu_vram_total_gb?: number | null;
  gpu_util_pct?: number | null;
  gpu_temp_c?: number | null;
  gpu?: {
    name: string;
    vram_used_gb: number;
    vram_total_gb: number;
    utilization_pct: number | null;
    temperature_c: number | null;
    driver: string;
  } | null;
}

export interface EstimatedRuntimeSpecs {
  vram?: string;
  ram_standard?: string;
  ram_high_mem?: string | null;
  supports_high_mem?: boolean;
  rate_standard?: number | null;
  rate_high_mem?: number | null;
  note?: string;
}

export interface AssignmentItem {
  name: string;
  endpoint: string;
  hardware: string;
  variant: string;
  shape: string;
  kernel_id: string | null;
  kernel_status: string;
  last_execution?: string | null;
  running_task?: string | null;
  token_expires_in_seconds?: number;
  rate_hourly?: number | null;
  rate_source?: string;
  idle_minutes?: number;
  is_idle_alert?: boolean;
  web_url: string;
  specs: RuntimeSpecs | null;
  estimated_specs?: EstimatedRuntimeSpecs | null;
  watchdog?: {
    busy: boolean;
    idle_minutes: number;
    alert_minutes: number;
    managed?: boolean;
    auto_stop_enabled: boolean;
    auto_stop_minutes: number;
    remaining_minutes: number | null;
  };
}

export interface ExpiringInfo {
  units: number;
  granted_at: string;
  expires_at: string;
  days_until_expiry: number;
  expiry_window_days: number;
  source: string;
  batches: Array<{
    granted_at: string;
    expires_at: string;
    days_until_expiry: number;
    remaining_units: number;
    source: string;
  }>;
}

export interface RenewalInfo {
  billing_day: number | null;
  billing_day_source: string | null;
  monthly_grant_units: number;
  next_renewal_date: string | null;
  days_until_renewal: number | null;
  last_grant_detected_at: string | null;
  last_grant_delta: number | null;
}

export interface CloudSnapshot {
  authenticated: boolean;
  account_id: string | null;
  email: string | null;
  label: string;
  error: string | null;
  usage: { balance: number | null; burn_rate_hourly: number; assignments_count: number; usage_known?: boolean; inventory_known?: boolean } | null;
  renewal: RenewalInfo;
  expiring: ExpiringInfo | null;
  assignments: AssignmentItem[];
  eligible_gpus: string[];
  ineligible_gpus: string[];
  eligible_tpus: string[];
  catalog: Record<string, CatalogModel>;
  pricing_meta: {
    source: string;
    catalog_updated_at: string | null;
    last_synced_at: string | null;
    usd_per_cu_approx: number;
    observed_count?: number;
    sync_error: string | null;
  };
}

export interface AccountSummary {
  account_id: string;
  email: string;
  label: string;
  is_active: boolean;
  authenticated?: boolean;
  balance?: number | null;
  burn_rate?: number;
  assignments_count?: number;
  assignments?: OtherAccountAssignment[];
  eligible_gpus?: string[];
  usage_known?: boolean;
  inventory_known?: boolean;
  cached?: boolean;
  expiring_units?: number | null;
  expiring_days?: number | null;
  error?: string | null;
}

export interface OtherAccountAssignment {
  endpoint: string;
  name: string;
  hardware: string;
  shape: string;
  kernel_status?: string;
}

export interface AccountsOverview {
  active_account: string | null;
  total_accounts: number;
  items: AccountSummary[];
  other_burning_accounts: Array<{
    account_id: string;
    email: string;
    label: string;
    assignments_count: number;
    burn_rate: number;
    hardwares: string[];
    usage_known?: boolean;
    inventory_known?: boolean;
    assignments?: OtherAccountAssignment[];
  }>;
}

export interface Preferences {
  poll_interval_seconds: number;
  default_accelerator: string;
  local_vram_margin_gb: number;
  max_local_minutes: number;
  auto_approve_max_minutes: number;
  auto_approve_max_cu: number;
  require_confirm_tiers: string[];
  idle_alert_minutes: number;
  idle_auto_stop_minutes: number;
  low_balance_threshold: number;
  console_history_limit: number;
  auto_check_updates: boolean;
  pricing_url: string;
  local_python_path?: string;
  auto_failover_gpu?: boolean;
}

export interface UpdateInfo {
  current_version: string;
  running_version: string;
  needs_restart: boolean;
  latest_version: string | null;
  has_update: boolean;
  dismissed: boolean;
  release_url: string;
  release_title: string | null;
  repo_url: string;
  error: string | null;
  configured?: boolean;
}

export interface RecoverableConsoleJob {
  ok: boolean;
  job_id: string;
  step?: number;
  max_steps?: number;
  read_only?: boolean;
  pending_count?: number;
  queue?: Array<{ id: string; title: string }>;
  completed_steps?: Array<{ title: string; seconds: number; output: string }>;
  skipped?: number;
  code?: string;
  started_at?: string;
  target: "local" | "colab";
  account?: string;
  high_mem?: boolean;
  auto_stop?: boolean;
  pull_artifacts?: string[];
  status: string;
  finished: boolean;
  interrupt_requested: boolean;
  elapsed_seconds: number;
  error?: string | null;
  execution?: any;
  recovered?: boolean;
  recovered_after_restart?: boolean;
}

export interface Snapshot {
  ok: boolean;
  version: string;
  timestamp: string;
  local: LocalSnapshot;
  cloud: CloudSnapshot;
  accounts: AccountsOverview;
  preferences: Preferences;
  alerts: {
    low_balance: { active: boolean; balance: number | null; threshold: number };
    idle_runtimes: Array<{
      endpoint: string;
      name: string;
      hardware: string;
      idle_minutes: number;
      auto_stop_minutes: number;
      rate_hourly?: number | null;
    }>;
    idle_alert_minutes: number;
    idle_auto_stop_minutes: number;
  };
  update: UpdateInfo;
  watchdog_events: Array<Record<string, any>>;
  console_history: Array<{
    id: string;
    timestamp: string;
    target: string;
    account?: string;
    session?: string;
    hardware?: string;
    code: string;
    ok: boolean;
    elapsed_seconds: number;
  }>;
  client_setup?: Partial<Record<"claude" | "codex", string>>;
  active_console_job?: RecoverableConsoleJob | null;
  notice?: string | null;
}

export interface Recommendation {
  target: "local" | "colab" | "blocked";
  accelerator: string | null;
  high_mem?: boolean;
  recommended_account?: string | null;
  local_gpu_name: string;
  required_vram_gb: number;
  vram_source: string;
  local_free_vram_gb: number;
  local_usable_vram_gb: number;
  estimated_minutes: number;
  rate_cu_per_hr: number | null;
  estimated_cost_cu: number | null;
  approval_required: boolean;
  approval_reasons: string[];
  reasons: string[];
  alternatives: Array<{
    accelerator: string;
    vram_gb: number;
    rate_cu_per_hr: number;
    estimated_cost_cu: number;
  }>;
  failover_candidates?: Array<{
    account_id?: string | null;
    accelerator: string;
    high_mem: boolean;
    rate_cu_per_hr: number;
  }>;
}
