"""Idempotent seed of families/allocations/users from ENVIRONMENT secrets. No default passwords exist anywhere:
an account is created only if its BOOTSTRAP_PASSWORD_* variable is set (>=12 chars). Existing users are never overwritten."""
from __future__ import annotations

import os
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import hash_password
from .models import Family, FamilyAllocation, User, audit

N_FAMILIES = 14   # brief mentions a 14-family pilot; allocation shares remain ILLUSTRATIVE until the client states them


# ILLUSTRATIVE contributions (USD) summing to the 100,000 pilot capital, mirroring the reference build. Replace with the real figures.
ILLUSTRATIVE_USD = [14000, 12000, 10500, 9500, 8500, 7500, 7000, 6500, 6000, 5500, 4500, 3500, 3000, 2000]
assert len(ILLUSTRATIVE_USD) == N_FAMILIES and sum(ILLUSTRATIVE_USD) == 100000
ILLUSTRATIVE_NOTE = "ILLUSTRATIVE split (USD 14,000 down to 2,000) for display only; the actual contributions have not been provided."


def family_slug(fid: str) -> str:
    return "family-" + fid[3:]          # fam01 -> family-01


def seed_families(s: Session) -> None:
    """Create families and keep ILLUSTRATIVE allocations current. An allocation marked as real (illustrative=False) is never touched."""
    from sqlalchemy import select
    from .clock import utcnow
    for i in range(1, N_FAMILIES + 1):
        fid = f"fam{i:02d}"
        want = (Decimal(ILLUSTRATIVE_USD[i - 1]) / 1000).quantize(Decimal("0.0001"))
        fam = s.get(Family, fid)
        if fam is None:
            s.add(Family(id=fid, name=f"Family {i:02d}"))
            s.add(FamilyAllocation(family_id=fid, share_pct=want, illustrative=True, note=ILLUSTRATIVE_NOTE))
            continue
        if fam.name == f"Family {i}":
            fam.name = f"Family {i:02d}"
        latest = s.scalars(select(FamilyAllocation).where(FamilyAllocation.family_id == fid).order_by(FamilyAllocation.effective_from.desc())).first()
        if latest is None or (latest.illustrative and Decimal(latest.share_pct) != want):
            s.add(FamilyAllocation(family_id=fid, share_pct=want, illustrative=True, note=ILLUSTRATIVE_NOTE, effective_from=utcnow()))
    s.flush()


ACCOUNTS = [  # username, display, role, family, env var
    ("karthik", "Karthik (Investment Head)", "investment_head", None, "BOOTSTRAP_PASSWORD_KARTHIK"),
    ("anand", "Anand (Owner)", "owner", None, "BOOTSTRAP_PASSWORD_ANAND"),
    ("admin", "System Admin", "admin", None, "BOOTSTRAP_PASSWORD_ADMIN"),
    ("family1", "Family 1 representative", "family_rep", "fam01", "BOOTSTRAP_PASSWORD_FAMILY1"),
    ("family2", "Family 2 representative", "family_rep", "fam02", "BOOTSTRAP_PASSWORD_FAMILY2"),
]


def seed_users(s: Session) -> list[str]:
    created = []
    for username, display, role, fam, var in ACCOUNTS:
        pw = os.environ.get(var, "")
        if len(pw) < 12 or s.scalars(select(User.id).where(User.username == username)).first():
            continue
        s.add(User(username=username, display_name=display, role=role, family_id=fam, password_hash=hash_password(pw)))
        audit(s, "user.created", {"username": username, "role": role})
        created.append(username)
    s.flush()
    return created
