/** One frame of a server-sent event stream. */
export interface SseFrame {
  /** The frame's data; several `data:` lines are joined with a line feed. */
  readonly data: string;
  /**
   * The frame's own `id:` line, never carried over from an earlier frame
   * (CONTRACT.md §8.3).
   */
  readonly id?: string;
  /** The value of the frame's `event:` line, when it has a non-empty one. */
  readonly event?: string;
}

/** An incremental parser for the text of an SSE response. */
export interface SseParser {
  /**
   * Parses the next piece of text, which may end anywhere. Returns false once a
   * line or frame is too long; the caller should then close the response.
   */
  feed(chunk: string): boolean;
}

const CR = 13;
const LF = 10;
const SPACE = 32;
const BYTE_ORDER_MARK = 0xfeff;
const NUL = String.fromCharCode(0);
// Four times the largest record a server may write (CONTRACT.md §2.7).
const FRAME_MAX_CHARS = 262_144;
const SEQ = /^[1-9][0-9]{0,15}$/;

/**
 * Creates a parser for the WHATWG event stream rules. It ignores `retry:` lines
 * (CONTRACT.md §8.7).
 */
export function createSseParser(onFrame: (frame: SseFrame) => void): SseParser {
  // The unfinished line. Only new text is scanned, so the cost stays linear.
  let rest = '';
  let dataChars = 0;
  let broken = false;
  let started = false;
  let skipLineFeed = false;
  let data: string[] = [];
  let id: string | undefined;
  let event: string | undefined;

  const dispatch = (): void => {
    if (data.length > 0) {
      onFrame({
        data: data.join('\n'),
        ...(id === undefined ? {} : { id }),
        ...(event === undefined || event === '' ? {} : { event }),
      });
    }
    data = [];
    dataChars = 0;
    id = undefined;
    event = undefined;
  };

  // Checked on unfinished lines too, so chunking does not change the outcome.
  const isTooLong = (line: string): boolean => {
    if (dataChars + line.length <= FRAME_MAX_CHARS) return false;
    broken = true;
    rest = '';
    data = [];
    return true;
  };

  const takeLine = (line: string): void => {
    if (line === '') {
      dispatch();
      return;
    }
    // A comment line has an empty field name and is ignored like an unknown field.
    const colon = line.indexOf(':');
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? '' : line.slice(colon + 1);
    if (value.charCodeAt(0) === SPACE) value = value.slice(1);
    if (field === 'data') {
      data.push(value);
      // Counts the line feed that joins it to the next line.
      dataChars += value.length + 1;
    } else if (field === 'event') event = value;
    else if (field === 'id' && !value.includes(NUL)) id = value;
  };

  return {
    feed(chunk) {
      let text = chunk;
      if (broken) return false;
      if (text === '') return true;
      if (!started) {
        started = true;
        if (text.charCodeAt(0) === BYTE_ORDER_MARK) text = text.slice(1);
      }
      if (skipLineFeed) {
        // The LF of a CRLF split between two pieces.
        skipLineFeed = false;
        if (text.charCodeAt(0) === LF) text = text.slice(1);
      }
      let lineStart = 0;
      for (let index = 0; index < text.length; index += 1) {
        const code = text.charCodeAt(index);
        if (code !== CR && code !== LF) continue;
        const line = rest + text.slice(lineStart, index);
        rest = '';
        if (code === CR) {
          if (index + 1 === text.length) skipLineFeed = true;
          else if (text.charCodeAt(index + 1) === LF) index += 1;
        }
        lineStart = index + 1;
        if (isTooLong(line)) return false;
        takeLine(line);
      }
      rest += text.slice(lineStart);
      return !isTooLong(rest);
    },
  };
}

/**
 * Tells whether a frame carries a record; readers ignore other frames
 * (CONTRACT.md §8.3).
 */
export function isRecordFrame(frame: SseFrame): boolean {
  return frame.event === undefined || frame.event === 'message';
}

/** Reads the `seq` from a frame's `id:` line. Undefined is a protocol error. */
export function frameSeq(frame: SseFrame): number | undefined {
  if (frame.id === undefined || !SEQ.test(frame.id)) return undefined;
  const seq = Number(frame.id);
  return Number.isSafeInteger(seq) ? seq : undefined;
}
