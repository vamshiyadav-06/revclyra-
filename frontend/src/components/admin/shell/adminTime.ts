/**
 * GET /admin/login-lockouts sends UTC timestamps without an offset ("2026-11-24T08:00:00"), unlike the
 * organisation endpoints, which add "+00:00". A string without an offset is read by browsers as local
 * time, which shifts it by the viewer's UTC offset. Mark such values as UTC before formatting.
 */
export function asUtcTimestamp(value: string | null | undefined): string | null {
  if (!value) return null;
  return /(?:z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : `${value}Z`;
}
