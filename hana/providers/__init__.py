"""Provider package — importing this module registers all built-in providers."""
from .base import Provider, available_providers, get_provider_class, register
from . import javbus, javdb, fanza, javfree, theporndb  # noqa: F401  (register on import)

__all__ = ["Provider", "available_providers", "get_provider_class", "register"]
