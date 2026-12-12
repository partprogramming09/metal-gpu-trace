"""The project file: a metal-gpu-trace.json in a repository names the project and the folder its recordings go to.

The folder is checked before use, because KEEP_RUNS removes the older .json files in it: only a folder that does not
exist, is empty or carries RUNS_MARK (left there when the server adopts it, holding the project's name) is accepted,
and a mark with another project's name refuses it."""
import json
import os
import pathlib
import re

from metal_gpu_trace import config, paths

FILE_NAME = "metal-gpu-trace.json"
RUNS_MARK = ".metal-gpu-trace-runs"
FORMATS = ("metal-gpu-trace",)
KEYS = ("name", "runs", "baseline", "format", "sources")
MAX_SOURCES = 8
# files a desktop leaves in a folder on its own: a folder holding only these counts as empty
LITTER = {".DS_Store", "desktop.ini", "Thumbs.db"}


def unique_keys(pairs):
    """Builds a JSON object, refusing a key written twice: the second would silently win."""
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise paths.ToolError(f"{FILE_NAME}: \"{key[:40]}\" is written twice")
        seen[key] = value
    return seen


def load(path, home=None):
    """Reads the project file at `path` and returns {"name", "baseline", "format", "runs", "root", "sources"}, with
    "runs" and each entry of "sources" resolved and "root" the file's folder; raises ToolError naming the field when
    the file is wrong."""
    path = pathlib.Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)
    except json.JSONDecodeError as error:
        raise paths.ToolError(f"{FILE_NAME} is not valid JSON: {error.msg} at line {error.lineno}, column "
                              f"{error.colno}") from None
    except (OSError, ValueError, RecursionError) as error:  # UnicodeDecodeError, a NUL byte, a 5000-digit number
        raise paths.ToolError(f"{FILE_NAME} cannot be read as JSON ({type(error).__name__}); fix it or remove it") from None
    if not isinstance(data, dict):
        raise paths.ToolError(f"{FILE_NAME} must hold one JSON object with \"name\" and \"runs\"")
    unknown = sorted(set(data) - set(KEYS))
    if unknown:
        shown = ", ".join(repr(key[:40]) for key in unknown[:5])
        removed = "; `profile` was removed in 0.26.0, delete it" if "profile" in unknown[:5] else ""
        raise paths.ToolError(f"{FILE_NAME}: unknown key {shown}{removed}; the keys are {', '.join(KEYS)}")
    for key in ("name", "runs"):
        if key not in data:
            raise paths.ToolError(f"{FILE_NAME}: \"{key}\" is required")
    name = data["name"]
    baseline, fmt = data.get("baseline"), data.get("format", "metal-gpu-trace")
    if not isinstance(name, str) or not paths.name_ok(name):
        raise paths.ToolError(f"{FILE_NAME}: \"name\" holds only letters, digits, '.', '_' and '-'")
    if baseline is not None and (not isinstance(baseline, str) or not paths.name_ok(baseline)):
        raise paths.ToolError(f"{FILE_NAME}: \"baseline\" is a baseline name as perf_baseline saved it")
    if fmt not in FORMATS:
        raise paths.ToolError(f"{FILE_NAME}: \"format\" is one of {', '.join(FORMATS)}; other formats come with their reader")
    root = path.resolve().parent
    resolved_home = pathlib.Path(home) if home else pathlib.Path.home()
    return {"name": name, "baseline": baseline, "format": fmt,
            "runs": runs_folder(data["runs"], root, resolved_home, name),
            "root": root,
            "sources": parse_sources(data["sources"], root, resolved_home) if "sources" in data else {}}


def parse_sources(raw, root, home):
    """Validates the optional `sources` mapping {name: path} and resolves each path against `root` or `home`; a
    missing folder is allowed so a project file stays valid on machines without every extra checkout."""
    if not isinstance(raw, dict):
        raise paths.ToolError(f'{FILE_NAME}: "sources" must be a JSON object mapping repo names to paths')
    if len(raw) > MAX_SOURCES:
        raise paths.ToolError(f'{FILE_NAME}: "sources" takes at most {MAX_SOURCES} entries; remove extra ones')
    out = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not paths.name_ok(key):
            raise paths.ToolError(f'{FILE_NAME}: "sources" keys hold only letters, digits, ".", "_" and "-"')
        if not isinstance(value, str) or not value.strip():
            raise paths.ToolError(f'{FILE_NAME}: "sources" values must be non-empty paths relative to the project or ~/')
        if value.startswith("~"):
            if value != "~" and not value.startswith(("~/", "~\\")):
                raise paths.ToolError(f'{FILE_NAME}: "sources" paths may start with ~/ but not with ~name')
            written = home / value[2:].lstrip("/\\")
        # A drive letter is checked by hand so one project file is refused alike on POSIX and Windows.
        elif pathlib.Path(value).is_absolute() or value.startswith("\\") or re.match(r"[A-Za-z]:", value):
            raise paths.ToolError(f'{FILE_NAME}: "sources" paths must be relative to the project or start with ~/')
        else:
            written = root / value
        try:
            value.encode("utf-8")
            out[key] = written.resolve()
        except (OSError, RuntimeError, ValueError):
            raise paths.ToolError(f'{FILE_NAME}: "sources" entry "{key}" is not a valid path; use a plain relative or ~/ path') from None
    return out


def runs_folder(runs, root, home, name):
    """Returns the recordings folder `runs` (relative to `root`, or under `home` with ~) resolved, or raises
    ToolError when it is not a folder of the project called `name`."""
    if not isinstance(runs, str) or not runs.strip():
        raise paths.ToolError(f"{FILE_NAME}: \"runs\" is the folder of the project's recordings, such as \"perf-runs\"")
    try:
        runs.encode("utf-8")  # Windows takes a lone surrogate as a folder name; nothing downstream can write it back out
        return checked(runs, root, home, name)
    except (OSError, RuntimeError, ValueError):  # a link loop (RuntimeError before 3.13), a NUL byte, no permission
        raise paths.ToolError(f"{FILE_NAME}: \"runs\" cannot be used as a folder; name a plain folder") from None


def checked(runs, root, home, name):
    """runs_folder's checks; the filesystem errors they may raise are runs_folder's to translate."""
    if runs.startswith("~") and runs != "~" and runs[1] not in "/\\":
        raise paths.ToolError(f"{FILE_NAME}: \"runs\" may start with ~/ (the home folder) but not with ~name")
    written = home / runs[2:].lstrip("/\\") if runs.startswith("~") else root / runs
    folder, home = written.resolve(), home.resolve()
    if folder.is_symlink() or (not folder.exists() and broken_link(written)):
        raise paths.ToolError(f"{FILE_NAME}: \"runs\" is a broken or looping link; name a plain folder")
    if any(same(folder, other) for other in (root, home, pathlib.Path(folder.anchor), *root.parents)):
        raise paths.ToolError(f"{FILE_NAME}: \"runs\" must be a folder of its own, not the project's folder, one above it, "
                        "the home folder or the disk's root")
    if not folder.exists():
        return folder
    if not folder.is_dir():
        raise paths.ToolError(f"{FILE_NAME}: \"runs\" names a file; it must be a folder")
    for inside in (FILE_NAME, ".git"):
        if (folder / inside).exists():
            raise paths.ToolError(f"{FILE_NAME}: \"runs\" holds {inside}; give the recordings a folder of their own")
    entries = {p.name for p in folder.iterdir()} - LITTER
    marked = (folder / RUNS_MARK).is_file() and not (folder / RUNS_MARK).is_symlink()
    if entries and not (marked and RUNS_MARK in entries):
        raise paths.ToolError(f"{FILE_NAME}: \"runs\" names a folder that already holds other files; use a new or empty "
                        f"folder, or put an empty {RUNS_MARK} file in it if it holds only recordings")
    owner = mark_owner(folder) if marked else ""
    if owner is None:
        raise paths.ToolError(f"{FILE_NAME}: the {RUNS_MARK} file in \"runs\" cannot be read; fix or remove it")
    if owner and owner != name:
        whose = repr(owner) if paths.name_ok(owner) else "another project"
        raise paths.ToolError(f"{FILE_NAME}: \"runs\" belongs to {whose}; give this project a folder of its own, or edit "
                              f"or remove {RUNS_MARK} in it to hand the folder over")
    return folder


def mark_owner(folder):
    """Returns the project name the mark in `folder` holds, "" when there is no mark or it is empty (one written by
    hand) and None when it cannot be read. At most 200 bytes are read, and a link or a pipe is not followed."""
    try:
        fd = os.open(folder / RUNS_MARK, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return ""
    except OSError:
        return None
    try:
        raw = os.read(fd, 201)
    except OSError:
        return None
    finally:
        os.close(fd)
    return raw.decode("utf-8-sig", errors="replace").strip() if len(raw) <= 200 else raw[:200].decode("utf-8", errors="replace") + "…"


def same(a, b):
    """Whether paths `a` and `b` are the same folder, also on a disk that ignores case (APFS by default)."""
    try:
        return a == b or (a.exists() and b.exists() and os.path.samefile(a, b))
    except OSError:
        return False


def broken_link(path):
    """Whether `path`, or a folder on the way to it, is a link whose target does not exist."""
    for part in (path, *path.parents):
        if part.is_symlink() and not part.exists():
            return True
    return False


def find(start, environ):
    """Returns the project file that applies in `start`: the one METAL_TRACE_PROJECT names (a file, or a folder holding
    one), else the nearest one in `start` or a folder above it, below the home folder and the disk's root; None when
    there is none."""
    given = environ.get("METAL_TRACE_PROJECT")
    if given:
        given = pathlib.Path(given).expanduser()
        return given / FILE_NAME if given.is_dir() else given
    home = (pathlib.Path(environ["HOME"]) if environ.get("HOME") else pathlib.Path.home()).resolve()
    start = pathlib.Path(start).resolve()
    for folder in (start, *start.parents):
        # a file in the home folder, above it or at the disk's root would apply to every program
        if same(folder, home) or folder == pathlib.Path(folder.anchor):
            return None
        if (folder / FILE_NAME).is_file():
            return folder / FILE_NAME
    return None


def apply(start=None, environ=None):
    """Points config.OUT, config.READ[0] and config.BASELINES at the folder of the project file that applies in
    `start` (the working directory by default), and adopts that folder (creates it and leaves RUNS_MARK in it).
    Without a project file the settings stay as METAL_TRACE_OUT gives them; a wrong file is kept in
    config.PROJECT_ERROR for check() to report, so the server still starts and says what to fix."""
    environ = os.environ if environ is None else environ
    config.PROJECT, config.PROJECT_ERROR = None, None
    try:
        config.reload(environ)
    except (OSError, ValueError, RuntimeError) as error:
        config.PROJECT_ERROR = f"METAL_TRACE_OUT or METAL_TRACE_READ cannot be used as a folder ({type(error).__name__})"
        return
    try:
        path = find(pathlib.Path.cwd() if start is None else start, environ)
        if path is None:
            return
        found = load(path, home=environ.get("HOME"))
        adopt(found["runs"], found["name"])
    except (OSError, ValueError, RuntimeError) as error:  # METAL_TRACE_PROJECT or HOME that cannot be looked at
        config.PROJECT_ERROR = (f"{FILE_NAME} cannot be looked for ({type(error).__name__}); check METAL_TRACE_PROJECT "
                                "and HOME")
        return
    except paths.ToolError as error:
        config.PROJECT_ERROR = str(error)
        return
    runs = found["runs"]
    config.OUT, config.READ, config.BASELINES = runs, [runs] + config.READ[1:], runs / "baselines.json"
    config.PROJECT = found


def adopt(runs, name):
    """Creates the recordings folder `runs` when it is missing and marks it as the project `name`'s own; a mark that
    is empty (written by hand) takes the name."""
    try:
        runs.mkdir(parents=True, exist_ok=True)
        if mark_owner(runs) == "":
            (runs / RUNS_MARK).write_text(name + "\n", encoding="utf-8")
    except OSError as error:
        raise paths.ToolError(f"{FILE_NAME}: the \"runs\" folder cannot be created or marked "
                              f"({type(error).__name__})") from None


def check():
    """Raises ToolError with what is wrong in the project file, when it is wrong."""
    if config.PROJECT_ERROR:
        raise paths.ToolError(config.PROJECT_ERROR)


def shown(folder, root, home):
    """Names `folder` without an absolute path: relative to `root` when inside it, as ~/… under `home`, else by its
    last component."""
    for base, prefix in ((root, ""), (home, "~/")):
        if base == pathlib.Path(base.anchor):  # relative to the disk's root is the whole path
            continue
        try:
            return prefix + folder.relative_to(base).as_posix()
        except ValueError:
            continue
    return folder.name


def tool_project_info():
    """Says which project is active: its name, baseline and format, the folder its recordings go to and
    where that folder comes from (the project file, METAL_TRACE_OUT or the default ./perf-runs). Without a project
    file, project and baseline are null."""
    return info(os.environ)


def info(environ):
    """tool_project_info's answer, with the environment `environ`."""
    check()
    try:
        return answer(environ)
    except (OSError, ValueError, RuntimeError) as error:  # the working directory or HOME vanished or is unusable
        raise paths.ToolError(f"the recordings folder cannot be named ({type(error).__name__}); check the working "
                              "directory and HOME") from None


def answer(environ):
    """info's answer, which may raise what the filesystem raises."""
    home = (pathlib.Path(environ["HOME"]) if environ.get("HOME") else pathlib.Path.home()).resolve()
    found = config.PROJECT or {}
    source = "project file" if found else "METAL_TRACE_OUT" if "METAL_TRACE_OUT" in environ else "default"
    root = found.get("root") or pathlib.Path.cwd().resolve()
    return {"project": found.get("name"), "baseline": found.get("baseline"),
            "format": found.get("format", "metal-gpu-trace"), "runs": shown(config.OUT, root, home) or ".",
            "source": source}
