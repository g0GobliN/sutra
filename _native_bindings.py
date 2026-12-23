"""Locate required native packages without importing a namesake from cwd."""

import importlib.util
from pathlib import Path


def installed_init(component: str) -> Path | None:
    """Find the initializer recorded by the matching required companion wheel."""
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
        # The caller raises a clear RuntimeError when this returns None.
        return None
