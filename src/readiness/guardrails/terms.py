"""Engagement term list (GRD-13): the names only the operator can know.

The rules in `config/redaction.yaml` recognise *shapes* (an IP address, an e-mail, a key). They cannot know that
"Aamar Mach" is the client, that "KOL-DC1" is one of its sites or that "R. Sen" approved a change. For each
engagement the operator therefore supplies those names, and the redactor replaces them in document text, in
document names and in every prompt, after the shape rules have run.

Two kinds of entry, both grouped under a category that becomes the placeholder (`<org-01>`, `<site-03>`):

* **terms**: literal names. Matched whole (never inside a longer word), case-insensitively, and tolerant of the
  separators a name picks up in file names and tables: "Aamar Mach" also matches "aamar-mach", "Aamar_Mach" and
  "AamarMach", and all of them share one pseudonym. A term of three characters or fewer ("AM") is matched
  case-sensitively and without that tolerance, so an abbreviation does not swallow an ordinary word.
* **patterns**: regular expressions for families of names that cannot be listed one by one (host names built
  from a site code, project ids with a common prefix). Only from the operator's own file, never from an API
  request: a pattern is code, and a request body must not be able to supply one.

A terms file is YAML and lives with the engagement, never in the repository:

    organisation: [Aamar Mach, Aamar Mach Private Limited]
    people: [R. Sen, Priya Nair]
    sites: [KOL-DC1, MUM-DR1]
    patterns:
      hosts: ['\\b(?:kol|mum)-[a-z0-9]+-[a-z0-9-]+\\b']
      projects: ['\\bam-[a-z0-9-]+\\b']

A plain text file (one name per line, `#` comments) is accepted too; its names get the category `term`.
Do not list technology products (a firewall brand, a backup tool): they are evidence the checks look for.

`suggest_terms` is the reviewer's aid for GRD-04: it lists what still looks like a name after redaction, with
counts, so the operator can decide what belongs in the file. It prints candidates; it never decides."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

import yaml

# (placeholder, identity, original) -> replacement text
TokenFn = Callable[[str, str, str], str]
MAX_TERMS = 5000
MAX_TERM_CHARS = 120
MIN_TERM_CHARS = 2
SHORT_TERM_CHARS = 3  # at or below this length a term is matched exactly as written
_SEPARATORS = re.compile(r"[\s_\-.]+")
_SEP_PATTERN = r"[\s_\-.]{0,3}"
# Not preceded / followed by a letter or digit of any script (underscore counts as a separator, not a letter).
_LEFT, _RIGHT = r"(?<![^\W_])", r"(?![^\W_])"
_SLUG = re.compile(r"[^a-z0-9]+")
# Categories people naturally write, mapped to short placeholders. Anything else becomes its own slug.
_PLACEHOLDERS = {
    "org": ("organisation", "organization", "organisations", "organizations", "org", "client", "clients", "company"),
    "brand": ("brand", "brands", "trademarks"),
    "person": ("people", "person", "persons", "names", "staff", "employees"),
    "site": ("site", "sites", "location", "locations", "offices", "plants"),
    "vendor": ("vendor", "vendors", "supplier", "suppliers", "partners"),
    "host": ("host", "hosts", "hostnames", "servers", "devices"),
    "system": ("system", "systems", "applications", "apps"),
    "project": ("project", "projects", "project_ids"),
    "term": ("term", "terms", "other"),
}
_ALIASES = {alias: slug for slug, aliases in _PLACEHOLDERS.items() for alias in aliases}


class EngagementTermsError(ValueError):
    """A terms file or list that cannot be used. The message never repeats a term."""


def placeholder_for(category: str) -> str:
    key = _SLUG.sub("_", category.strip().lower()).strip("_")
    return _ALIASES.get(key) or (_SLUG.sub("-", key).strip("-")[:20] or "term")


def normalise(term: str) -> str:
    """Identity of a literal term: separators dropped, case folded. "Aamar Mach" == "aamar-mach"."""
    return _SEPARATORS.sub("", term).casefold()


def _is_short(term: str) -> bool:
    return len(_SEPARATORS.sub("", term)) <= SHORT_TERM_CHARS


def _clean(term: object) -> str:
    if not isinstance(term, str | int | float):
        raise EngagementTermsError("engagement terms must be strings")
    text = " ".join(str(term).split())
    if len(text) > MAX_TERM_CHARS:
        raise EngagementTermsError(f"an engagement term is longer than {MAX_TERM_CHARS} characters")
    return text


@dataclass
class EngagementTerms:
    """Literal terms and operator patterns, each with the placeholder its matches are replaced by."""

    literals: dict[str, str] = field(default_factory=dict)  # normalised (or exact, when short) term -> placeholder
    _spelling: dict[str, str] = field(default_factory=dict)  # same key -> the term as the operator wrote it
    patterns: list[tuple[re.Pattern[str], str]] = field(default_factory=list)
    _compiled: tuple[re.Pattern[str] | None, re.Pattern[str] | None] | None = None

    def __bool__(self) -> bool:
        return bool(self.literals or self.patterns)

    def __len__(self) -> int:
        return len(self.literals) + len(self.patterns)

    # -- building ---------------------------------------------------------------------------------------
    def add_term(self, term: object, category: str = "term") -> None:
        text = _clean(term)
        if len(_SEPARATORS.sub("", text)) < MIN_TERM_CHARS:
            return  # a single character is never a name; ignoring it is safer than replacing every "a"
        if len(self.literals) >= MAX_TERMS:
            raise EngagementTermsError(f"more than {MAX_TERMS} engagement terms")
        key = text if _is_short(text) else normalise(text)
        self.literals.setdefault(key, placeholder_for(category))
        self._spelling.setdefault(key, text)
        self._compiled = None

    def add_pattern(self, pattern: object, category: str = "term") -> None:
        if not isinstance(pattern, str) or not pattern.strip():
            raise EngagementTermsError("an engagement pattern must be a non-empty string")
        try:
            compiled = re.compile(pattern, re.M)
        except re.error as exc:
            raise EngagementTermsError(
                f"engagement pattern for '{placeholder_for(category)}' does not compile"
            ) from exc
        if compiled.match(""):
            raise EngagementTermsError(f"engagement pattern for '{placeholder_for(category)}' matches the empty string")
        self.patterns.append((compiled, placeholder_for(category)))

    def extend(self, terms: Iterable[object], category: str = "term") -> EngagementTerms:
        for t in terms:
            self.add_term(t, category)
        return self

    @classmethod
    def from_file(cls, path: Path) -> EngagementTerms:
        try:
            raw = Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            raise EngagementTermsError(f"engagement terms file cannot be read: {type(exc).__name__}") from exc
        terms = cls()
        if Path(path).suffix.lower() not in (".yaml", ".yml", ".json"):
            terms.extend(
                line.strip() for line in raw.splitlines() if line.strip() and not line.lstrip().startswith("#")
            )
            return terms
        try:
            data = yaml.safe_load(raw)
        except yaml.YAMLError as exc:
            raise EngagementTermsError("engagement terms file is not valid YAML") from exc
        if data is None:
            return terms
        if isinstance(data, list):
            return terms.extend(data)
        if not isinstance(data, dict):
            raise EngagementTermsError("engagement terms file must be a mapping of category to names, or a list")
        for category, values in data.items():
            if str(category).lower() == "patterns":
                groups = values if isinstance(values, dict) else {"term": values}
                for cat, pats in (groups or {}).items():
                    for p in pats if isinstance(pats, list) else [pats]:
                        terms.add_pattern(p, str(cat))
            else:
                terms.extend(values if isinstance(values, list) else [values], str(category))
        return terms

    # -- matching ---------------------------------------------------------------------------------------
    def _regexes(self) -> tuple[re.Pattern[str] | None, re.Pattern[str] | None]:
        """One alternation for the tolerant, case-insensitive terms and one for the short exact ones, each with
        the longest alternative first so "Aamar Mach Private Limited" wins over "Aamar Mach"."""
        if self._compiled is None:
            long_alts, short_alts = [], []
            for key, spelling in sorted(self._spelling.items(), key=lambda kv: (-len(kv[1]), kv[1])):
                if _is_short(spelling):
                    short_alts.append(re.escape(key))
                else:
                    parts = [p for p in _SEPARATORS.split(spelling) if p]
                    long_alts.append(_SEP_PATTERN.join(re.escape(p) for p in parts))
            self._compiled = (
                re.compile(f"{_LEFT}(?:{'|'.join(long_alts)}){_RIGHT}", re.I) if long_alts else None,
                re.compile(f"{_LEFT}(?:{'|'.join(short_alts)}){_RIGHT}") if short_alts else None,
            )
        return self._compiled

    def substitute(self, text: str, token: TokenFn) -> str:
        """Replace every match in `text` (a segment that holds no placeholder). `token(placeholder, identity,
        original)` returns the replacement; `identity` is equal for every spelling of the same literal term."""
        tolerant, exact = self._regexes()
        if tolerant is not None:
            text = tolerant.sub(lambda m: self._literal(m.group(0), normalise(m.group(0)), token), text)
        if exact is not None:
            text = exact.sub(lambda m: self._literal(m.group(0), m.group(0), token), text)
        for pattern, placeholder in self.patterns:

            def _sub(m: re.Match[str], placeholder: str = placeholder) -> str:
                return token(placeholder, m.group(0).casefold(), m.group(0))

            text = pattern.sub(_sub, text)
        return text

    def _literal(self, original: str, key: str, token: TokenFn) -> str:
        placeholder = self.literals.get(key)
        if placeholder is None:  # cannot happen for a match of our own alternation; keep the text if it does
            return original
        return token(placeholder, key, self._spelling.get(key, original))


# ---------------------------------------------------------------------------------------------------------
# Reviewer's aid (GRD-04): what still looks like a name after redaction?
# ---------------------------------------------------------------------------------------------------------
_TITLE_PHRASE = re.compile(r"\b[A-Z][a-z]+(?:[ \t][A-Z][a-z]+){1,3}\b")
_HOST_LIKE = re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+\b")
_CODE_LIKE = re.compile(r"\b[A-Z]{2,6}(?:-[A-Z0-9]{2,})+\b")
_DATE_LIKE = re.compile(
    r"(?i)(?:\d{1,2}-)?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*-\d{2,4}|\d{4}-\d{2}(?:-\d{2})?"
)
_RUN_OF_DIGITS = re.compile(r"\d{2,}$")
_PLACEHOLDER_TEXT = re.compile(r"<[a-z0-9\-]+-\d{2,}>|\[REDACTED:[a-z0-9\-]+\]")


def suggest_terms(
    texts: Iterable[str], stopwords: Iterable[str] = (), min_count: int = 3, top: int = 40
) -> dict[str, list[tuple[str, int]]]:
    """Candidates that survive redaction, most frequent first, in three groups:

    * `phrases`: runs of two to four capitalised words (organisation, people and place names; also headings,
      which the reviewer discards). A phrase made only of `stopwords` is dropped.
    * `hosts`: hyphenated tokens that carry a digit (`kol-dc1-esx01`); dates are left out.
    * `codes`: upper-case hyphenated codes (`KOL-DC1`).
    Hosts and codes are grouped by their first part, so a family shows as one line (`KOL-* (37 distinct)`) that
    a single pattern can cover; a family of one shows the token itself.

    Counts only; the caller decides what is a name. Runs on redacted text, so what an existing rule or term
    already replaces never shows up."""
    stop = {str(w).casefold() for w in stopwords}
    phrases: Counter[str] = Counter()
    families: dict[str, tuple[Counter[str], dict[str, set[str]]]] = {"hosts": (Counter(), {}), "codes": (Counter(), {})}
    for text in texts:
        text = _PLACEHOLDER_TEXT.sub(" ", text)
        for m in _TITLE_PHRASE.finditer(text):
            words = m.group(0).split()
            if not all(w.casefold() in stop for w in words):
                phrases[" ".join(words)] += 1
        for m in _HOST_LIKE.finditer(text):
            token = m.group(0)
            if _CODE_LIKE.fullmatch(token):
                group, token = "codes", token
            elif any(ch.isdigit() for ch in token) and not _DATE_LIKE.fullmatch(token):
                group, token = "hosts", token.lower()
            else:
                continue
            total, distinct = families[group]
            prefix = _RUN_OF_DIGITS.sub("#", token.split("-", 1)[0])  # st001, st002 ... are one family
            total[prefix] += 1
            distinct.setdefault(prefix, set()).add(token)

    def _families(group: str) -> list[tuple[str, int]]:
        total, distinct = families[group]
        out = []
        for prefix, n in total.most_common(top):
            if n >= min_count:
                members = distinct[prefix]
                label = next(iter(members)) if len(members) == 1 else f"{prefix}-* ({len(members)} distinct)"
                out.append((label, n))
        return out

    names = [(k, n) for k, n in phrases.most_common(top) if n >= min_count]
    return {"phrases": names, "hosts": _families("hosts"), "codes": _families("codes")}
