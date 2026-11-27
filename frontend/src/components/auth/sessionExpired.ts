/** The sign-in error shown when a sign-in page is opened with ?expired=1 after the session ran out; null otherwise.
 * Shared by the individual, organisation and Super Admin sign-in pages. */
export const SESSION_EXPIRED_MESSAGE = 'Your session has expired. Please sign in again.';

export const expiredSessionError = (search: URLSearchParams): string | null =>
  search.get('expired') ? SESSION_EXPIRED_MESSAGE : null;
