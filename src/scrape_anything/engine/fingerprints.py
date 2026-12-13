"""Coherent identity profiles for ban evasion.

A profile is a *coherent* browser identity: TLS fingerprint (via curl_cffi
impersonation), a matching User-Agent, and consistent locale headers. Random
fingerprints per request are a tell — real users keep one browser. A profile
that gets burned is retired, not patched.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

# curl_cffi impersonation targets that are current enough to pass
# allowlist-based detectors (do not invent random JA3 strings — see
# curl_cffi docs; servers use allowlists, not blocklists).
IMPERSONATION_TARGETS = [
    "chrome",          # latest stable chrome (JA3/JA4 + H2 settings + headers)
    "chrome131",
    "chrome124",
    "safari",          # latest safari
    "safari17_0",
    "edge101",
]


@dataclass(frozen=True)
class Profile:
    """One coherent browser identity."""

    name: str
    impersonate: str
    extra_headers: dict[str, str] = field(default_factory=dict)

    def headers(self) -> dict[str, str]:
        # curl_cffi impersonate already sets UA, sec-ch-ua, header order etc.
        # Extra headers here must not contradict the impersonated browser.
        return dict(self.extra_headers)


_PROFILES = [
    Profile("chrome-default", "chrome"),
    Profile("chrome-131", "chrome131"),
    Profile("chrome-124", "chrome124"),
    Profile("safari-default", "safari"),
    Profile("safari-17", "safari17_0"),
    Profile("edge-101", "edge101"),
]


def profile(name_or_target: str) -> Profile:
    """Resolve a profile by name or impersonation target."""
    for p in _PROFILES:
        if p.name == name_or_target:
            return p
    # Accept a bare curl_cffi target like "chrome120"
    return Profile(name=name_or_target, impersonate=name_or_target)


def random_profile() -> Profile:
    """Pick a realistic profile (weighted to mainstream Chrome)."""
    return random.choices(_PROFILES, weights=[6, 2, 1, 1, 0.5, 0.5])[0]


def all_profiles() -> list[Profile]:
    return list(_PROFILES)