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


def seed_families(s: Session) -> None:
    for i in range(1, N_FAMILIES + 1):
        fid = f"fam{i:02d}"
        if s.get(Family, fid) is None:
            s.add(Family(id=fid, name=f"Family {i}"))
            s.add(FamilyAllocation(family_id=fid, share_pct=(Decimal(100) / N_FAMILIES).quantize(Decimal("0.0001")), illustrative=True,
                                   note="ILLUSTRATIVE equal split (1/14) for display only; the actual allocation has not been provided."))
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
