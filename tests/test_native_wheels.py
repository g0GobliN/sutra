"""Exercise installed-wheel extension discovery outside the checkout layout."""

import sys

import pytest

from sutra import engine, language, parsers


@pytest.mark.parametrize("component,owner,loader", [
    ("engine", engine, engine._load_rust_patch_detector),
    ("core", engine, engine._load_rust_elide),
    ("language", language, language._load_rust_language),
    ("parsers", parsers, parsers._load_rust_scanner),
])
def test_installed_binding(tmp_path, monkeypatch, component, owner, loader):
    monkeypatch.setattr(owner, "__file__", str(tmp_path / "sutra" / "module.py"))
    monkeypatch.syspath_prepend(str(tmp_path))
    name = component + "_rs"
    monkeypatch.delitem(sys.modules, "_sutra_" + name, raising=False)
    monkeypatch.delitem(sys.modules, "_sutra_" + name + "._native", raising=False)
    package = tmp_path / name
    package.mkdir()
    init = package / "__init__.py"
    init.write_text("loaded = True")
    (package / "_native.pyd").touch()
    metadata = tmp_path / "sutra_agent-1.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text("Name: sutra-agent\nVersion: 1.0\n")
    # Finding a same-named package without a wheel record is insufficient:
    # the loader fails clearly rather than importing a namesake from cwd.
    with pytest.raises(RuntimeError, match="requires the compiled"):
        loader()
    (metadata / "RECORD").write_text(
        f"{name}/__init__.py,,\n{name}/_native.pyd,,\n"
    )
    shadow = tmp_path / "shadow" / name
    shadow.mkdir(parents=True)
    (shadow / "__init__.py").write_text("raise RuntimeError")
    monkeypatch.syspath_prepend(str(shadow.parent))
    try:
        assert loader().loaded
        # The extension is required; an env switch cannot disable it.
        monkeypatch.setenv("SUTRA_RUST_PATCH", "0")
        assert loader().loaded
        init.write_text("raise ImportError('broken binding')")
        with pytest.raises(RuntimeError, match="failed to load"):
            loader()
    finally:
        sys.modules.pop("_sutra_" + name, None)
