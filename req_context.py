# req_context.py
from contextvars import ContextVar
from typing import Optional, Any

_company_id_ctx: ContextVar[Optional[int]] = ContextVar("company_id", default=None)

def set_company_id(value: Optional[int]) -> object:
    """Set per-request company_id and return a reset token."""
    return _company_id_ctx.set(value)

def reset_company_id(token: object) -> None:
    """Reset to the previous value using the token returned by set_company_id."""
    _company_id_ctx.reset(token)

def get_company_id() -> Optional[int]:
    """Read company_id anywhere (e.g., in tree.py)."""
    # breakpoint()    
    return _company_id_ctx.get()
