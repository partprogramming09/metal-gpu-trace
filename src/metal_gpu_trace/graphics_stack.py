"""The graphics layers between a program and Metal, read from the files the program had loaded while macOS recorded it:
its API, the layer that answers it, and the Vulkan driver or OpenGL below. sampler.py writes the files each process
maps (`<run>.modules.txt`) and perf_record.sh keeps Wine's own list of the DLLs it loaded (`<run>.wine.log`): DLLs whose
sections do not fall on a memory page of the Mac are copied and not mapped, and only Wine names them.

DXMT and Mullion, or Wine's Direct3D and D3DMetal's, share their file names, so a file is told by a word its own code
holds and never by its name or folder. No path leaves this module: only names, sizes and hashes."""
import hashlib
import mmap
import os
import pathlib
import re
import unicodedata

from metal_gpu_trace import crash_reports

MODULES_SUFFIX = ".modules.txt"
# what sampler.py keeps of a process's files: Direct3D and its companions, and what draws below them
GRAPHICS_FILE = re.compile(r"(?i)/(?:d3d(?:8|9|10|10_1|10core|11|12|12core)\.dll|(?:dxgi|ddraw|wined3d|opengl32|vulkan-1|winevulkan|winemetal|mtld3d)\.dll"
                           r"|(?:winemetal|mtld3d|winevulkan|opengl32)\.so|lib(?:moltenvk|vulkan_[a-z0-9_]+|libglesv2|glesv2)[^/]*\.dylib"
                           r"|d3dmetal|moltenvk|applemetalopenglrenderer)$")
# Wine numbers its processes its own way, first in the line (WINEDEBUG=+pid): the .exe each one loaded tells whose it is
WINE_LOADED = re.compile(r'(?:([0-9a-f]{4,}):)?[0-9a-f]{4,}:trace:loaddll:\S+ Loaded L"((?:[^"\\]|\\.)+)" at ([0-9A-Fa-f]+): (builtin|native)')
PROGRAM = re.compile(r"(?i)[^\\/\t\n]+\.exe")
# a word that only the layer's own code holds, tried in this order: Mullion and mtld3d keep names of DXMT, their base
MARKS = ((b"MULLION_", "mullion"), (b"D3DMetal", "d3dmetal"), (b"mtld3d", "mtld3d"), (b"DXMT_", "dxmt"),
         (b"vkd3d-proton", "vkd3d-proton"), (b"DXVK_", "dxvk"), (b"wined3d", "wined3d"))
# the API a program draws with, newest first, and the DLLs that answer it: a thin d3d12.dll leaves the work to d3d12core
RUNTIMES = (("d3d12", ("d3d12core.dll", "d3d12.dll")), ("d3d11", ("d3d11.dll",)), ("d3d10", ("d3d10core.dll", "d3d10.dll")),
            ("d3d9", ("d3d9.dll",)), ("d3d8", ("d3d8.dll",)), ("ddraw", ("ddraw.dll",)))
VIA = {"dxvk": "vulkan", "vkd3d-proton": "vulkan", "vkd3d": "vulkan", "wined3d": "opengl"}  # the others draw with Metal
DRIVERS = (("libvulkan_kosmickrisp", "kosmickrisp"), ("libmoltenvk", "moltenvk"), ("moltenvk", "moltenvk"))
METAL_SIDE = ("winemetal.so", "mtld3d.so", "d3dmetal")
COMPANIONS = ("dxgi.dll", "wined3d.dll")  # hold part of a Direct3D: a build may change only these
WINE_OWN = ("wined3d", "vkd3d")
FRONTS = {"d3d8": "d3d9", "d3d10": "d3d11"}  # DXVK and DXMT build the first on the second, which is loaded too
ESCAPE = re.compile(r'\\([\\"]|[0-9a-f]{4})')  # how Wine writes a backslash, and a letter outside ASCII, in a name


def file_id(path):
    """Returns a file's size and SHA-256, read in 1 MiB blocks, or None when there is no such file."""
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return {"bytes": path.stat().st_size, "sha256": digest.hexdigest()}


def stands_for_builtin(path):
    """Whether the DLL `path` of a prefix only stands for Wine's own: Wine sees its mark, and loads the one of its folders."""
    try:
        with open(path, "rb") as f:
            return f.read(96)[64:].startswith((b"Wine builtin DLL", b"Wine placeholder DLL"))
    except OSError:
        return False


def layer_in(path):
    """Returns the layer whose code the file `path` holds, or None."""
    try:
        with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as code:
            return next((layer for mark, layer in MARKS if code.find(mark) >= 0), None)
    except (OSError, ValueError):  # ValueError: an empty file cannot be mapped
        return None


def dll_folders(wine, bits32=False, dll_path=None):
    """Returns the folders where Wine looks for its own DLLs: those of WINEDLLPATH and then its own. Some Wines look in their
    own first; there the DLL is mapped as a rule, and loaded() takes the mapped file over this order. A Wine built for arm64 keeps the 64-bit ones, x86-64 programs' too, in aarch64-windows."""
    own = pathlib.Path(wine) / "lib" / "wine"
    arch = "i386-windows" if bits32 else "aarch64-windows" if (own / "aarch64-unix").is_dir() else "x86_64-windows"
    extra = [pathlib.Path(folder) for folder in (dll_path or "").split(":") if folder]
    return [found for folder in extra for found in (folder / arch, folder)] + [own / arch]


def variable(name, pairs, environ):
    """Returns the value `name` has for the program: the last one in `pairs` (PERF_ENV), else the recorder's own."""
    given = [value for key, _, value in (pair.partition("=") for pair in pairs.split()) if key == name]
    return given[-1] if given else environ.get(name)


def without_case(folder, *parts):
    """Returns the file `parts` under `folder` as Windows finds it, in any case, or None: a Mac's disk may tell them apart."""
    found = folder.joinpath(*parts)
    if found.is_file():
        return found
    for part in parts:
        try:
            folder = next(entry for entry in folder.iterdir() if entry.name.lower() == part.lower())
        except (OSError, StopIteration):
            return None
    return folder if folder.is_file() else None


def windows_file(windows_path, kind, bits32, wine, prefix, dll_path):
    """Returns the file of a DLL that Wine says it loaded, or None: Wine names a builtin one by the place it takes, and a
    32-bit program calls its own folder system32 too."""
    parts = re.split(r"[\\/]+", windows_path)
    if kind == "builtin":
        folders = dll_folders(wine, bits32, dll_path)
        return next(filter(None, (without_case(folder, parts[-1]) for folder in folders)), None)
    if bits32 and [part.lower() for part in parts[:3]] == ["c:", "windows", "system32"] and pathlib.Path(prefix, "drive_c/windows/syswow64").is_dir():
        parts[2] = "syswow64"
    drive = pathlib.Path(prefix, "drive_c") if parts[0].lower() == "c:" else pathlib.Path(prefix, "dosdevices", parts[0].lower())
    return without_case(drive, *parts[1:])


def plain(name):
    """Returns a name of Wine's log as it is: `Pok\\00e9mon` is Pokémon."""
    text = ESCAPE.sub(lambda found: found[1] if len(found[1]) == 1 else chr(int(found[1], 16)), name)
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def same_text(name):
    return unicodedata.normalize("NFC", name).lower()


def of_program(wine_log, program):
    """Returns the (Wine's process number, path, address, kind) of WINE_LOADED in `wine_log` that belong to the process that runs `program` (an .exe name as
    same_text gives it), and whether they surely do: a launcher and its game write to the same log."""
    said = [(found[1], plain(found[2]), found[3], found[4]) for found in map(WINE_LOADED.search, wine_log) if found]
    name = {found: same_text(found[1].rsplit("\\", 1)[-1]) for found in said}
    # `wine game.exe` and `My Game.exe` look alike in a command line, so the name may have a word before it
    own = {found[0] for found in said if found[0] and name[found].endswith(".exe") and f" {program}".endswith(f" {name[found]}")}
    if own:
        return [found for found in said if found[0] in own], True
    drawing = {found[0] for found in said if GRAPHICS_FILE.search("/" + name[found])}
    return said, len(drawing) < 2


def loaded(modules, wine_log, pid=None, wine=None, prefix=None, dll_path=None):
    """Returns {file name in lower case: path or None} of the graphics files of process `pid` (of every process listed when
    it is not one of them), from the lines of the two files, and whether they are surely that process's."""
    rows = [line.rstrip("\n").partition("\t") for line in modules]
    own = [path for who, _, path in rows if who == str(pid)]
    paths = own or [path for _, _, path in rows]
    said, sure = of_program(wine_log, next((same_text(path) for path in own if PROGRAM.fullmatch(path)), None))
    if not own:
        sure = sure and len({who for who, _, path in rows if path.startswith("/")}) < 2
    found = {}
    for _, name, address, kind in said:
        if wine and prefix and GRAPHICS_FILE.search("/" + name.rsplit("\\", 1)[-1]):
            found[name.rsplit("\\", 1)[-1].lower()] = windows_file(name, kind, len(address) <= 8, wine, prefix, dll_path)
    # the file a process maps is the one it uses, whatever Wine's search would give
    found.update((path.rsplit("/", 1)[-1].lower(), pathlib.Path(path)) for path in paths if path.startswith("/"))
    return found, sure


def below(layer, files):
    """Returns (the API `layer` draws with, the driver under it, or None), or None when a file that `layer` needs to draw is
    not loaded: a program may load a Direct3D it never draws with."""
    via = VIA.get(layer, "metal")
    drivers = [driver for start, driver in DRIVERS if any(name.startswith(start) for name in files)]
    if layer == "wined3d" and "opengl32.dll" not in files:
        via = "vulkan"  # it can draw with either
    if via == "vulkan":
        # Wine itself loads MoltenVK, so the driver counts only where the program asked for Vulkan
        return ("vulkan", drivers[0] if len(drivers) == 1 else None) if "winevulkan.so" in files or "winevulkan.dll" in files else None
    if via == "metal" and layer in ("dxmt", "mullion", "mtld3d") and not any(name in files for name in METAL_SIDE):
        return None
    return via, None


def stack(files, under_wine, sure=True):
    """Returns the summary's `graphics_api` for the loaded `files`, or None when they do not tell the API. Not `sure`: some
    of them may be missing or of another process."""
    seen = []
    for runtime, names in RUNTIMES:
        name = next((n for n in names if n in files), None)
        if name is None:
            continue
        code = [n for n in names if n in files and files[n]]
        layer = next(filter(None, (layer_in(files[n]) for n in code)), None)
        if runtime == "d3d12" and layer == "wined3d":
            layer = "vkd3d"  # Wine's Direct3D 12 is vkd3d, though it asks wined3d about the display
        under = below(layer, files)
        if under is not None:
            seen.append((runtime, layer, *under, code))
    layers = {found[0]: found[1] for found in seen}
    # the program's API first: a newer one that only answers its older front comes after it
    behind = {FRONTS[runtime] for runtime, layer in layers.items() if runtime in FRONTS and layer and layers.get(FRONTS[runtime]) == layer}
    seen.sort(key=lambda found: (found[1] in WINE_OWN, found[0] in behind))  # Wine loads its own beside the one that was put there to draw
    vulkan = [driver for start, driver in DRIVERS if any(name.startswith(start) for name in files)]
    if not seen and under_wine and "winevulkan.so" in files:
        seen.append(("vulkan", None, "vulkan", vulkan[0] if len(vulkan) == 1 else None, []))
    elif not seen and under_wine and "opengl32.dll" in files:
        seen.append(("opengl", None, "opengl", None, []))
    elif not seen and not under_wine:
        if vulkan:
            seen.append(("vulkan", None, "vulkan", vulkan[0] if len(vulkan) == 1 else None, []))
        elif any("glesv2" in name for name in files):
            seen.append(("opengles", "angle", "metal", None, [n for n in files if "glesv2" in n]))
        elif "applemetalopenglrenderer" in files:
            seen.append(("opengl", None, "opengl", None, []))
        else:
            seen.append(("metal", None, "metal", None, []))
    if not seen:
        return None
    runtime, layer, via, driver, code = seen[0]
    chain = [runtime, layer or ("unknown" if runtime.startswith("d") else None), via, driver, "metal"]
    parts = [*(n for found in seen for n in found[-1]), *(n for n in COMPANIONS if code and n in files), *(n for n in METAL_SIDE if via == "metal" and runtime != "metal" and n in files),
             *(n for n in files if driver and any(n.startswith(start) for start, name in DRIVERS if name == driver))]
    # Windows spells one DLL in several ways
    ids = {n if n.endswith(".dll") else files[n].name: found for n in parts if files[n] and (found := file_id(files[n]))}
    return {"runtime": runtime, "translation_layer": layer, "driver": driver,
            "chain": [step for i, step in enumerate(chain) if step and step != next((s for s in chain[i + 1:] if s), None)],
            # two Direct3D that could both draw: the newest is a guess; a native program may hold MoltenVK and draw with Metal,
            # or have it or ANGLE linked inside, as Chrome does, and look like Metal
            "confidence": "low" if "unknown" in chain
            else "medium" if len(seen) > 1 or not sure or (runtime in ("vulkan", "metal") and not under_wine) else "high",
            **({"also_loaded": [other[0] for other in seen[1:]]} if len(seen) > 1 else {}),
            **({"files": ids} if ids else {}), "source": "loaded-files"}


def read(run, pid=None, environ=os.environ):
    """Returns the `graphics_api` of the recording whose files start with the path `run`, or None. perf_record.sh gives the
    Wine and the prefix in PERF_WINE_DIR and PERF_WINE_PREFIX."""
    def lines(suffix):
        try:
            # a validation run's log holds all the program wrote, which may be gigabytes
            with open(f"{run}{suffix}", encoding="utf-8", errors="replace") as f:
                return [line for line in crash_reports.last_of_lines(f) if suffix == MODULES_SUFFIX or WINE_LOADED.search(line)]
        except OSError:
            return []
    modules, wine = lines(MODULES_SUFFIX), environ.get("PERF_WINE_DIR")
    if not modules:
        return None
    under_wine = wine not in (None, "", "native", "attach")
    log = [*lines(".wine.log"), *lines(".validation.log")] if under_wine else []
    files, sure = loaded(modules, log, pid, wine, environ.get("PERF_WINE_PREFIX"),
                   variable("WINEDLLPATH", environ.get("PERF_ENV", ""), environ))
    windows = under_wine or any(name.endswith((".dll", ".so")) for name in files)
    # with no word from Wine (attached, or a DYLD_ variable) the DLLs it copied are not known
    return stack(files, windows, sure and bool(log or not windows))
