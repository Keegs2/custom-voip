export type SippVerdict = 'PASS' | 'WARN' | 'FAIL';

/** A preset's defaults, as `GET /sipp/presets` sends them. */
export interface SippPresetDefaults {
  call_rate?: number;
  call_limit?: number;
  duration_seconds?: number;
  /** The runner's own preset id; sent back as `scenario` on /run. */
  scenario?: string | null;
}

export interface SippPreset {
  id: number;
  name: string;
  description?: string | null;
  defaults: SippPresetDefaults;
}

/**
 * `POST /sipp/run` body. The TARGET is not chosen here: the load-test runner
 * dials the target it was deployed with. The API still requires a
 * `remote_host` (it validates and then ignores it), so the client sends the
 * fixed `SIPP_RUNNER_TARGET` placeholder (api/sipp.ts). `extra_args` is
 * rejected by the API (422) and is not part of this type.
 */
export interface SippRunConfig {
  preset_id?: number | null;
  remote_host: string;
  call_rate: number;
  call_limit: number;
  duration_seconds?: number;
  scenario?: string | null;
}

export interface SippResults {
  calls_attempted: number;
  calls_completed: number;
  calls_failed: number;
  /** Null: SIPp's summary does not report response times. Render "—". */
  avg_response_ms: number | null;
  max_response_ms: number | null;
  retransmissions: number;
  raw_output?: string | null;
}

/** `GET /sipp/status` — whether a load-test runner is wired up at all. */
export interface SippStatus {
  configured: boolean;
}

export interface SippRunResponse {
  /** True when the API returned a simulated result instead of running SIPp. */
  simulated?: boolean;
  verdict: SippVerdict;
  config: SippRunConfig;
  /** What the runner actually ran (its target comes from its own environment). */
  runner_config?: { target?: string | null } | null;
  results: SippResults;
}
