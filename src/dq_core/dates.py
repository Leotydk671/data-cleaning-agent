from __future__ import annotations

import re
from dataclasses import dataclass


SAFE_DIRECTIVES = frozenset({"%Y", "%m", "%d", "%H", "%M", "%S", "%f", "%z", "%%"})
LOCALE_DIRECTIVES = frozenset({"%x", "%c", "%X", "%a", "%A", "%b", "%B", "%p", "%Z"})
TWO_DIGIT_YEAR_DIRECTIVES = frozenset({"%y"})
CANONICAL_PREFIXES = ("%Y-%m-%d", "%Y/%m/%d")


@dataclass(frozen=True)
class DateFormatAssessment:
    alternative_format: str | None
    issues: tuple[str, ...]
    canonical: bool
    user_asserted: bool

    @property
    def blocking_issues(self) -> tuple[str, ...]:
        blocking = {"unsupported_directive", "locale_dependent", "two_digit_year"}
        return tuple(issue for issue in self.issues if issue in blocking)

    @property
    def uncertain(self) -> bool:
        return bool(self.issues)


def _directives(date_format: str) -> list[str]:
    result: list[str] = []
    index = 0
    while index < len(date_format):
        if date_format[index] != "%":
            index += 1
            continue
        if index + 1 >= len(date_format):
            result.append("%")
            break
        result.append(date_format[index:index + 2])
        index += 2
    return result


def analyze_date_format(date_format: str, user_asserted: bool = True) -> DateFormatAssessment:
    directives = _directives(date_format)
    issues: list[str] = []
    if any(item in LOCALE_DIRECTIVES for item in directives):
        issues.append("locale_dependent")
    if any(item in TWO_DIGIT_YEAR_DIRECTIVES for item in directives):
        issues.append("two_digit_year")
    if any(item not in SAFE_DIRECTIVES and item not in LOCALE_DIRECTIVES and item not in TWO_DIGIT_YEAR_DIRECTIVES for item in directives):
        issues.append("unsupported_directive")
    if re.search(r"%(?:d|m)%(?:d|m)", date_format):
        issues.append("compact_date_fields")

    canonical = any(date_format.startswith(prefix) for prefix in CANONICAL_PREFIXES)
    alternative: str | None = None
    if not canonical and "%d" in directives and "%m" in directives:
        alternative = re.sub(r"%(?:d|m)", lambda match: "%m" if match.group(0) == "%d" else "%d", date_format)

    return DateFormatAssessment(
        alternative_format=alternative,
        issues=tuple(dict.fromkeys(issues)),
        canonical=canonical,
        user_asserted=user_asserted,
    )
