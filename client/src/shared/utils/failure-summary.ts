const HANGUL = /[가-힣]/;
const TRACEBACK_START = /^(?:… \(truncated\)|Traceback \(most recent call last\))/;
const PARAGRAPH_BREAK = /\n\s*\n/;
const BILINGUAL_SEPARATOR = ' / ';

/**
 * Of an "English / 한국어" line, the half in the reader's language. Only that
 * order counts (as the analyzer writes it): a song title such as "아이유 / IU"
 * in some other message must not be cut in half.
 */
const pickLanguage = (line: string, preferKorean: boolean): string => {
  const parts = line.split(BILINGUAL_SEPARATOR);
  if (parts.length !== 2) {
    return line;
  }
  const [english = '', korean = ''] = parts;
  if (HANGUL.test(english) || !HANGUL.test(korean)) {
    return line;
  }
  return (preferKorean ? korean : english).trim();
};

/** The last line of a Python traceback names the error ("RuntimeError: …"). */
const tracebackError = (message: string): string | undefined => {
  const last = message
    .split('\n')
    .map((line) => line.trim())
    .findLast((line) => line !== '');
  return last === undefined || last.startsWith('File "') || /^[~^\s]+$/.test(last)
    ? undefined
    : last;
};

/**
 * A short reason to show above a failure log. The analyzer reports a failure
 * as "readable message\n\nTraceback …", sometimes with the readable message in
 * English and Korean ("… / …"), and sometimes as a bare traceback. Returns
 * undefined when nothing shorter than the whole message can be shown, so the
 * caller shows the log alone.
 */
export function failureSummary(message: string, preferKorean: boolean): string | undefined {
  const whole = message.trim();
  const first = whole.split(PARAGRAPH_BREAK)[0]?.trim() ?? '';
  // A traceback's error line is shown as Python wrote it: only the analyzer's
  // own readable line is ever bilingual.
  const fromTraceback = TRACEBACK_START.test(first);
  const readable = fromTraceback ? tracebackError(whole) : first;
  if (readable === undefined || readable === '') {
    return undefined;
  }

  const summary = fromTraceback ? readable : pickLanguage(readable, preferKorean);
  return summary === whole ? undefined : summary;
}

const SENTENCE_END = /(?<=[.!?。！？])\s+/;
const REASON_MAX_CHARS = 120;

/**
 * A short reason for a one-line slot such as a job row: the first sentence of
 * the readable part, in the reader's language where the analyzer gave both,
 * cut to fit. Unlike failureSummary it never stays silent for a message that
 * is a single paragraph, since the row shows no log beside it. Undefined only
 * when the message is empty.
 */
export function failureReason(message: string, preferKorean: boolean): string | undefined {
  const whole = message.trim();
  if (whole === '') {
    return undefined;
  }
  const readable = failureSummary(whole, preferKorean) ?? pickLanguage(whole, preferKorean);
  const firstLine =
    readable
      .split('\n')
      .map((line) => line.trim())
      .find((line) => line !== '') ?? readable;
  const sentence = (firstLine.split(SENTENCE_END)[0] ?? firstLine).trim();
  return sentence.length > REASON_MAX_CHARS
    ? `${sentence.slice(0, REASON_MAX_CHARS - 1).trimEnd()}…`
    : sentence;
}
