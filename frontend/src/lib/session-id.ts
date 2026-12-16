/**
 * Who is signed in, as every tab sees it: minted on each sign-in, gone on
 * sign-out, and kept across token refreshes. Work that outlives a request
 * compares it to the value it started with, so it can tell a rotated token from
 * a different login.
 */
export const SESSION_ID_KEY = "partyline_session_id";

export function readSessionId(): string | null {
  try {
    const id = localStorage.getItem(SESSION_ID_KEY);
    return id && id.length > 0 ? id : null;
  } catch {
    return null;
  }
}

export function mintSessionId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}
