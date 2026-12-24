"""ناحیهٔ `integrations.sms`: پیامک."""

from hesabketab.core.api import sms_senders
from hesabketab.kernel.modules import SpecFragment

FRAGMENT = SpecFragment(provides={sms_senders.name: "hesabketab.integrations.api.sms:SmsSenders"})
