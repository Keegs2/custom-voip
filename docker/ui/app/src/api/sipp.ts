import { apiRequest } from './client';
import type { SippPreset, SippRunConfig, SippRunResponse, SippStatus } from '../types/sipp';

/**
 * `GET /sipp/status` (admin) → `{ configured: bool }`. False when the
 * platform has no load-test runner (the sandbox default): the page then says
 * "not configured" instead of offering a Run button that can only fail.
 */
export async function getSippStatus(): Promise<SippStatus> {
  const r = await apiRequest<Partial<SippStatus>>('GET', '/sipp/status');
  return { configured: r.configured === true };
}

/**
 * Sent as `remote_host` on every run. The API requires the field but does not
 * forward it — the runner picks its own target — so no page offers a target
 * input. (A plain host-name token: it passes the API's host validation.)
 */
export const SIPP_RUNNER_TARGET = 'runner-default';

export async function listSippPresets(): Promise<SippPreset[]> {
  return apiRequest('GET', '/sipp/presets');
}

export async function runSipp(config: SippRunConfig): Promise<SippRunResponse> {
  return apiRequest('POST', '/sipp/run', config);
}
