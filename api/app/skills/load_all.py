"""Import every skill module so the @skill decorators fill the registry."""
from app.skills.auditor import skills as _auditor  # noqa: F401
from app.skills.tracker import skills as _tracker  # noqa: F401
from app.harness.core import REGISTRY

__all__ = ["REGISTRY"]
