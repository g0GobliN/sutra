"""Locate optional native packages without importing a namesake from cwd."""

import importlib.util
from pathlib import Path


def installed_init(component: str) -> Path | None:
    """Only use an initializer recorded by the matching companion wheel."""
    package = f"{component}_rs"
    try:
        # Avoid metadata discovery on ordinary pure-Python installations.
        if importlib.util.find_spec(package) is None:
            return None
        from importlib.metadata import distribution

        dist = distribution(f"sutra-agent-native-{component}")
        init = Path(package, "__init__.py")
        if not any(Path(item) == init for item in dist.files or ()):
            return None
        return Path(dist.locate_file(init))
    except Exception:
        # Missing or malformed optional metadata must not break host startup.
        return None
