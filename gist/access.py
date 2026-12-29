"""Per-gist read policy, independent of the publishing allowlist."""

import re
import time
from dataclasses import dataclass, field
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import Field

Visibility = Literal["public", "authenticated", "organization"]
Organizations = Annotated[list[str], Field(max_length=20)]
_ORG = re.compile(r"[a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)*")
MEMBERSHIP_TTL = 3600


@dataclass(frozen=True)
class Viewer:
    name: str
    organizations: frozenset[str] = frozenset()
    publisher: bool = False
    memberships_until: float = field(
        default_factory=lambda: time.time() + MEMBERSHIP_TTL
    )

    @property
    def memberships_fresh(self) -> bool:
        return self.memberships_until > time.time()

    def require_publisher(self) -> str:
        if not self.publisher:
            raise HTTPException(
                403, "This HF account isn't on the publishing allowlist."
            )
        return self.name


def normalize_access(visibility, organizations):
    if visibility not in ("public", "authenticated", "organization"):
        raise HTTPException(422, "Unknown visibility.")
    if organizations is None:
        organizations = []
    if not isinstance(organizations, list) or len(organizations) > 20:
        raise HTTPException(422, "Supply a list of up to 20 HF organizations.")
    if visibility == "organization" and not organizations:
        raise HTTPException(422, "Specify at least one HF organization.")
    if visibility != "organization" and organizations:
        raise HTTPException(422, "Only organization visibility accepts organizations.")
    names = []
    for name in organizations:
        if not isinstance(name, str) or len(name) > 96 or not _ORG.fullmatch(name):
            raise HTTPException(422, "Use HF organization names, not URLs or @handles.")
        if name.lower() not in names:
            names.append(name.lower())
    return visibility, names


def require_access(doc, viewer: Viewer | None):
    if doc["visibility"] == "public":
        return
    if viewer is None:
        raise HTTPException(401, "Sign in with Hugging Face to read this gist.")
    if viewer.name == doc["owner"] or doc["visibility"] == "authenticated":
        return
    if doc["visibility"] == "organization":
        if not viewer.memberships_fresh:
            raise HTTPException(401, "Sign in again to verify organization membership.")
        if not viewer.organizations.isdisjoint(doc["organizations"]):
            return
    raise HTTPException(
        403, "Your Hugging Face account does not have access to this gist."
    )
