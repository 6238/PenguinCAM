#!/usr/bin/env python3
"""G-code output hygiene: the last gate before a program reaches a machine.

CNC controllers are far less forgiving than a G-code viewer. A nested parenthesis
comment ends the comment early and feeds the remainder of the line to the parser as
motion; a non-ASCII byte makes most controllers error out or drop the line. Both are
easy to introduce by accident - an f-string carrying a measurement, a comment that
quotes a parenthetical, a conditional branch no test happens to cover.

Every line PenguinCAM emits passes through `finalize_gcode()` on its way out, so a
controller-hostile construct can never reach a machine no matter which branch built it.
In strict mode (enabled by the test suite, see tests/__init__.py) the same check raises
instead of repairing, so the mistake gets fixed at its source rather than silently
papered over. `tests/test_gcode_hygiene.py` additionally lints the source for G-code
comment literals, which covers branches the tests never execute.

Rules enforced, all from CLAUDE.md's "G-code Generation Rules":
  1. No nested parenthesis comments   - inner parens become commas.
  2. Pure ASCII                       - known symbols transliterate, the rest are dropped.
  3. No square brackets in comments   - some controllers treat them as expressions.
"""

import os
import re
import unicodedata
from typing import Iterable, List, Optional, Sequence, Tuple

# Characters that show up in measurements and machining notes, with the ASCII the
# controller can actually read. Anything not listed is transliterated by Unicode
# decomposition (e.g. accented letters) and dropped if that fails.
ASCII_SUBSTITUTIONS = {
    '°': ' deg',   # degree
    '′': "'",      # prime -> feet
    '″': '"',      # double prime -> inches
    '‘': "'", '’': "'",           # curly single quotes
    '“': '"', '”': '"',           # curly double quotes
    '–': '-', '—': '-',           # en/em dash
    '…': '...',    # ellipsis
    '→': '->', '←': '<-',         # arrows
    '±': '+/-',
    '×': 'x',      # multiplication sign
    '÷': '/',
    '≤': '<=', '≥': '>=',
    '≠': '!=',
    'µ': 'u', 'μ': 'u',           # micro
    '⌀': 'dia', 'Ø': 'dia', '∅': 'dia',  # diameter
    '½': '1/2', '¼': '1/4', '¾': '3/4',
    ' ': ' ',      # non-breaking space
}

# Set by the test suite so a bad line fails loudly at its source instead of being
# quietly repaired. Never enabled in production: a cosmetic comment defect must not
# cost a team their job output.
STRICT = os.environ.get('PENGUINCAM_STRICT_GCODE', '') not in ('', '0', 'false')


class GCodeHygieneError(AssertionError):
    """Raised by `finalize_gcode` in strict mode when a line needed repair."""


class ControllerGcodeError(ValueError):
    """A user-facing error about the controller dialect: the controller cannot run the
    requested program (missing pause code, allowed_words violation). Flask routes
    report these as a 400 with the message, not a 500."""


class GCodeWordError(ControllerGcodeError):
    """Raised by `finalize_gcode` when an allowed_words list is set and a program line
    uses a G/M/S/T word not on the list. Never a repair: words are never stripped or
    rewritten."""


class GCodeUnitsError(ControllerGcodeError):
    """Raised when a program cannot be safely converted to millimeter output (no G20 to
    replace, already metric, or motion before the units are set). Converting anyway
    could cut at the wrong scale, so this always fails loudly."""


# =====================================================================================
# METRIC OUTPUT (machine.gcode.output_units: mm)
#
# PenguinCAM computes everything in inches. Controllers that cannot run inch programs
# (e.g. Omio EPL-4F boxes bought before March 2021) get the SAME program converted at
# this exit: G20 -> G21 and every length/feed word scaled by 25.4. Converting here, not
# in the generators, means one tested function covers every program shape (flat, job,
# tube, tube facing) and the inch internals - 90+ inch constants - stay untouched.
#
# Word classes (only ones PenguinCAM emits; anything else passes through unchanged):
#   lengths  X Y Z I J K R Q  -> x25.4  (positions, arc centers, retract plane, peck)
#   feed     F                -> x25.4  (in/min -> mm/min, G94 feed-per-minute)
#   unitless G M S T P N      -> as-is  (codes, rpm, tool no., dwell seconds, line no.)
# Comments are left as written (their dimensions stay in inches); the Units header says so.
# =====================================================================================
MM_PER_INCH = 25.4
_LENGTH_LETTERS = frozenset('XYZIJKRQ')
_FEED_LETTERS = frozenset('F')
# A letter-address word in the CODE part of a line (comments are split off first).
# Deliberately group-free at the start so the source lint doesn't read the literal as a
# G-code comment; _split_word() pulls the letter, spacing and number back apart.
_ADDR_WORD_RE = re.compile(r'[A-Za-z]\s*[-+]?(?:\d+\.?\d*|\.\d+)')


def _split_word(token: str) -> Tuple[str, str, str]:
    rest = token[1:]
    num = rest.lstrip()
    return token[0], rest[:len(rest) - len(num)], num
_UNITS_HEADER_RE = re.compile(r'^\(Units:\s*Inches.*\)$', re.IGNORECASE)
METRIC_UNITS_HEADER = '(Units: Millimeters - G21, converted from inches, comment dimensions stay in inches)'


def _split_code_and_comments(line: str) -> List[Tuple[bool, str]]:
    """Split a scrubbed line into (is_code, text) segments: `(...)` groups and a `;`
    tail are comments, everything else is code. Concatenating the texts rebuilds the
    line exactly."""
    segments, buf, i = [], '', 0
    while i < len(line):
        ch = line[i]
        if ch == '(':
            if buf:
                segments.append((True, buf)); buf = ''
            end = line.find(')', i)
            end = len(line) - 1 if end < 0 else end
            segments.append((False, line[i:end + 1]))
            i = end + 1
        elif ch == ';':
            if buf:
                segments.append((True, buf)); buf = ''
            segments.append((False, line[i:]))
            break
        else:
            buf += ch
            i += 1
    if buf:
        segments.append((True, buf))
    return segments


def _fmt(value: float, decimals: int) -> str:
    text = f'{value:.{decimals}f}'
    return text[1:] if text.startswith('-') and float(text) == 0 else text   # no "-0.000"


def _convert_code_to_mm(code: str) -> str:
    def repl(m):
        letter, gap, num = _split_word(m.group(0))
        up = letter.upper()
        if up in _LENGTH_LETTERS:
            return letter + gap + _fmt(float(num) * MM_PER_INCH, 3)   # 0.001 mm resolution
        if up in _FEED_LETTERS:
            return letter + gap + _fmt(float(num) * MM_PER_INCH, 1)
        if up == 'G' and float(num) == 20:
            return letter + gap + '21'
        return m.group(0)
    return _ADDR_WORD_RE.sub(repl, code)


def _code_words(line: str) -> List[Tuple[str, float]]:
    code = ''.join(t for is_code, t in _split_code_and_comments(line) if is_code)
    words = []
    for m in _ADDR_WORD_RE.finditer(code):
        letter, _gap, num = _split_word(m.group(0))
        words.append((letter.upper(), float(num)))
    return words


def convert_program_to_mm(lines: Sequence[str]) -> List[str]:
    """Convert a finished inch (G20) program to millimeters, line for line.

    Returns the same number of lines, so line N of the output is line N of the input
    converted. Raises GCodeUnitsError instead of guessing when the program is not a
    plain inch program: it has no G20, already contains G21, or moves an axis before
    its first G20 (that motion's units would be undefined).
    """
    saw_g20 = False
    for n, line in enumerate(lines, 1):
        words = _code_words(line)
        gs = [v for letter, v in words if letter == 'G']
        if 21 in gs:
            raise GCodeUnitsError(
                f'Cannot convert to millimeters: line {n} is already metric (G21): "{line}".')
        if 20 in gs:
            saw_g20 = True
        # ANY word the converter would scale (positions, arc centers, R/Q, feed) is in
        # undefined units before the first G20, so scaling it would be a guess.
        if not saw_g20 and any(letter in _LENGTH_LETTERS or letter in _FEED_LETTERS
                               for letter, _ in words):
            raise GCodeUnitsError(
                f'Cannot convert to millimeters: line {n} uses a length or feed word '
                f'before the program sets G20: "{line}".')
    if not saw_g20:
        raise GCodeUnitsError('Cannot convert to millimeters: the program never sets G20.')

    out = []
    for line in lines:
        stripped = line.strip()
        if _UNITS_HEADER_RE.match(stripped):
            out.append(line.replace(stripped, METRIC_UNITS_HEADER))
            continue
        segments = _split_code_and_comments(line)
        is_unit_line = any(v == 20 for letter, v in _code_words(line) if letter == 'G')
        rebuilt = []
        for is_code, text in segments:
            if is_code:
                rebuilt.append(_convert_code_to_mm(text))
            elif is_unit_line:
                rebuilt.append(re.sub(r'\bInches\b', 'Millimeters', text))
            else:
                rebuilt.append(text)
        out.append(''.join(rebuilt))
    return out


# A word token: a G/M/S/T letter followed by a run of digits/dots. (The preceding-letter
# check and the number validation happen in code, so these literals stay lint-clean.)
_WORD_RE = re.compile(r'[GMST][\d.]*')
# An allowed-list entry: G<number> or M<number> with a bounded number, or the bare
# letters S / T. Anything else is an invalid entry and is dropped. The 4-digit bound
# keeps hostile configs from pushing huge numbers through normalization.
_ENTRY_RE = re.compile(r'^[GM]\d{1,4}(\.\d{1,4})?$')


def _normalize_word(letter: str, number: Optional[str]) -> Optional[str]:
    """Normalize a word for comparison, as pure string math (no float(), so arbitrarily
    long numbers cannot overflow): integer part with leading zeros stripped (keep "0"),
    decimal part with trailing zeros stripped (dot dropped when empty). So G00 -> G0,
    M03 -> M3, G1. -> G1, G91.10 -> G91.1, and G91.1 stays distinct from G91. A missing
    number (bare S/T letter) normalizes to the letter. Returns None when the number is
    not a well-formed G-code number (e.g. "1.2.3", "..")."""
    if number is None:
        return letter
    if not any(ch.isdigit() for ch in number):
        return None                     # a lone "." is not a number: fail closed
    parts = number.split('.')
    if len(parts) > 2:
        return None
    int_part = parts[0] or '0'          # ".5" reads as "0.5"
    dec_part = parts[1] if len(parts) == 2 else ''
    if not int_part.isdigit() or (dec_part and not dec_part.isdigit()):
        return None
    int_norm = int_part.lstrip('0') or '0'
    dec_norm = dec_part.rstrip('0')
    return f'{letter}{int_norm}.{dec_norm}' if dec_norm else f'{letter}{int_norm}'


def normalize_allowed_words(entries: Iterable) -> Tuple[str, ...]:
    """Normalize allowed_words entries to a sorted tuple. Entries must be strings:
    G<number>/M<number> (normalized like _normalize_word) or the bare letters "S"/"T"
    (allow any S / T word). Invalid entries are dropped. An empty result still means
    "enforce" (fail closed) - disabling the check is a separate null, not an empty list."""
    allowed = set()
    for entry in entries:
        if not isinstance(entry, str):
            continue
        text = entry.strip().upper()
        if text in ('S', 'T'):
            allowed.add(text)
            continue
        if _ENTRY_RE.match(text):
            word = _normalize_word(text[0], text[1:])
            if word:
                allowed.add(word)
    return tuple(sorted(allowed))


def find_disallowed_words(lines: Iterable[str], allowed: Iterable[str]):
    """Check G/M/S/T words against an allowlist. Returns (word, line_number, line_text)
    for the FIRST occurrence of each offending word.

    Parenthesis and ';' comments are stripped first (words in comments don't count).
    Only G/M codes (by normalized number) and S/T words are checked; other address
    letters (X Y Z I J K R F P Q ...) are out of scope - a word allowlist cannot see
    parameter-level differences (e.g. a controller whose G83 takes I, not Q). The check
    fails CLOSED: a G/M/S/T token that does not normalize (bare G/M letter, malformed or
    oversized number) is reported by its raw token text as an offender."""
    allowed = set(normalize_allowed_words(allowed))
    offenders = {}
    for number, raw in enumerate(lines, 1):
        code = raw.split(';', 1)[0]
        code = re.sub(r'\([^)]*\)', ' ', code).upper()
        for m in _WORD_RE.finditer(code):
            if m.start() > 0 and code[m.start() - 1].isalpha():
                continue  # part of a longer word, not a G/M/S/T address
            token = m.group(0)
            letter, digits = token[0], token[1:]
            # Fail closed: a token that cannot be a valid word (bare G/M letter, or a
            # malformed/oversized number) is reported by its raw token text.
            if letter in 'ST':
                word = letter if _normalize_word(letter, digits or None) is not None else token
            elif not digits:
                word = token
            else:
                word = _normalize_word(letter, digits) or token
            if word not in allowed and word not in offenders:
                offenders[word] = (number, raw.strip())
    return [(word, num, text) for word, (num, text) in offenders.items()]


def _rstrip(out: List[str]) -> None:
    """Drop trailing spaces already emitted, so a flattened paren reads "a, b" not "a , b"."""
    while out and out[-1] == ' ':
        out.pop()


def _to_ascii(text: str) -> str:
    """Render `text` as ASCII, transliterating what it can and dropping the rest."""
    if text.isascii():
        return text
    out = []
    for ch in text:
        if ch.isascii():
            out.append(ch)
            continue
        replacement = ASCII_SUBSTITUTIONS.get(ch)
        if replacement is None:
            # Accented letters decompose to a base letter; symbols and emoji do not
            # and are dropped rather than turned into mojibake.
            replacement = ''.join(
                c for c in unicodedata.normalize('NFKD', ch) if c.isascii()
            )
        out.append(replacement)
    return ''.join(out)


def scrub_gcode_line(line: str) -> str:
    """Return `line` with every construct a controller can choke on repaired.

    Parenthesis handling only applies to the part of the line outside a `;` comment,
    which already runs to end-of-line and so cannot be terminated early by a paren.
    """
    line = _to_ascii(line)

    out = []
    depth = 0
    for i, ch in enumerate(line):
        if ch == ';' and depth == 0:
            out.append(line[i:])          # rest of line is already a comment
            break
        if ch == '(':
            depth += 1
            if depth == 1:
                out.append('(')
            else:
                _rstrip(out)
                out.append(', ')
        elif ch == ')':
            if depth > 1:
                _rstrip(out)
                out.append(',')
                depth -= 1
            elif depth == 1:
                out.append(')')
                depth = 0
            # A stray ')' outside a comment is a parse error on its own; drop it.
        elif depth > 0 and ch in '[]':
            pass                          # brackets read as expressions on some controllers
        else:
            out.append(ch)
    if depth > 0:
        out.append(')')                   # never leave a comment open across lines

    scrubbed = ''.join(out)
    # Flattening "(a (b) c)" can leave comma runs and a comma butted against the close.
    while ', ,' in scrubbed or ',,' in scrubbed or ',  ' in scrubbed:
        scrubbed = scrubbed.replace(', ,', ', ').replace(',,', ',').replace(',  ', ', ')
    return scrubbed.replace(', )', ')').replace(',)', ')')


def describe_violations(line: str) -> List[str]:
    """Name the controller-hostile constructs in `line`, for error messages."""
    reasons = []
    code = line.split(';', 1)[0]
    depth = 0
    balanced = True
    for ch in code:
        if ch == '(':
            depth += 1
            if depth > 1 and 'nested parenthesis comment' not in reasons:
                reasons.append('nested parenthesis comment')
        elif ch == ')':
            depth -= 1
            if depth < 0:
                reasons.append('unbalanced ")"')
                balanced = False
                break
    if balanced and depth > 0:
        reasons.append('unclosed "("')
    if not line.isascii():
        bad = sorted({ch for ch in line if not ch.isascii()})
        reasons.append('non-ASCII character(s): ' + ' '.join(repr(c) for c in bad))
    if any(ch in '[]' for ch in _comment_text(code)):
        reasons.append('square bracket inside a comment')
    return reasons


def _comment_text(code: str) -> str:
    """The text inside parenthesis comments on `code`, concatenated."""
    out = []
    depth = 0
    for ch in code:
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth = max(0, depth - 1)
        elif depth > 0:
            out.append(ch)
    return ''.join(out)


def find_violations(lines: Iterable[str]) -> List[str]:
    """Human-readable report lines for every input line that needs repair."""
    problems = []
    for number, line in enumerate(lines, 1):
        reasons = describe_violations(line)
        if reasons:
            problems.append(f'  line {number}: {"; ".join(reasons)}\n    {line.strip()}')
    return problems


def finalize_gcode(lines: Sequence[str], strict: bool = None,
                   allowed_words: Optional[Iterable[str]] = None,
                   controller_name: Optional[str] = None,
                   output_units: Optional[str] = None) -> str:
    """Join emitted G-code lines into the final program, scrubbed and machine-safe.

    This is the single exit through which every generated program passes. In strict
    mode it raises `GCodeHygieneError` instead of repairing, naming the offending
    lines so the source that produced them can be fixed.

    When `allowed_words` is not None, every G/M/S/T word in the scrubbed program is
    checked against the list (in BOTH strict and non-strict mode - this is a safety
    net, not a repair) and a `GCodeWordError` is raised naming the offending words and
    lines. Words are never stripped or rewritten. None means no check.

    `output_units='mm'` converts an inch program to millimeters (convert_program_to_mm)
    after scrubbing and BEFORE the allowed_words check, so the check sees exactly what
    the controller will run. None (the default) leaves the program untouched.
    """
    if strict is None:
        strict = STRICT
    if strict:
        problems = find_violations(lines)
        if problems:
            raise GCodeHygieneError(
                f'{len(problems)} G-code line(s) would need scrubbing before reaching a '
                f'controller - fix the source that emits them:\n' + '\n'.join(problems)
            )
    scrubbed = [scrub_gcode_line(line) for line in lines]
    if output_units == 'mm':
        scrubbed = convert_program_to_mm(scrubbed)
    elif output_units not in (None, 'inch'):
        raise ValueError(f'Unsupported output_units: {output_units!r}')
    if allowed_words is not None:
        offenders = find_disallowed_words(scrubbed, allowed_words)
        if offenders:
            shown = offenders[:10]
            listing = ', '.join(f'{w} (line {n}: "{text}")' for w, n, text in shown)
            if len(offenders) > len(shown):
                listing += f', (+{len(offenders) - len(shown)} more)'
            who = f"controller '{controller_name}'" if controller_name else 'the configured controller'
            raise GCodeWordError(
                f'This program uses G-code words that {who} does not support per its '
                f'allowed_words list: {listing}. Fix the controller\'s machine.gcode '
                'settings (e.g. modal_setup, spindle_on, dwell, canned_drill_cycles) or '
                'add the word to allowed_words if the controller supports it.'
            )
    return '\n'.join(scrubbed)
