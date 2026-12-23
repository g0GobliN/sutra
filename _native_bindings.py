"""Locate required native packages without importing a namesake from cwd."""

from pathlib import Path


def installed_init(component: str) -> Path | None:
    """Find a bundled extension package in the installed sutra-agent wheel."""
    package = f"{component}_rs"
    try:
        from importlib.metadata import distribution

        dist = distribution("sutra-agent")
        init = Path(package, "__init__.py")
        if not any(Path(item) == init for item in dist.files or ()):
            return None
        return Path(dist.locate_file(init))
    except Exception:
        # The caller raises a clear RuntimeError when this returns None.
        return None
