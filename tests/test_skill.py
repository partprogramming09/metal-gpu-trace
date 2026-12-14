"""The agent skill in skills/metal-gpu-trace: valid front matter, and every tool call it names is one the server has."""
import re

from support import ROOT

from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
from metal_gpu_trace import registry

SKILL = ROOT / "skills" / "metal-gpu-trace" / "SKILL.md"
TOOL_PREFIXES = ("perf_", "trace_", "capture_", "screenshots_", "wine_")


def front_matter(text):
    """Returns the key: value pairs between the opening --- lines."""
    head = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert head, "SKILL.md starts with a --- front matter block"
    return dict(line.split(": ", 1) for line in head.group(1).splitlines())


def calls(text):
    """Returns (tool, {key: value}) for each backticked span that starts with a tool name, such as
    `perf_check action=budgets run=<run>`."""
    found = []
    for span in re.findall(r"`([^`\n]+)`", text):
        words = span.split()
        if words[0].startswith(TOOL_PREFIXES):
            found.append((words[0], dict(w.split("=", 1) for w in words[1:] if "=" in w)))
    return found


def test_front_matter_names_the_skill_and_says_when_to_use_it():
    meta = front_matter(SKILL.read_text(encoding="utf-8"))
    assert meta["name"] == "metal-gpu-trace"
    assert "Use when" in meta["description"]
    assert not set("<>") & set(meta["description"]), "a description holds no < or >"
    assert len(meta["description"]) <= 1024


def test_every_call_names_a_public_tool_its_action_and_its_arguments():
    found = calls(SKILL.read_text(encoding="utf-8"))
    assert found, "the skill names its tool calls in backticks"
    for tool, args in found:
        assert tool in registry.TOOLS, f"{tool} is not a public tool (old names are in registry.DEPRECATED)"
        properties = registry.TOOLS[tool][1]["properties"]
        for key in args:
            assert key in properties, f"{tool} has no argument {key}"
        if "action" in args:
            assert args["action"] in registry.MERGED[tool]["actions"], f"{tool} has no action={args['action']}"


def test_every_public_tool_and_prompt_is_covered():
    text = SKILL.read_text(encoding="utf-8")
    named = {tool for tool, _ in calls(text)}
    assert set(registry.PUBLIC_ORDER) <= named, f"missing tools: {set(registry.PUBLIC_ORDER) - named}"
    prompts = set(re.findall(r"`([a-z]+(?:-[a-z]+)+)`", text))
    assert set(registry.PROMPTS) <= prompts, f"missing prompts: {set(registry.PROMPTS) - prompts}"
    assert prompts <= set(registry.PROMPTS) | {"metal-gpu-trace"}, f"unknown prompts: {prompts - set(registry.PROMPTS)}"
