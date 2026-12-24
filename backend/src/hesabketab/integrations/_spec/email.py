"""ناحیهٔ `integrations.email`: ایمیل."""

from hesabketab.core.api import email_senders
from hesabketab.kernel.modules import SpecFragment

FRAGMENT = SpecFragment(provides={email_senders.name: "hesabketab.integrations.api.email:EmailSenders"})
