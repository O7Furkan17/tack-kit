/** One frame of a server-sent event stream. */
export interface SseFrame {
  /** The frame's data; several `data:` lines are joined with a line feed. */
  readonly data: string;
  /**
   * The value of the frame's own `id:` line. Unlike a browser's
   * `lastEventId`, it is never carried over from an earlier frame
   * (CONTRACT.md §8.3).
   */
  readonly id?: string;
  /** The value of the frame's `event:` line, when it has a non-empty one. */
  readonly event?: string;
}

/** An incremental parser for the text of an SSE response. */
export interface SseParser {
  /**
   * Takes the next piece of the response text and reports every frame it
   * completes. A piece can end anywhere, even between a CR and its LF.
   *
   * @param chunk - The next piece of text.
   * @returns False once a line, or the data of one frame, is longer than
   *   262 144 characters. The parser then drops that frame and ignores the
   *   rest of the response, so the caller should close it (CONTRACT.md §8.3).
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
 * Creates a parser that follows the WHATWG event stream rules: lines end
 * with CR, LF or CRLF, a leading byte order mark is dropped, comment lines
 * and unknown fields are ignored, and a blank line completes a frame unless
 * the frame has no data. `retry:` lines are ignored, because the contract
 * fixes the reconnect delays (CONTRACT.md §8.7).
 *
 * @param onFrame - Called with each completed frame, in order.
 * @returns A parser for one response.
 */
export function createSseParser(onFrame: (frame: SseFrame) => void): SseParser {
  // The start of a line whose end has not arrived. Only new text is scanned:
  // reading a character of a growing string copies all of it each time.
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

  // Checked on whole and on unfinished lines alike, so the outcome does not
  // depend on how the response was cut into pieces.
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
    // A comment line starts with a colon, so its field name is empty and it
    // falls through below like any unknown field.
    const colon = line.indexOf(':');
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? '' : line.slice(colon + 1);
    if (value.charCodeAt(0) === SPACE) value = value.slice(1);
    if (field === 'data') {
      data.push(value);
      // The line feed that joins it to the next line counts too.
      dataChars += value.length + 1;
    } else if (field === 'event') event = value;
    // The rules ignore an id that contains NUL.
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
        // The last piece ended with CR; an LF here belongs to that line end.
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
 * Tells whether a frame carries a record. A frame with an event name other
 * than `message` does not, and readers ignore it (CONTRACT.md §8.3).
 *
 * @param frame - A frame from {@link createSseParser}.
 * @returns False when the frame must be ignored.
 */
export function isRecordFrame(frame: SseFrame): boolean {
  return frame.event === undefined || frame.event === 'message';
}

/**
 * Reads the `seq` of a record frame from its `id:` line.
 *
 * @param frame - A frame from {@link createSseParser}.
 * @returns The `seq`, or undefined when the frame has no id or the id is not
 *   an integer from 1 to 2^53 - 1 in decimal digits. That is a protocol error.
 */
export function frameSeq(frame: SseFrame): number | undefined {
  if (frame.id === undefined || !SEQ.test(frame.id)) return undefined;
  const seq = Number(frame.id);
  return Number.isSafeInteger(seq) ? seq : undefined;
}
