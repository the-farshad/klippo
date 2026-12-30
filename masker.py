"""Mask credentials and personal data in text, and put the original values back.

Each sensitive value is replaced with a typed placeholder such as [AWS_KEY_1] or
[EMAIL_2], so the text can be pasted into an AI chat or another app without the
values. The same detectors are used by the Harpo browser extension.

The mapping from placeholders to original values is kept in a file that only the
user can read: in the session's runtime folder on Linux (XDG_RUNTIME_DIR, kept in
memory and erased at logout), otherwise in the user's temp folder.
"""
import json
import os
import re
import tempfile
from pathlib import Path

# Placeholders this module inserts, such as [EMAIL_1] or [AWS_KEY_12].
PLACEHOLDER = re.compile(r"\[[A-Z][A-Z0-9_]*_\d+\]")

A = re.ASCII  # like JavaScript: \w, \d, and \b cover ASCII only
I = re.IGNORECASE


def should_mask_assigned_value(value):
    """Decide whether a value assigned to a secret-looking name (the SECRET
    detector) is a real secret, for example `hunter22` from `DB_PASSWORD=hunter22`,
    or `process.env.DB_PASSWORD` from `password: process.env.DB_PASSWORD`.
    Returning True masks the value."""
    return True


def luhn_valid(value):
    digits = re.sub(r"\D", "", value, flags=A)
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, char in enumerate(reversed(digits)):
        digit = int(char)
        if i % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def is_ipv6(value):
    """Rejects look-alikes such as times (10:30:00) and the loopback address ::1."""
    halves = value.split("::")
    if len(halves) > 2 or value == "::1":
        return False
    groups = [group for half in halves if half for group in half.split(":")]
    if not all(re.fullmatch(r"[0-9A-Fa-f]{1,4}", group) for group in groups):
        return False
    return 1 <= len(groups) <= 7 if len(halves) == 2 else len(groups) == 8


def _phone_digits_ok(value):
    return 8 <= len(re.sub(r"\D", "", value, flags=A)) <= 15


# Detectors run in this order, and earlier ones win when matches overlap, so
# specific formats come before generic ones. If a pattern has groups, the first
# group that matched is the sensitive value and the rest of the match (such as
# `password=`) stays as it is; otherwise the whole match is the value.
#
# Patterns that start with a repeated character class begin with a lookbehind
# for that class, so a match can only start at the beginning of a run. Without
# it, a long run such as `a.a.a.…` is rescanned from every position, which takes
# quadratic time.
DETECTORS_BY_CATEGORY = {
    "credentials": [
        # A key cut off before its END line is masked to the end of the text.
        ("PRIVATE_KEY", re.compile(
            r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?"
            r"(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----|\Z)", A), None),
        ("AWS_KEY", re.compile(r"\b(?:AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{16}\b", A), None),
        ("GITHUB_TOKEN", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_\w{22,255})\b", A), None),
        ("GITLAB_TOKEN", re.compile(r"\bglpat-[\w-]{20,}", A), None),
        ("ANTHROPIC_KEY", re.compile(r"\bsk-ant-[\w-]{20,}", A), None),
        ("API_KEY", re.compile(r"\bsk-[\w-]{20,}", A), None),  # OpenAI and other sk- keys
        ("STRIPE_KEY", re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{10,}\b", A), None),
        ("SLACK_TOKEN", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}", A), None),
        ("WEBHOOK_URL", re.compile(r"https://hooks\.slack\.com/services/[\w/-]+", A), None),
        ("GOOGLE_KEY", re.compile(r"\bAIza[\w-]{35}(?![\w-])", A), None),
        ("NPM_TOKEN", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b", A), None),
        ("HF_TOKEN", re.compile(r"\bhf_[A-Za-z0-9]{30,}\b", A), None),
        ("JWT", re.compile(r"\beyJ[\w-]{8,}\.eyJ[\w-]{8,}\.[\w-]{8,}", A), None),
        # Password inside a URL: postgres://user:PASSWORD@host
        ("PASSWORD", re.compile(r"(?<![a-z0-9+.-])[a-z][a-z0-9+.-]*://[^\s:/@]*:([^\s/@]+)@", A | I), None),
        ("TOKEN", re.compile(
            r"(?:\bBearer|\bAuthorization[\"']?[ \t]*[:=][ \t]*[\"']?Basic)[ \t]+([\w.~+/-]{16,}=*)", A), None),
        # Values assigned to secret-looking names: DB_PASSWORD=..., "api_key": "..."
        # The name must end at the separator, so `max_tokens: 4096` is not matched.
        ("SECRET", re.compile(
            r"(?:passw(?:or)?d|pwd|passphrase|secret|token|api[_-]?key"
            r"|(?:access|private|secret|account|client|signing|encryption)[_-]?key|credentials?)"
            r"[\"']?[ \t]*(?:=>|:=|[:=])[ \t]*"
            r"(?:\"([^\"\n]+)\"|'([^'\n]+)'|([^\s\"'`,;)\]}]{4,}))", A | I), should_mask_assigned_value),
    ],
    "personal": [
        ("EMAIL", re.compile(r"(?<![\w.%+-])[\w.%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b", A), None),
        ("CARD", re.compile(r"\b(?:\d[ -]?){12,18}\d\b", A), luhn_valid),
        ("SSN", re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b", A), None),
        # International numbers need a leading +; others need the US 3-3-4 layout.
        ("PHONE", re.compile(
            r"(?<![\w+])(?:\+\d{1,3}[ .-]?(?:\(\d{1,4}\)[ .-]?)?\d{1,4}(?:[ .-]?\d{2,4}){1,4}"
            r"|(?:\(\d{3}\)[ .]?|\d{3}[ .-])\d{3}[ .-]\d{4})(?![\w-])", A), _phone_digits_ok),
    ],
    "network": [
        ("MAC", re.compile(r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b|\b(?:[0-9A-Fa-f]{2}-){5}[0-9A-Fa-f]{2}\b", A), None),
        ("IP", re.compile(r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:]|\.\d)", A), is_ipv6),
        ("IP", re.compile(
            r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?!\w|\.\d)", A),
         lambda value: value not in ("127.0.0.1", "0.0.0.0")),
        # Names under private-use domains; `settings.local.json` is not a host.
        ("HOST", re.compile(
            r"(?<![\w.-])(?:\w(?:[\w-]{0,61}\w)?\.)+(?:local|localdomain|internal|intranet|corp|lan|home\.arpa)"
            r"(?!\.?[\w-])", A | I), None),
    ],
}


def custom_term_detector(terms):
    """Custom terms match as whole words, ignoring case; longer terms win."""
    alternatives = "|".join(re.escape(term) for term in sorted(terms, key=len, reverse=True))
    # Unicode \w: a term is not matched inside a longer word in any script.
    return ("TERM", re.compile(r"(?<!\w)(?:%s)(?!\w)" % alternatives, I), None)


def find_sensitive(text, custom_terms=()):
    """Returns non-overlapping findings sorted by position, as
    (type, start, end, value) tuples. Placeholders already in the text are
    never matched, so masking masked text changes nothing."""
    claimed = bytearray(len(text))
    for match in PLACEHOLDER.finditer(text):
        claimed[match.start():match.end()] = b"\1" * (match.end() - match.start())

    detectors = [detector for group in DETECTORS_BY_CATEGORY.values() for detector in group]
    terms = [term.strip() for term in custom_terms if term.strip()]
    if terms:
        detectors.append(custom_term_detector(terms))

    findings = []
    for kind, pattern, validate in detectors:
        for match in pattern.finditer(text):
            group = next((i for i in range(1, (pattern.groups or 0) + 1) if match.start(i) >= 0), 0)
            start, end = match.span(group)
            value = text[start:end]
            if validate and not validate(value):
                continue
            if 1 in claimed[start:end]:
                continue
            claimed[start:end] = b"\1" * (end - start)
            findings.append((kind, start, end, value))
    return sorted(findings, key=lambda finding: finding[1])


def mapping_path():
    folder = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    return Path(folder) / "klippo-masks.json"


class MaskStore:
    """Placeholders and their original values, kept between Klippo runs.

    The same value always gets the same placeholder, and placeholder numbers
    are never reused for a different value."""

    def __init__(self, path=None):
        self.path = Path(path) if path else mapping_path()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        self.originals = data.get("originals", {})  # placeholder -> value
        self.counters = data.get("counters", {})  # type -> last number used
        self.placeholders = {value: placeholder for placeholder, value in self.originals.items()}

    def mask(self, text, custom_terms=()):
        """Returns the masked text and the types masked, in order."""
        findings = find_sensitive(text, custom_terms)
        parts = []
        last = 0
        for kind, start, end, value in findings:
            parts += [text[last:start], self._placeholder_for(kind, value)]
            last = end
        parts.append(text[last:])
        if findings:
            self._save()
        return "".join(parts), [finding[0] for finding in findings]

    def restore(self, text):
        """Returns the text with original values and the number of placeholders
        replaced; unknown placeholders are left as they are."""
        count = 0

        def original(match):
            nonlocal count
            value = self.originals.get(match.group(0))
            if value is None:
                return match.group(0)
            count += 1
            return value

        return PLACEHOLDER.sub(original, text), count

    def _placeholder_for(self, kind, value):
        placeholder = self.placeholders.get(value)
        if not placeholder:
            number = self.counters.get(kind, 0) + 1
            self.counters[kind] = number
            placeholder = "[%s_%d]" % (kind, number)
            self.placeholders[value] = placeholder
            self.originals[placeholder] = value
        return placeholder

    def _save(self):
        # Write a new file that only this user can read, then swap it in.
        temporary = self.path.with_name(self.path.name + ".tmp")
        descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump({"originals": self.originals, "counters": self.counters}, file)
        os.replace(str(temporary), str(self.path))
