"""Exercise wheel discovery outside the checkout layout."""

import sys

import pytest

from sutra import engine, language, parsers


@pytest.mark.parametrize("component,owner,loader,switch", [
    ("engine", engine, engine._load_rust_patch_detector, "PATCH"),
    ("core", engine, engine._load_rust_elide, "ELIDE"),
    ("language", language, language._load_rust_language, "LANGUAGE"),
    ("parsers", parsers, parsers._load_rust_scanner, "FIND"),
])
def test_installed_binding(tmp_path, monkeypatch, component, owner, loader, switch):
    monkeypatch.setattr(owner, "__file__", str(tmp_path / "sutra" / "module.py"))
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delenv(f"SUTRA_RUST_{switch}", raising=False)
    name = component + "_rs"
    monkeypatch.delitem(sys.modules, "_sutra_" + name, raising=False)
    monkeypatch.delitem(sys.modules, "_sutra_" + name + "._native", raising=False)
    package = tmp_path / name
    package.mkdir()
    init = package / "__init__.py"
    init.write_text("loaded = True")
    (package / "_native.pyd").touch()
    metadata = tmp_path / f"sutra_agent_native_{component}-1.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text(
        f"Name: sutra-agent-native-{component}\nVersion: 1.0\n"
    )
    # Finding a same-named package is insufficient without a wheel record;
    # the runtime fails clearly rather than silently using a Python twin.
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
        # The old A/B switch no longer disables the single native runtime.
        monkeypatch.setenv(f"SUTRA_RUST_{switch}", "0")
        loaded = loader()
        assert getattr(loaded, "__name__", "").startswith("_sutra_")
        monkeypatch.delenv(f"SUTRA_RUST_{switch}")
        init.write_text("raise ImportError('broken binding')")
        with pytest.raises(RuntimeError, match="failed to load"):
            loader()
    finally:
        sys.modules.pop("_sutra_" + name, None)
