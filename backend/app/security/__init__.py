"""Load authentication only when requested; log helpers need no database."""
from importlib import import_module

__all__ = [
    "hash_password",
    "verify_password",
    "create_access_token",
    "get_current_user",
    "get_current_admin_user",
    "verify_admin_key_or_user",
]


def __getattr__(name):
    if name not in __all__:
        raise AttributeError(name)
    value = getattr(import_module("backend.app.security.auth"), name)
    globals()[name] = value
    return value
