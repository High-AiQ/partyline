export function errorMessage(failure: unknown, fallback: string): string {
  return failure instanceof Error && failure.message ? failure.message : fallback;
}

export function filterApprovalErrors(
  errors: Record<string, string>,
  keep: (key: string) => boolean,
): Record<string, string> {
  const entries = Object.entries(errors).filter(([key]) => keep(key));
  return entries.length === Object.keys(errors).length ? errors : Object.fromEntries(entries);
}
