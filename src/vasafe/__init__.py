"""vasafe - Voice Agent Safety & Invariant Verification framework.

Continuously audits autonomous voice-agent calls (100k+/day) against
policy invariants expressed as content rules, tool-use constraints and
finite-trace temporal logic, with statistical monitoring on top.
"""
__version__ = "1.0.0"

from .models import Call, Turn, ToolCall, Violation, CallAudit  # noqa: F401
from .policy import load_policy  # noqa: F401
from .engine import Auditor  # noqa: F401
