"""Install the automatic DeepSeek Harness adapter.

DeepSeek Harness has no console script and no settings file a third party may
edit: a host capability arrives as a *bundle* — a package directory with a
``dsh.bundle.patch`` entry — and the supported way to attach it is
``dsh plugin --profile <name> add <directory>``. This adapter therefore copies
one small JavaScript bundle to ``<DSH_HOME>/sutra-host`` and asks the harness
to add it, which is the same path a user follows by hand.

The bundle wires every stage this harness exposes:

* ``tools/post-execute`` trims an oversized tool result before the model reads
  it, through ``python -m sutra process-result`` or the optional native binding
  for eligible results;
* ``mcpManager.register`` exposes the recovery server, so the id the marker
  quotes can be exchanged for the exact bytes the store kept.

The request stage is deliberately absent: the harness hands plugins a model
route (``agent/request``) rather than the outbound message array, and inventing
one would be a claim the host does not support.
"""

from __future__ import annotations

import json
import logging
import os
import pathlib
import shutil
import subprocess
import sys
import time

try:
    from .ui import print_error, print_info, print_success, print_warning
except ImportError:  # allow `python -c "import dsh"` run from the package directory
    def print_error(message, /, *, tty=None):
        print(message, file=sys.stderr)

    def print_warning(message, /, *, tty=None):
        print(message)

    def print_info(message, /, *, tty=None):
        print(message)

    def print_success(message, /, *, tty=None):
        print(message)

LOGGER = logging.getLogger(__name__)
BUNDLE_NAME = "dsh-sutra-host"
BUNDLE_FILES = ("package.json", "cordis.patch.yml", "index.js")
# The released templates are flat package data, beside the JS adapters.
TEMPLATES = {
    "package.json": "dsh_host_package.json",
    "cordis.patch.yml": "dsh_host_cordis.patch.yml",
    "index.js": "dsh_host_index.js",
}


def home(explicit: str | pathlib.Path | None = None) -> pathlib.Path:
    """Where the harness keeps its profiles and plugin packages."""
    raw = explicit or os.environ.get("DSH_HOME")
    text = str(raw).strip() if raw is not None else ""
    return pathlib.Path(text or "~/.dsh").expanduser()


def bundle_dir(explicit: str | pathlib.Path | None = None) -> pathlib.Path:
    return home(explicit) / "sutra-host"


def profile(explicit: str | None = None) -> str:
    return explicit or os.environ.get("DSH_PROFILE") or "desktop"


def binary() -> str | None:
    return shutil.which("dsh")


def configured(config_home: str | pathlib.Path | None = None, name: str | None = None) -> bool:
    """True when the bundle is copied and the profile already lists it."""
    manifest = home(config_home) / "profiles" / profile(name) / "package.json"
    if not manifest.is_file():
        return False
    try:
        package = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    dependencies = package.get("dependencies") or {}
    return BUNDLE_NAME in dependencies


def template(filename: str) -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parent / TEMPLATES[filename]


def _patch_text(python: str, python_path: str) -> str:
    return (
        "# Added by `sutra install --client dsh`: one bundle, every stage this\n"
        "# harness exposes. Remove the bundle to withdraw it.\n"
        "- insert:\n"
        f"    - id: {BUNDLE_NAME}\n"
        f"      name: {BUNDLE_NAME}\n"
        "      config:\n"
        f"        python: {python}\n"
        f"        pythonPath: {python_path}\n"
    )


PRESET_BEGIN = "# sutra: begin preset entry"
PRESET_END = "# sutra: end preset entry"


def profile_dir(name: str | None = None,
                home_dir: str | pathlib.Path | None = None) -> pathlib.Path:
    return home(home_dir) / "profiles" / profile(name)


def profile_patch(name: str | None = None, home_dir: str | pathlib.Path | None = None) -> pathlib.Path:
    """The patch file that composes one profile's presets and plugin entries."""
    return profile_dir(name, home_dir) / "cordis.patch.yml"


def profile_manifest(name: str | None = None,
                     home_dir: str | pathlib.Path | None = None) -> pathlib.Path:
    return profile_dir(name, home_dir) / "package.json"


_PRESET_MARKERS = ("- id: preset-", "- id: agent-preset-registry")
PRESET_BUNDLES = ("@deepseek-ai/dsh-web-app",)


def _safe_relative(base: pathlib.Path, relative: str) -> pathlib.Path | None:
    """Join a package-relative path only when it stays inside ``base``."""
    if not isinstance(relative, str) or not relative.strip():
        return None
    if "\x00" in relative:
        return None
    posix = pathlib.PurePosixPath(relative.replace("\\", "/"))
    windows = pathlib.PureWindowsPath(relative)
    if (posix.is_absolute() or windows.is_absolute() or windows.drive
            or any(part in ("", ".", "..") for part in posix.parts)):
        return None
    return base / relative


def _bundle_dir(directory: pathlib.Path, bundle: str) -> pathlib.Path | None:
    """The installed bundle directory, only when ``bundle`` stays under node_modules."""
    if not isinstance(bundle, str):
        return None
    posix = pathlib.PurePosixPath(bundle.replace("\\", "/"))
    if (not posix.parts or posix.is_absolute()
            or any(part in ("", ".", "..") for part in posix.parts)):
        return None
    return _safe_relative(directory / "node_modules", bundle)


def _bundle_declares_presets(directory: pathlib.Path, bundle: str) -> bool:
    """True when an installed bundle's patch declares an agent preset."""
    base = _bundle_dir(directory, bundle)
    if base is None:
        return False
    patch = base / "cordis.patch.yml"
    try:
        package = json.loads((base / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        package = None
    if isinstance(package, dict):
        dsh_meta = package.get("dsh")
        bundle_meta = dsh_meta.get("bundle") if isinstance(dsh_meta, dict) else None
        relative = bundle_meta.get("patch") if isinstance(bundle_meta, dict) else None
        if isinstance(relative, str):
            safe = _safe_relative(base, relative)
            if safe is not None:
                patch = safe
    try:
        text = patch.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return any(line.lstrip().startswith(_PRESET_MARKERS) for line in text.splitlines())


def profile_presets(name: str | None = None,
                    home_dir: str | pathlib.Path | None = None) -> str:
    """Whether this profile uses agent presets: 'declared', 'none', or 'unknown'."""
    directory = profile_dir(name, home_dir)
    for filename in ("cordis.patch.yml", "cordis.yml"):
        try:
            text = (directory / filename).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if any(line.lstrip().startswith(_PRESET_MARKERS) for line in text.splitlines()):
            return "declared"
    try:
        package = json.loads(profile_manifest(name, home_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unknown"
    if not isinstance(package, dict):
        return "unknown"
    dsh_meta = package.get("dsh")
    profile_meta = dsh_meta.get("profile") if isinstance(dsh_meta, dict) else None
    bundles = profile_meta.get("bundles") if isinstance(profile_meta, dict) else None
    if not isinstance(bundles, list):
        return "unknown"
    for bundle in bundles:
        if not isinstance(bundle, str) or not bundle:
            continue
        if bundle in PRESET_BUNDLES or _bundle_declares_presets(directory, bundle):
            return "declared"
    return "none"


def _bundle_in_patch(name: str | None = None,
                     home_dir: str | pathlib.Path | None = None) -> bool:
    path = profile_patch(name, home_dir)
    try:
        return path.is_file() and BUNDLE_NAME in path.read_text(encoding="utf-8")
    except OSError:
        return False


def _backup_file(path: pathlib.Path) -> pathlib.Path:
    stamp = time.strftime("%Y%m%dT%H%M%S")
    backup = path.with_name(path.name + ".bak-" + stamp)
    suffix = 1
    while backup.exists():
        suffix += 1
        backup = path.with_name(f"{path.name}.bak-{stamp}-{suffix}")
    shutil.copy2(path, backup)
    return backup


def _write_with_backup(path: pathlib.Path, text: str) -> pathlib.Path:
    """Back up ``path`` beside itself, then replace it atomically."""
    backup = _backup_file(path)
    temporary = path.with_name(path.name + ".sutra-tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        shutil.copymode(path, temporary)
        os.replace(temporary, path)
    except BaseException:
        try:
            temporary.unlink()
        except OSError as exc:
            LOGGER.debug("sutra: could not remove temporary file %s: %s",
                         temporary, exc)
        raise
    return backup


def _backup_bundle(target: pathlib.Path) -> pathlib.Path:
    stamp = time.strftime("%Y%m%dT%H%M%S")
    backup = target.parent / f"{target.name}.bak-{stamp}"
    suffix = 1
    while backup.exists():
        suffix += 1
        backup = target.parent / f"{target.name}.bak-{stamp}-{suffix}"
    shutil.copytree(target, backup)
    return backup


def _dependency_present(name: str | None = None,
                        home_dir: str | pathlib.Path | None = None) -> bool:
    manifest = profile_manifest(name, home_dir)
    if not manifest.is_file():
        return False
    try:
        package = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    dependencies = package.get("dependencies") if isinstance(package, dict) else None
    return isinstance(dependencies, dict) and BUNDLE_NAME in dependencies


def _remove_dependency(name: str | None = None,
                       home_dir: str | pathlib.Path | None = None) -> bool:
    """Remove only SUTRA's own profile dependency, preserving the rest."""
    manifest = profile_manifest(name, home_dir)
    if not manifest.is_file():
        return False
    try:
        package = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{manifest} is not valid JSON: {exc}") from None
    if not isinstance(package, dict):
        raise ValueError(f"{manifest} is not a JSON object")
    dependencies = package.get("dependencies")
    if not isinstance(dependencies, dict) or BUNDLE_NAME not in dependencies:
        return False
    del dependencies[BUNDLE_NAME]
    _write_with_backup(
        manifest, json.dumps(package, indent=2, ensure_ascii=False) + "\n")
    return True


def _preset_block(python: str, python_path: str, indent: str) -> list[str]:
    pad = indent
    return [
        f"{pad}{PRESET_BEGIN}",
        f"{pad}- id: {BUNDLE_NAME}",
        f"{pad}  name: {BUNDLE_NAME}",
        f"{pad}  config:",
        f"{pad}    python: {python}",
        f"{pad}    pythonPath: {python_path}",
        f"{pad}{PRESET_END}",
    ]


def _preset_plugins(lines: list[str]) -> tuple[int, str] | None:
    """The line index and child indent of the first preset's ``plugins:`` list."""
    for index, line in enumerate(lines):
        if line.lstrip().startswith("- id: preset-"):
            break
    else:
        return None
    for position in range(index, len(lines)):
        stripped = lines[position].strip()
        if stripped == "plugins:":
            return position, " " * (len(lines[position]) - len(lines[position].lstrip()) + 2)
        if position + 1 < len(lines) and lines[position + 1].lstrip().startswith("- id: ") is False:
            continue
    return None


def wire_preset(python: str, python_path: str, *, name: str | None = None,
                home_dir: str | pathlib.Path | None = None) -> str:
    """Put the bundle inside the profile's agent preset, idempotently.

    A profile-level entry loads beside the presets, and the harness scopes
    ``tools/post-execute`` to the calling agent's own scope chain, so only an
    entry composed *inside* the preset ever sees a model tool call.
    """
    path = profile_patch(name, home_dir)
    if not path.is_file():
        return "no-file"
    text = path.read_text(encoding="utf-8")
    if BUNDLE_NAME in text:
        return "present"
    lines = text.splitlines()
    located = _preset_plugins(lines)
    if located is None:
        return "no-preset"
    position, indent = located
    block = _preset_block(python, python_path, indent)
    lines[position + 1:position + 1] = block
    _write_with_backup(path, "\n".join(lines) + "\n")
    return "wired"


def unwire_preset(*, name: str | None = None, home_dir: str | pathlib.Path | None = None) -> bool:
    path = profile_patch(name, home_dir)
    if not path.is_file():
        return False
    lines = path.read_text(encoding="utf-8").splitlines()
    try:
        start = next(index for index, line in enumerate(lines) if line.strip() == PRESET_BEGIN)
        end = next(index for index, line in enumerate(lines) if line.strip() == PRESET_END)
    except StopIteration:
        return False
    del lines[start:end + 1]
    _write_with_backup(path, "\n".join(lines) + "\n")
    return True


def _rollback_bundle(target: pathlib.Path, *, created: bool,
                     backup: pathlib.Path | None) -> bool:
    try:
        if created:
            if target.exists():
                shutil.rmtree(target)
        elif backup is not None:
            if target.exists():
                shutil.rmtree(target)
            os.replace(backup, target)
        return True
    except OSError as exc:
        print_warning(f"sutra: could not roll back the bundle at {target}: {exc}; "
                      "remove it or re-run `sutra install --client dsh`")
        return False


def install(*, dry_run: bool = False, python: str | None = None,
            python_path: str | None = None, name: str | None = None,
            home_dir: str | pathlib.Path | None = None,
            cli: list[str] | None = None) -> int:
    interpreter = python or sys.executable or "python3"
    # The seam must import the same tree this installer runs from: a source
    # checkout is not on the interpreter's path, and a stale `sutra` found there
    # would answer "unknown command" for every call and silently do nothing.
    default_path = os.environ.get("SUTRA_PYTHONPATH") or str(pathlib.Path(__file__).resolve().parent.parent)
    path = python_path if python_path is not None else default_path
    target = bundle_dir(home_dir)
    sources = {filename: template(filename) for filename in BUNDLE_FILES}
    missing = [str(path) for path in sources.values() if not path.is_file()]
    if missing:
        print_error(f"the DeepSeek Harness bundle template is missing: {', '.join(missing)}")
        return 1
    if shutil.which(interpreter) is None and not pathlib.Path(interpreter).exists():
        print_error(f"{interpreter} is not runnable; pass --python with an interpreter that can import sutra")
        return 1
    prefix = list(cli) if cli is not None else ([found] if (found := binary()) else [])
    if not prefix and not dry_run:
        print_error("dsh is not on PATH; install DeepSeek Harness first, or pass --dry-run to inspect the bundle")
        return 1
    if dry_run:
        print_warning(f"dry run, would write {target} and run `dsh plugin --profile {profile(name)} add {target}`")
        return 0
    desired = {
        filename: (_patch_text(interpreter, path) if filename == "cordis.patch.yml"
                   else sources[filename].read_text(encoding="utf-8"))
        for filename in BUNDLE_FILES
    }
    native = pathlib.Path(__file__).resolve().parent / "rust" / "sutra-node" / "sutra_node.node"
    copy_native = os.environ.get("SUTRA_NODE_NATIVE") == "1" and native.is_file()
    changed = [
        filename for filename in BUNDLE_FILES
        if not (target / filename).is_file()
        or (target / filename).read_text(encoding="utf-8") != desired[filename]
    ]
    if copy_native and (
            not (target / native.name).is_file()
            or (target / native.name).read_bytes() != native.read_bytes()):
        changed.append(native.name)
    created = not target.exists()
    had_dependency = _dependency_present(name, home_dir)
    backup = _backup_bundle(target) if not created and changed else None
    target.mkdir(parents=True, exist_ok=True)
    for filename in BUNDLE_FILES:
        (target / filename).write_text(desired[filename], encoding="utf-8")
    if copy_native:
        shutil.copyfile(native, target / native.name)
    print_success(f"sutra: wrote the host bundle at {target}")
    if backup is not None:
        print_info(f"sutra: backup at {backup}")
    command = [*prefix, "plugin", "--profile", profile(name), "add", str(target)]
    failed_detail = ""
    try:
        finished = subprocess.run(command, capture_output=True, text=True, timeout=600)
        failed_detail = "" if finished.returncode == 0 else (
            f"dsh plugin add failed ({finished.returncode}): "
            + ' '.join((finished.stderr or finished.stdout or "").strip().splitlines()[-1:]))
    except (OSError, subprocess.SubprocessError) as exc:
        failed_detail = f"dsh plugin add failed: {exc}"
    if failed_detail:
        print_error(failed_detail)
        if created or backup is not None:
            _rollback_bundle(target, created=created, backup=backup)
        if not had_dependency and _dependency_present(name, home_dir):
            try:
                _remove_dependency(name, home_dir)
            except (OSError, ValueError) as exc:
                print_warning(f"sutra: could not remove {BUNDLE_NAME} from the profile "
                              f"after a failed add: {exc}")
        return 1
    print_success(f"sutra: attached the bundle to the {profile(name)} profile")
    try:
        wired = wire_preset(interpreter, path, name=name, home_dir=home_dir)
    except (OSError, ValueError) as exc:
        print_warning(f"sutra: could not edit {profile_patch(name, home_dir)}: {exc}; "
                      "add the bundle to a preset by hand")
        wired = "error"
    if wired == "wired":
        print_success("sutra: placed the bundle inside the profile's agent preset, where model tool calls reach it")
    elif wired == "present":
        print_info("sutra: the profile's agent preset already lists the bundle")
    elif wired == "no-preset":
        presets = profile_presets(name, home_dir)
        if presets == "none":
            print_info(f"sutra: the {profile(name)} profile declares no agent presets; "
                       "the bundle is attached at profile level")
        elif presets == "unknown":
            print_warning(f"sutra: could not determine whether the {profile(name)} profile uses "
                          "agent presets; the bundle is attached at profile level, and if this "
                          "profile uses presets add it to one by hand")
        else:
            print_warning(f"sutra: the {profile(name)} profile declares agent presets, but none "
                          "could be edited in its cordis.patch.yml; add the bundle to a preset by hand")
    elif wired == "no-file":
        if profile_presets(name, home_dir) == "none":
            print_info(f"sutra: the {profile(name)} profile declares no agent presets; "
                       "the bundle is attached at profile level")
        else:
            print_warning(f"sutra: the {profile(name)} profile has no cordis.patch.yml, so the "
                          "bundle was not added to an agent preset; model tool calls will not "
                          "reach it until you add it to a preset by hand")
    print_warning("Restart DeepSeek Harness once so the bundle loads; `sutra doctor` reports dsh after that")
    return 0


def uninstall(*, dry_run: bool = False, name: str | None = None,
              home_dir: str | pathlib.Path | None = None,
              cli: list[str] | None = None) -> int:
    target = bundle_dir(home_dir)
    manifest = profile_manifest(name, home_dir)
    patch = profile_patch(name, home_dir)
    prefix = list(cli) if cli is not None else ([found] if (found := binary()) else [])
    dependency_present = _dependency_present(name, home_dir)
    try:
        preset_present = patch.is_file() and PRESET_BEGIN in patch.read_text(encoding="utf-8")
    except OSError:
        preset_present = False
    owned = target.exists() or dependency_present or preset_present
    if not owned:
        print_info("sutra: no DeepSeek Harness integration found; nothing to uninstall")
        return 0
    if dry_run:
        actions = []
        if prefix:
            actions.append(f"run `dsh plugin --profile {profile(name)} remove {BUNDLE_NAME}`")
        if target.exists():
            actions.append(f"delete {target}")
        if dependency_present:
            actions.append(f"remove {BUNDLE_NAME} from {manifest}")
        if preset_present:
            actions.append("remove the preset entry from the profile's cordis.patch.yml")
        print_warning("dry run, would " + " and ".join(actions))
        return 0
    if prefix:
        try:
            finished = subprocess.run(
                [*prefix, "plugin", "--profile", profile(name), "remove", BUNDLE_NAME],
                capture_output=True, text=True, timeout=600,
            )
            if finished.returncode != 0:
                detail = (finished.stderr or finished.stdout or "").strip().splitlines()[-1:]
                print_warning("sutra: dsh plugin remove did not complete"
                              + (f": {' '.join(detail)}" if detail else "")
                              + "; cleaning SUTRA-owned entries directly")
        except (OSError, subprocess.SubprocessError) as exc:
            print_warning(f"sutra: dsh plugin remove did not complete: {exc}; "
                          "cleaning SUTRA-owned entries directly")
    else:
        print_info("sutra: dsh is not installed; removing SUTRA-owned entries directly")
    errors = 0
    try:
        if _remove_dependency(name, home_dir):
            print_success(f"sutra: removed {BUNDLE_NAME} from the {profile(name)} profile")
    except (OSError, ValueError) as exc:
        print_error(f"sutra: could not update {manifest}: {exc}; remove {BUNDLE_NAME} "
                    "from its dependencies by hand")
        errors += 1
    if target.exists():
        try:
            shutil.rmtree(target)
            print_success(f"sutra: removed the DeepSeek Harness bundle at {target}")
        except OSError as exc:
            print_error(f"sutra: could not remove {target}: {exc}; delete it by hand")
            errors += 1
    try:
        if unwire_preset(name=name, home_dir=home_dir):
            print_success("sutra: removed the bundle from the profile's agent preset")
    except OSError as exc:
        print_error(f"sutra: could not edit {patch}: {exc}; remove the sutra preset "
                    "block by hand")
        errors += 1
    return 1 if errors else 0


def last_saves(home_dir: str | pathlib.Path | None = None, *, limit: int = 20_000) -> dict:
    """What the seam has actually saved in this harness, from its own log.

    A bundle can be attached, report a healthy doctor line, and still never
    reach a model tool call — that is exactly how the preset defect hid. The
    stats log is the only evidence that the stage ran, so the doctor reports it
    instead of implying it.
    """
    path = home(home_dir) / "sutra" / "stats.jsonl"
    if not path.is_file():
        return {"rewrites": 0, "saved_bytes": 0, "last_at": ""}
    rewrites = 0
    saved = 0
    last = ""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for index, line in enumerate(handle):
                if index >= limit:
                    break
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(record, dict):
                    continue
                trimmed = int(record.get("saved_bytes") or 0)
                if trimmed <= 0:
                    continue
                rewrites += 1
                saved += trimmed
                last = str(record.get("at") or "")[:40] or last
    except OSError:
        return {"rewrites": 0, "saved_bytes": 0, "last_at": ""}
    return {"rewrites": rewrites, "saved_bytes": saved, "last_at": last}


def format_doctor(report: dict) -> str:
    """One line naming what the harness has actually done, not only what is wired."""
    if "error" in report:
        return f"dsh: error: {report['error']}"
    parts = [
        "dsh:",
        f"status={report.get('status', 'fail')}",
        f"profile={report.get('profile', '?')}",
        f"copy={report.get('copy', 'stale')}",
        f"attached={'yes' if report.get('attached') else 'no'}",
        f"preset={report.get('preset', 'missing')}",
    ]
    if report.get("stage") == "saved":
        parts.append(f"stage=saved rewrites={report.get('rewrites', 0)}")
        parts.append(f"saved={_megabytes(report.get('saved_bytes') or 0)}")
        parts.append(f"last={report.get('last_saved') or 'unknown'}")
    else:
        parts.append("stage=never")
    line = " ".join(parts)
    problems = report.get("problems") or []
    if problems:
        line += " · " + "; ".join(problems[:3])
    return line


def _megabytes(count: int) -> str:
    """A byte count a human can compare at a glance."""
    size = float(count)
    for unit in ("B", "KB", "MB"):
        if size < 1024 or unit == "MB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} MB"


def doctor(*, name: str | None = None, home_dir: str | pathlib.Path | None = None) -> dict:
    target = bundle_dir(home_dir)
    files = [filename for filename in BUNDLE_FILES if (target / filename).is_file()]
    attached = configured(home_dir, name)
    presets = profile_presets(name, home_dir)
    if _bundle_in_patch(name, home_dir):
        in_preset = "wired"
    elif presets == "none":
        in_preset = "profile-level" if attached else "not-required"
    elif presets == "unknown":
        in_preset = "unknown"
    else:
        in_preset = "missing"
    cli = binary()
    saves = last_saves(home_dir)
    problems = []
    if not files:
        problems.append("the host bundle is not copied")
    if not attached:
        problems.append("the profile does not list dsh-sutra-host")
    if in_preset == "missing":
        problems.append("no agent preset composes dsh-sutra-host, so model tool calls never reach it")
    elif in_preset == "unknown":
        problems.append("could not determine whether the profile uses agent presets; inspect its package.json and cordis.patch.yml")
    if not saves["rewrites"]:
        problems.append("no tool result has been trimmed in this harness yet")
    if cli is None:
        problems.append("dsh is not on PATH")
    status = "pass" if not problems else ("partial" if files else "fail")
    return {
        "status": status,
        "bundle": str(target),
        "files": files,
        "profile": profile(name),
        "attached": attached,
        "preset": in_preset,
        "presets": presets,
        "binary": cli or "",
        "problems": problems,
        "copy": "current" if len(files) == len(BUNDLE_FILES) else "stale",
        "stage": "saved" if saves["rewrites"] else "never",
        "rewrites": saves["rewrites"],
        "saved_bytes": saves["saved_bytes"],
        "last_saved": saves["last_at"],
    }
