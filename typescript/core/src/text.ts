// Bidi embeddings, overrides and isolates.
const BIDI_CONTROLS = /[\u202A-\u202E\u2066-\u2069]/g;

/** Removes bidi controls, as CONTRACT.md §2.8 requires before display. */
export function stripBidiControls(text: string): string {
  return text.replace(BIDI_CONTROLS, '');
}
