"""The agent skill of skills/metal-gpu-trace, served to clients through the MCP Skills extension (SEP-2640): they find it
with the server and always read the one of the version that runs, with nothing to copy by hand."""
import functools
import hashlib

from metal_gpu_trace import config

EXTENSION = "io.modelcontextprotocol/skills"
NAME = "metal-gpu-trace"
URI = f"skill://{NAME}/SKILL.md"
# the wheel holds it inside the package (pyproject.toml puts it there); a clone, in the repository's own folder
PLACES = (config.PACKAGE_DIR / "data" / "skills" / NAME / "SKILL.md", config.PACKAGE_DIR.parents[1] / "skills" / NAME / "SKILL.md")


def front_matter(text):
    """Returns the fields between the opening --- lines. Each is one `key: value` line of plain text, which
    tests/conformance checks against a YAML parser: this is not one."""
    head = text.split("---\n", 2)[1]
    return dict(line.split(": ", 1) for line in head.splitlines())


@functools.cache
def _content():
    """Returns the bytes of SKILL.md, read once so that the digest and the text are of the same file; None without it."""
    for path in PLACES:
        try:
            return path.read_bytes().replace(b"\r\n", b"\n")  # git may check it out with Windows line ends
        except OSError:
            continue
    return None


def capabilities():
    """Returns the server's capabilities, with the extension only when there is a skill to serve."""
    return {"tools": {}, "resources": {}, "prompts": {}, **({"extensions": {EXTENSION: {}}} if _content() else {})}


def entries():
    """Returns the entry of each skill: its front matter, and the size and digest that clients check what they read against."""
    content = _content()
    if content is None:
        return []
    return [{"uri": URI, "frontmatter": front_matter(content.decode("utf-8")),
             "resources": [{"uri": URI, "digest": f"sha256:{hashlib.sha256(content).hexdigest()}", "size": len(content)}]}]


def read(uri):
    """Returns the text of a skill's file, None for any other URI."""
    content = _content() if uri == URI else None
    return None if content is None else content.decode("utf-8")
