"""A user of the system: the e-mail Cloudflare Access verified (multi-user
decision 1). No password and no login of the app's own exist anywhere."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from strategy_manager.identity.domain.plan import Plan
from strategy_manager.identity.domain.profile import Profile
from strategy_manager.shared.domain.mode import Mode


class InvalidEmailError(ValueError):
    pass


def normalize_email(raw: str) -> str:
    """The one spelling of an address: trimmed and lower-cased.

    Access reports what the identity provider sent, and a provider may keep the
    case the person typed, so ``Owner@x`` and ``owner@x`` must be one user. The
    check is deliberately shallow -- one ``@`` with something on each side and
    no inner whitespace. Access already verified the address; this only refuses
    a value that cannot be one, so a broken claim never becomes a user."""

    email = raw.strip().lower()
    local, at, domain = email.partition("@")
    if not at or not local or not domain or "@" in domain or any(c.isspace() for c in email):
        raise InvalidEmailError("not an e-mail address")
    return email


@dataclass(frozen=True)
class User:
    id: UUID
    email: str
    created_at: datetime
    last_seen_at: datetime
    # The user's own mode (migration ``0035``); the brake over everyone is applied
    # on top of it, never stored here.
    mode: Mode
    # None until the user chooses one (migration ``0036``, decision 27).
    display_name: str | None = None
    # None until the sign-up form is sent (migration ``0046``, public-site LS3).
    profile: Profile | None = None
    # When the admin suspended the account, None while it is not (migration
    # ``0047``, public-site LS9).
    suspended_at: datetime | None = None
    # The plan as stored and the date a plan other than Free runs until (migration
    # ``0053``, paid-plans PP.3a). ``effective_plan`` says which one is in force.
    plan: Plan = Plan.FREE
    plan_until: datetime | None = None

    @property
    def suspended(self) -> bool:
        return self.suspended_at is not None
