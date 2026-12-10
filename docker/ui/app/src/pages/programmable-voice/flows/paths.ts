/** Programmable Voice flows — where the builder of one flow lives, under the product home. */
export function flowPath(flowId: string): string {
  return `/flows/${encodeURIComponent(flowId)}`;
}
