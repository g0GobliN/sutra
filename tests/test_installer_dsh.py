"""The DeepSeek Harness target writes one bundle and lets the harness add it.

A harness capability is a package directory, not a settings key, so the adapter's job
is narrow: copy the bundle beside the harness home, fill in the interpreter that can
import sutra, and ask the harness CLI to attach it to the profile. These tests pin
that the copy happens, that a dry run writes nothing, and that the doctor tells a
missing bundle from an attached one.

The CLI is injected as an argv prefix so the tests run the same way on Windows, where
there is no shell script to put on PATH.
"""

import json
import pathlib
import sys

import pytest

from conftest import plugin_module

dsh = plugin_module("dsh")


@pytest.fixture()
def fake_cli(tmp_path):
    """An argv prefix that records what the adapter asked the harness to do."""
    record = tmp_path / "cli-calls.txt"
    recorder = tmp_path / "recorder.py"
    recorder.write_text(
        "import pathlib, sys\n"
        f"pathlib.Path({str(record)!r}).write_text(' '.join(sys.argv[1:]), encoding='utf-8')\n",
        encoding="utf-8",
    )
    return [sys.executable, str(recorder)], record


def test_the_bundle_is_written_and_attached_to_the_profile(tmp_path, fake_cli):
    home = tmp_path / "dsh"
    cli, record = fake_cli

    status = dsh.install(python=sys.executable, home_dir=home, name="desktop", cli=cli)

    assert status == 0
    target = home / "sutra-host"
    assert sorted(path.name for path in target.iterdir()) == sorted(dsh.BUNDLE_FILES)
    patch = (target / "cordis.patch.yml").read_text(encoding="utf-8")
    assert f"python: {sys.executable}" in patch
    assert "id: dsh-sutra-host" in patch
    assert "mode:" not in patch
    assert record.read_text(encoding="utf-8") == f"plugin --profile desktop add {target}"


def test_generated_config_and_preset_do_not_bake_a_mode():
    """Mode resolves from SUTRA_MODE / the mode file at runtime, like the CLI."""
    assert "mode:" not in dsh._patch_text("/usr/bin/python3", "/opt/lib")
    preset = dsh._preset_block("/usr/bin/python3", "/opt/lib", "    ")
    assert not any("mode:" in line for line in preset)
    template = dsh.template("cordis.patch.yml").read_text(encoding="utf-8")
    assert "mode:" not in template


def test_reinstall_refreshes_an_old_bundle_with_the_restore_env(tmp_path, fake_cli):
    home = tmp_path / "dsh"
    target = home / "sutra-host"
    target.mkdir(parents=True)
    for filename in dsh.BUNDLE_FILES:
        (target / filename).write_text("old bundle content\n", encoding="utf-8")
    (target / "keep.txt").write_text("user file\n", encoding="utf-8")
    cli, record = fake_cli

    assert dsh.install(python=sys.executable, home_dir=home, name="desktop",
                       cli=cli) == 0
    refreshed = (target / "index.js").read_text(encoding="utf-8")
    assert "SUTRA_RESTORE_UNSCOPED: '1'" in refreshed
    assert refreshed == dsh.template("index.js").read_text(encoding="utf-8")
    assert (target / "keep.txt").read_text(encoding="utf-8") == "user file\n"

    assert dsh.install(python=sys.executable, home_dir=home, name="desktop",
                       cli=cli) == 0
    assert (target / "index.js").read_text(encoding="utf-8") == refreshed
    assert (target / "keep.txt").read_text(encoding="utf-8") == "user file\n"
    backups = list(home.glob("sutra-host.bak-*"))
    assert len(backups) == 1
    assert (backups[0] / "index.js").read_text(encoding="utf-8") == "old bundle content\n"


def test_a_dry_run_writes_nothing(tmp_path, fake_cli):
    home = tmp_path / "dsh"
    cli, record = fake_cli

    status = dsh.install(python=sys.executable, home_dir=home, name="desktop", dry_run=True, cli=cli)

    assert status == 0
    assert not (home / "sutra-host").exists()
    assert not record.exists()


def test_the_python_path_travels_into_the_bundle_config(tmp_path, fake_cli):
    home = tmp_path / "dsh"
    cli, _record = fake_cli

    dsh.install(python=sys.executable, python_path="/opt/sutra/lib", home_dir=home, cli=cli)

    patch = (home / "sutra-host" / "cordis.patch.yml").read_text(encoding="utf-8")
    assert "pythonPath: /opt/sutra/lib" in patch


def test_configured_reads_the_profile_manifest(tmp_path):
    home = tmp_path / "dsh"
    profile = home / "profiles" / "desktop"
    profile.mkdir(parents=True)
    (profile / "package.json").write_text(
        json.dumps({"dependencies": {"dsh-sutra-host": "link:../../sutra-host"}}),
        encoding="utf-8",
    )

    assert dsh.configured(home) is True
    assert dsh.configured(home, name="other") is False


def test_doctor_separates_an_unattached_copy_from_a_missing_one(tmp_path):
    home = tmp_path / "dsh"

    empty = dsh.doctor(home_dir=home)
    assert empty["files"] == []
    assert empty["status"] == "fail"

    target = home / "sutra-host"
    target.mkdir(parents=True)
    for filename in dsh.BUNDLE_FILES:
        (target / filename).write_text("placeholder\n", encoding="utf-8")
    copied = dsh.doctor(home_dir=home)
    assert copied["copy"] == "current"
    assert copied["attached"] is False
    assert copied["status"] == "partial"


def test_doctor_reports_what_the_stage_has_actually_saved(tmp_path):
    """A wired bundle is not a working stage.

    The preset defect produced a healthy doctor line while the scripted model made no tool call
    ever reached the seam, so the doctor reports the seam's own log instead of
    implying that wiring means saving.
    """

    home = tmp_path / "dsh"
    target = home / "sutra-host"
    target.mkdir(parents=True)
    for filename in dsh.BUNDLE_FILES:
        (target / filename).write_text("placeholder\n", encoding="utf-8")

    empty = dsh.doctor(home_dir=home)
    assert empty["stage"] == "never"
    assert empty["rewrites"] == 0
    assert any("no tool result has been trimmed" in problem for problem in empty["problems"])

    log = home / "sutra" / "stats.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text(
        json.dumps({"at": "2026-11-23T09:39:30+0900", "saved_bytes": 0}) + "\n"
        + json.dumps({"at": "2026-11-23T09:40:00+0900", "saved_bytes": 45725}) + "\n"
        + "not json\n",
        encoding="utf-8",
    )

    saved = dsh.doctor(home_dir=home)
    assert saved["stage"] == "saved"
    assert saved["rewrites"] == 1
    assert saved["saved_bytes"] == 45725
    assert saved["last_saved"] == "2026-11-23T09:40:00+0900"


def test_the_bundle_declares_its_dependency_in_the_form_cordis_reads():
    """Cordis takes `inject` as a map of service names.

    An object such as `{ required: [...], optional: [...] }` is read as two
    services literally named "required" and "optional", so the plugin waits for
    them forever and its fiber never leaves the pending phase. The bundle must
    therefore declare only the services it needs, by name.
    """

    source = dsh.template("index.js").read_text(encoding="utf-8")

    assert "export const inject = ['tools']" in source
    assert "export const inject = {" not in source


def test_the_default_seam_path_points_at_the_tree_that_installed_it(tmp_path, fake_cli):
    """A source checkout is not importable from the interpreter's own path.

    Without PYTHONPATH the seam runs whatever `sutra` happens to be installed in
    site-packages — often an older release that answers "unknown command" for
    `process-result`, which the plugin reads as "nothing to do". The default has
    to name the directory this package was imported from.
    """

    home = tmp_path / "dsh"
    cli, _ = fake_cli

    assert dsh.install(python=sys.executable, home_dir=home, cli=cli) == 0

    patch = (home / "sutra-host" / "cordis.patch.yml").read_text(encoding="utf-8")
    assert f"pythonPath: {pathlib.Path(dsh.__file__).resolve().parent.parent}" in patch


def test_the_bundle_reads_the_result_not_the_decision(tmp_path, fake_cli):
    """An accepted post-execute decision carries no content of its own.

    The waterfall hands the listener `(exec, result)` and a default
    `{kind: "accept"}` decision; the tool's text is on `result.content`. Reading
    `decision.content` therefore found nothing and every live tool call passed
    through untrimmed.
    """

    source = dsh.template("index.js").read_text(encoding="utf-8")

    assert "result?.content" in source
    assert "decision.content" not in source


def _profile_with_preset(tmp_path, preset="preset-test"):
    patch = tmp_path / "dsh" / "profiles" / "desktop" / "cordis.patch.yml"
    patch.parent.mkdir(parents=True)
    patch.write_text(
        "# Hand-written profile.\n"
        "- insert:\n"
        "    - id: agent-preset-registry\n"
        "      config:\n"
        f"        default: {preset}\n"
        "    - id: preset-a\n"
        "      name: '@deepseek-ai/dsh-agent-preset'\n"
        "      plugins:\n"
        "        - id: plugin-one\n"
        "          name: plugin-one\n",
        encoding="utf-8",
    )
    return patch


def test_the_preset_entry_is_inserted_once(tmp_path, fake_cli):
    """A profile-level entry never sees a model tool call; the preset does.

    `tools/post-execute` is scoped to the calling agent's own scope chain, so the
    bundle has to be composed *inside* the preset that builds the agent.
    """

    home = tmp_path / "dsh"
    cli, _ = fake_cli
    patch = _profile_with_preset(tmp_path)

    assert dsh.install(python=sys.executable, home_dir=home, cli=cli) == 0

    text = patch.read_text(encoding="utf-8")
    assert text.count(f"- id: {dsh.BUNDLE_NAME}") == 1
    entry = [line for line in text.splitlines() if line.strip() == f"- id: {dsh.BUNDLE_NAME}"]
    plugins = [line for line in text.splitlines() if line.strip() == "plugins:"][0]
    assert len(entry[0]) - len(entry[0].lstrip()) > len(plugins) - len(plugins.lstrip()), (
        "the entry must nest under plugins:"
    )
    assert "mode:" not in text

    assert dsh.wire_preset(sys.executable, "/tmp/lib", home_dir=home) == "present"
    assert patch.read_text(encoding="utf-8").count(f"- id: {dsh.BUNDLE_NAME}") == 1


def test_uninstall_takes_the_preset_entry_back(tmp_path, fake_cli):
    """Leaving the entry behind would load a bundle whose directory is gone."""

    home = tmp_path / "dsh"
    cli, _ = fake_cli
    patch = _profile_with_preset(tmp_path)

    assert dsh.install(python=sys.executable, home_dir=home, cli=cli) == 0
    assert dsh.uninstall(home_dir=home, cli=cli) == 0

    assert dsh.BUNDLE_NAME not in patch.read_text(encoding="utf-8")
    assert "plugin-one" in patch.read_text(encoding="utf-8")


def test_a_profile_without_a_preset_is_reported_not_guessed(tmp_path, fake_cli):
    """An empty profile has nothing to compose into; the install says so."""

    home = tmp_path / "dsh"
    cli, _ = fake_cli
    patch = home / "profiles" / "desktop" / "cordis.patch.yml"
    patch.parent.mkdir(parents=True)
    patch.write_text("- insert: []\n", encoding="utf-8")

    assert dsh.install(python=sys.executable, home_dir=home, cli=cli) == 0

    assert dsh.wire_preset(sys.executable, "/tmp/lib", home_dir=home) == "no-preset"
    assert patch.read_text(encoding="utf-8") == "- insert: []\n"


def test_the_doctor_line_names_what_the_stage_has_saved():
    """`wired` and `working` are different claims, and the line says which one holds."""

    saving = {
        "status": "pass",
        "profile": "desktop",
        "copy": "current",
        "attached": True,
        "preset": "wired",
        "stage": "saved",
        "rewrites": 3,
        "saved_bytes": 3_145_728,
        "last_saved": "2026-11-23T09:40:00+0900",
        "problems": [],
    }
    line = dsh.format_doctor(saving)
    assert line.startswith("dsh: status=pass profile=desktop copy=current")
    assert "preset=wired" in line
    assert "stage=saved rewrites=3 saved=3.0 MB last=2026-11-23T09:40:00+0900" in line

    idle = dsh.format_doctor({**saving, "stage": "never", "rewrites": 0})
    assert "stage=never" in idle
    assert "saved=" not in idle.split("·")[0]

    broken = dsh.format_doctor({"error": "boom"})
    assert broken == "dsh: error: boom"


def test_uninstall_without_the_host_binary_removes_owned_entries(tmp_path, fake_cli):
    """Uninstall must not confuse a missing binary with a dry run."""

    home = tmp_path / "dsh"
    cli, _ = fake_cli
    patch = _profile_with_preset(tmp_path)
    manifest = home / "profiles" / "desktop" / "package.json"
    manifest.write_text(json.dumps({
        "name": "profile",
        "dependencies": {"existing-plugin": "0.2.0"},
    }, indent=2) + "\n", encoding="utf-8")
    assert dsh.install(python=sys.executable, home_dir=home, cli=cli) == 0
    package = json.loads(manifest.read_text(encoding="utf-8"))
    package["dependencies"][dsh.BUNDLE_NAME] = "link:../../sutra-host"
    manifest.write_text(json.dumps(package, indent=2) + "\n", encoding="utf-8")
    before_patch = patch.read_bytes()
    before_manifest = manifest.read_bytes()

    assert dsh.uninstall(home_dir=home, name="desktop", dry_run=True, cli=[]) == 0
    assert (home / "sutra-host").exists()
    assert patch.read_bytes() == before_patch
    assert manifest.read_bytes() == before_manifest

    assert dsh.uninstall(home_dir=home, name="desktop", cli=[]) == 0
    assert not (home / "sutra-host").exists()
    assert dsh.BUNDLE_NAME not in patch.read_text(encoding="utf-8")
    assert json.loads(manifest.read_text(encoding="utf-8"))["dependencies"] == {
        "existing-plugin": "0.2.0"}
    assert list(manifest.parent.glob("package.json.bak-*"))
    assert patch.read_text(encoding="utf-8").count("preset-test") == 1


def test_uninstall_with_the_host_binary_removes_dependency_and_keeps_others(
        tmp_path, fake_cli):
    home = tmp_path / "dsh"
    cli, _ = fake_cli
    patch = _profile_with_preset(tmp_path)
    manifest = home / "profiles" / "desktop" / "package.json"
    manifest.write_text(json.dumps({
        "name": "profile",
        "dependencies": {"existing-plugin": "0.2.0"},
    }, indent=2) + "\n", encoding="utf-8")
    assert dsh.install(python=sys.executable, home_dir=home, cli=cli) == 0
    package = json.loads(manifest.read_text(encoding="utf-8"))
    package["dependencies"][dsh.BUNDLE_NAME] = "link:../../sutra-host"
    manifest.write_text(json.dumps(package, indent=2) + "\n", encoding="utf-8")

    assert dsh.uninstall(home_dir=home, name="desktop", cli=cli) == 0

    assert not (home / "sutra-host").exists()
    assert json.loads(manifest.read_text(encoding="utf-8"))["dependencies"] == {
        "existing-plugin": "0.2.0"}
    assert dsh.BUNDLE_NAME not in patch.read_text(encoding="utf-8")


def test_install_warns_when_the_profile_patch_file_is_missing(
        tmp_path, fake_cli, capsys):
    home = tmp_path / "dsh"
    cli, _ = fake_cli
    manifest = home / "profiles" / "desktop" / "package.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"dependencies": {}}), encoding="utf-8")

    assert dsh.install(python=sys.executable, home_dir=home,
                       name="desktop", cli=cli) == 0

    output = capsys.readouterr().out
    assert "no cordis.patch.yml" in output
    assert "not added to an agent preset" in output
    assert "placed the bundle inside" not in output
    assert not (manifest.parent / "cordis.patch.yml").exists()


def test_failed_plugin_add_rolls_back_a_new_bundle(tmp_path, capsys):
    home = tmp_path / "dsh"
    failing = [sys.executable, "-c",
               "import sys; sys.stderr.write('add failed\\n'); sys.exit(1)"]

    assert dsh.install(python=sys.executable, home_dir=home,
                       name="desktop", cli=failing) == 1
    assert not (home / "sutra-host").exists()
    assert list(home.glob("sutra-host.bak-*")) == []
    assert "dsh plugin add failed" in capsys.readouterr().err


def test_failed_plugin_add_restores_a_previous_bundle(tmp_path, capsys):
    home = tmp_path / "dsh"
    target = home / "sutra-host"
    target.mkdir(parents=True)
    for filename in dsh.BUNDLE_FILES:
        (target / filename).write_text("old bundle content\n", encoding="utf-8")
    (target / "keep.txt").write_text("user file\n", encoding="utf-8")
    failing = [sys.executable, "-c",
               "import sys; sys.stderr.write('add failed\\n'); sys.exit(1)"]

    assert dsh.install(python=sys.executable, home_dir=home,
                       name="desktop", cli=failing) == 1

    assert (target / "index.js").read_text(encoding="utf-8") == "old bundle content\n"
    assert (target / "cordis.patch.yml").read_text(encoding="utf-8") == "old bundle content\n"
    assert (target / "keep.txt").read_text(encoding="utf-8") == "user file\n"
    assert list(home.glob("sutra-host.bak-*")) == []


def test_failed_plugin_add_keeps_an_unchanged_existing_bundle(tmp_path, fake_cli, capsys):
    home = tmp_path / "dsh"
    cli, _ = fake_cli
    assert dsh.install(python=sys.executable, home_dir=home,
                       name="desktop", cli=cli) == 0
    before = {path.name: path.read_bytes()
              for path in (home / "sutra-host").iterdir()}
    failing = [sys.executable, "-c",
               "import sys; sys.stderr.write('add failed\\n'); sys.exit(1)"]

    assert dsh.install(python=sys.executable, home_dir=home,
                       name="desktop", cli=failing) == 1

    assert (home / "sutra-host").is_dir()
    after = {path.name: path.read_bytes()
             for path in (home / "sutra-host").iterdir()}
    assert after == before
    assert "dsh plugin add failed" in capsys.readouterr().err


def _copy_bundle(home):
    target = home / "sutra-host"
    target.mkdir(parents=True, exist_ok=True)
    for filename in dsh.BUNDLE_FILES:
        (target / filename).write_text("placeholder\n", encoding="utf-8")
    return target


def _headless_profile(home, name="sutra-qa"):
    profile = home / "profiles" / name
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "package.json").write_text(json.dumps({
        "name": f"dsh-profile-{name}",
        "private": True,
        "dependencies": {dsh.BUNDLE_NAME: f"link:{home / 'sutra-host'}"},
        "dsh": {"profile": {"bundles": [
            "@deepseek-ai/dsh-base",
            "@deepseek-ai/dsh-headless",
            dsh.BUNDLE_NAME,
        ]}},
    }, indent=2) + "\n", encoding="utf-8")
    (profile / "cordis.patch.yml").write_text(
        "# QA profile patch layer\n- id: llm-pi-ai\n  config: {}\n",
        encoding="utf-8")
    return profile


def _save_stats(home, saved_bytes=43719):
    log = home / "sutra" / "stats.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(
        json.dumps({"at": "2026-11-23T09:40:00+0900", "saved_bytes": saved_bytes}) + "\n",
        encoding="utf-8")


def test_home_honors_dsh_home_tilde_trailing_slash_and_fallback(
        tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("DSH_HOME", str(tmp_path / "custom") + "/")
    assert dsh.home() == tmp_path / "custom"
    assert dsh.bundle_dir() == tmp_path / "custom" / "sutra-host"

    monkeypatch.setenv("DSH_HOME", "~/alt-dsh/")
    assert dsh.home() == tmp_path / "home" / "alt-dsh"

    monkeypatch.setenv("DSH_HOME", "")
    assert dsh.home() == tmp_path / "home" / ".dsh"
    monkeypatch.delenv("DSH_HOME", raising=False)
    assert dsh.home() == tmp_path / "home" / ".dsh"


def test_last_saves_reads_stats_from_dsh_home(tmp_path, monkeypatch):
    monkeypatch.setenv("DSH_HOME", str(tmp_path / "custom-dsh"))
    _save_stats(tmp_path / "custom-dsh", 1234)
    saves = dsh.last_saves()
    assert saves["rewrites"] == 1
    assert saves["saved_bytes"] == 1234


def test_profile_presets_distinguishes_headless_preset_and_web_profiles(tmp_path):
    home = tmp_path / "dsh"
    _headless_profile(home, "sutra-qa")
    assert dsh.profile_presets("sutra-qa", home) == "none"

    web = home / "profiles" / "web"
    web.mkdir(parents=True)
    (web / "package.json").write_text(json.dumps({
        "dsh": {"profile": {"bundles": [
            "@deepseek-ai/dsh-base", "@deepseek-ai/dsh-web-app"]}}
    }), encoding="utf-8")
    (web / "cordis.patch.yml").write_text("[]\n", encoding="utf-8")
    assert dsh.profile_presets("web", home) == "declared"

    preset = home / "profiles" / "desktop"
    preset.mkdir(parents=True)
    (preset / "cordis.patch.yml").write_text(
        "- id: preset-custom\n  plugins: []\n", encoding="utf-8")
    assert dsh.profile_presets("desktop", home) == "declared"

    assert dsh.profile_presets("absent", home) == "unknown"


def test_bundle_preset_detection_rejects_path_escape_and_accepts_registry(tmp_path):
    home = tmp_path / "dsh"
    profile = home / "profiles" / "custom"
    profile.mkdir(parents=True)
    (profile / "cordis.patch.yml").write_text("[]\n", encoding="utf-8")
    (profile / "package.json").write_text(json.dumps({
        "dsh": {"profile": {"bundles": ["@deepseek-ai/dsh-base", "evil-bundle"]}}
    }), encoding="utf-8")
    outside = home / "outside.yml"
    outside.write_text("- id: preset-escape\n  plugins: []\n", encoding="utf-8")
    bundle = profile / "node_modules" / "evil-bundle"
    bundle.mkdir(parents=True)
    (bundle / "package.json").write_text(json.dumps({
        "dsh": {"bundle": {"patch": "../../../../outside.yml"}}
    }), encoding="utf-8")
    assert dsh.profile_presets("custom", home) == "none"

    (profile / "package.json").write_text(json.dumps({
        "dsh": {"profile": {"bundles": ["@deepseek-ai/dsh-base", "preset-bundle"]}}
    }), encoding="utf-8")
    preset_bundle = profile / "node_modules" / "preset-bundle"
    preset_bundle.mkdir(parents=True)
    (preset_bundle / "package.json").write_text(json.dumps({
        "dsh": {"bundle": {"patch": "./custom-patch.yml"}}
    }), encoding="utf-8")
    (preset_bundle / "custom-patch.yml").write_text(
        "- id: agent-preset-registry\n", encoding="utf-8")
    assert dsh.profile_presets("custom", home) == "declared"


def test_bundle_metadata_rejects_windows_paths_and_null_bytes(tmp_path):
    for bundle in ("..\\..\\evil", "C:evil", "\\evil", "/evil",
                   "bad\x00name", "..", ".", ""):
        assert dsh._bundle_dir(tmp_path, bundle) is None, bundle
    assert dsh._safe_relative(tmp_path, "bad\x00name") is None
    assert dsh._bundle_dir(tmp_path, "@scope/pkg") == (
        tmp_path / "node_modules" / "@scope" / "pkg")

    home = tmp_path / "dsh"
    profile = home / "profiles" / "custom"
    preset_bundle = profile / "node_modules" / "evil-bundle"
    preset_bundle.mkdir(parents=True)
    (profile / "cordis.patch.yml").write_text("[]\n", encoding="utf-8")
    (profile / "package.json").write_text(json.dumps({
        "dsh": {"profile": {"bundles": ["evil-bundle"]}}
    }), encoding="utf-8")
    (preset_bundle / "package.json").write_text(json.dumps({
        "dsh": {"bundle": {"patch": "bad\u0000path.yml"}}
    }), encoding="utf-8")
    assert dsh.profile_presets("custom", home) == "none"


def test_doctor_reports_unknown_for_a_profile_without_bundle_metadata(
        tmp_path, monkeypatch, capsys, fake_cli):
    home = tmp_path / "dsh"
    _copy_bundle(home)
    profile = home / "profiles" / "sutra-qa"
    profile.mkdir(parents=True)
    (profile / "package.json").write_text(json.dumps({
        "dependencies": {dsh.BUNDLE_NAME: f"link:{home / 'sutra-host'}"}
    }), encoding="utf-8")
    (profile / "cordis.patch.yml").write_text("[]\n", encoding="utf-8")
    _save_stats(home)
    monkeypatch.setattr(dsh, "binary", lambda: "/usr/bin/dsh")

    report = dsh.doctor(home_dir=home, name="sutra-qa")
    assert report["presets"] == "unknown"
    assert report["preset"] == "unknown"
    assert report["status"] == "partial"
    assert any("could not determine whether the profile uses agent presets" in problem
               for problem in report["problems"])
    assert "preset=unknown" in dsh.format_doctor(report)

    cli, _ = fake_cli
    assert dsh.install(python=sys.executable, home_dir=home,
                       name="sutra-qa", cli=cli) == 0
    captured = capsys.readouterr()
    assert "could not determine whether" in captured.out + captured.err


def test_doctor_accepts_a_headless_profile_with_saved_stats(tmp_path, monkeypatch):
    home = tmp_path / "dsh"
    _copy_bundle(home)
    _headless_profile(home)
    _save_stats(home)
    monkeypatch.setattr(dsh, "binary", lambda: "/usr/bin/dsh")

    report = dsh.doctor(home_dir=home, name="sutra-qa")
    assert report["preset"] == "profile-level"
    assert report["presets"] == "none"
    assert report["stage"] == "saved"
    assert report["status"] == "pass"
    assert report["problems"] == []
    line = dsh.format_doctor(report)
    assert "preset=profile-level" in line
    assert "stage=saved" in line

    (home / "sutra" / "stats.jsonl").write_text("", encoding="utf-8")
    idle = dsh.doctor(home_dir=home, name="sutra-qa")
    assert idle["preset"] == "profile-level"
    assert idle["status"] == "partial"
    assert any("no tool result has been trimmed" in problem
               for problem in idle["problems"])
    assert not any("no agent preset composes" in problem
                   for problem in idle["problems"])


def test_doctor_still_requires_a_preset_entry_for_preset_profiles(
        tmp_path, monkeypatch):
    home = tmp_path / "dsh"
    _copy_bundle(home)
    patch = _profile_with_preset(tmp_path)
    manifest = home / "profiles" / "desktop" / "package.json"
    manifest.write_text(json.dumps({
        "dependencies": {dsh.BUNDLE_NAME: f"link:{home / 'sutra-host'}"},
        "dsh": {"profile": {"bundles": [
            "@deepseek-ai/dsh-base", "@deepseek-ai/dsh-web-app", dsh.BUNDLE_NAME]}},
    }), encoding="utf-8")
    _save_stats(home)
    monkeypatch.setattr(dsh, "binary", lambda: "/usr/bin/dsh")

    missing = dsh.doctor(home_dir=home, name="desktop")
    assert missing["preset"] == "missing"
    assert missing["status"] == "partial"
    assert any("no agent preset composes dsh-sutra-host" in problem
               for problem in missing["problems"])
    assert "preset=missing" in dsh.format_doctor(missing)

    assert dsh.wire_preset(sys.executable, "/opt/lib", name="desktop",
                           home_dir=home) == "wired"
    wired = dsh.doctor(home_dir=home, name="desktop")
    assert wired["preset"] == "wired"
    assert wired["status"] == "pass"
    assert patch.read_text(encoding="utf-8").count(f"- id: {dsh.BUNDLE_NAME}") == 1


def test_install_accepts_headless_profile_level_wiring_without_preset_warning(
        tmp_path, fake_cli, capsys):
    home = tmp_path / "dsh"
    cli, _ = fake_cli
    _headless_profile(home)
    patch = home / "profiles" / "sutra-qa" / "cordis.patch.yml"
    before = patch.read_text(encoding="utf-8")

    assert dsh.install(python=sys.executable, home_dir=home,
                       name="sutra-qa", cli=cli) == 0

    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert "attached at profile level" in output
    assert "add the bundle to a preset by hand" not in output
    assert "the profile declares no agent preset;" not in output
    assert patch.read_text(encoding="utf-8") == before


def test_install_warns_when_a_preset_profile_has_no_editable_preset(
        tmp_path, fake_cli, capsys):
    home = tmp_path / "dsh"
    cli, _ = fake_cli
    profile = home / "profiles" / "web"
    profile.mkdir(parents=True)
    (profile / "package.json").write_text(json.dumps({
        "dsh": {"profile": {"bundles": [
            "@deepseek-ai/dsh-base", "@deepseek-ai/dsh-web-app"]}}
    }), encoding="utf-8")
    (profile / "cordis.patch.yml").write_text("[]\n", encoding="utf-8")

    assert dsh.install(python=sys.executable, home_dir=home,
                       name="web", cli=cli) == 0

    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert "declares agent presets" in output
    assert "add the bundle to a preset by hand" in output


def test_profile_level_preset_counts_as_configured_and_summary(tmp_path, monkeypatch,
                                                               capsys):
    from conftest import plugin_module
    cli = plugin_module("cli")
    assert cli._row_configured({
        "client": "dsh", "status": "partial", "attached": True,
        "preset": "profile-level",
    }) is True
    assert cli._row_configured({
        "client": "dsh", "status": "partial", "attached": True,
        "preset": "missing",
    }) is False
    monkeypatch.setattr(cli, "_rows", lambda *_a, **_k: [{
        "client": "dsh", "status": "partial", "files": list(dsh.BUNDLE_FILES),
        "attached": True, "preset": "profile-level",
    }])
    cli._install_summary(["dsh"], {"dsh": 0}, False)
    output = capsys.readouterr().out
    assert "dsh=installed, restart needed" in output
    assert "preset not wired" not in output
