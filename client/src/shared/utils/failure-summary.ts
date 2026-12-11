const HANGUL = /[가-힣]/;
const TRACEBACK_START = /^(?:… \(truncated\)|Traceback \(most recent call last\))/;
const PARAGRAPH_BREAK = /\n\s*\n/;
const BILINGUAL_SEPARATOR = ' / ';

/** Of an "English / 한국어" line, the half in the reader's language. */
const pickLanguage = (line: string, preferKorean: boolean): string => {
  const parts = line.split(BILINGUAL_SEPARATOR);
  if (parts.length !== 2) {
    return line;
  }
  const korean = parts.find((part) => HANGUL.test(part));
  const other = parts.find((part) => !HANGUL.test(part));
  if (korean === undefined || other === undefined) {
    return line;
  }
  return (preferKorean ? korean : other).trim();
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
  const readable = TRACEBACK_START.test(first) ? tracebackError(whole) : first;
  if (readable === undefined || readable === '') {
    return undefined;
  }

  const summary = pickLanguage(readable, preferKorean);
  return summary === whole ? undefined : summary;
}
