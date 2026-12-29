"""The official MCP Python SDK, as an independent client, talks to the server over stdio in both eras, and over
Streamable HTTP (--http) in the 2026-07-28 era.

Needs the SDK, so tests/run.py leaves it out. Run it with:
    uvx --python 3.13 --with-requirements tests/conformance/requirements.txt --with pytest pytest -q -p no:cacheprovider tests/conformance
Client API used (mcp 2.4.1, with its `skills` extra): mcp.client.stdio.stdio_client, mcp.ClientSession.discover() for 2026-07-28 and
ClientSession.initialize() for the initialize handshake, mcp.client.streamable_http.streamable_http_client with an
httpx2.AsyncClient that carries the bearer token. test_every_tool_meets_its_output_schema calls every tool that runs
without hardware or network, and the SDK checks each answer against the outputSchema the tool declared."""
import json
import os
import pathlib
import secrets
import socket
import struct
import subprocess
import sys
import time
import zlib

import pytest

pytest.importorskip("mcp", reason="needs the official MCP SDK: see the module docstring")
import anyio  # noqa: E402  (installed with mcp)
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp import Client, ConnectionClosedError, RequestTimeoutError  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402
from mcp.extensions.skills.client import SkillsClientExtension  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402
import httpx2  # noqa: E402  (installed with mcp)

ROOT = pathlib.Path(__file__).resolve().parents[2]
SERVER = ROOT / "src" / "metal_gpu_trace" / "metal_trace_mcp.py"
sys.path.insert(0, str(ROOT / "src"))
from metal_gpu_trace import metal_trace_mcp, perf_report, registry, tabledb  # noqa: E402,F401  (metal_trace_mcp configures the registry)


def session_run(tmp_path, handshake):
    """Starts the server, runs `handshake` ("discover" or "initialize"), lists the tools and calls gpu_family."""
    (tmp_path / "r1_x.json").write_text('{"gpu": {"frames": 120, "fps_estimate": 60.0}}')

    async def main():
        params = StdioServerParameters(command=sys.executable, args=["-I", str(SERVER)],
                                       env={**os.environ, "METAL_TRACE_OUT": str(tmp_path), "METAL_TRACE_LOG": "off"})
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await getattr(session, handshake)()
                tools = await session.list_tools()
                result = await session.call_tool("gpu_family", {"name": "M3"})
                cut = await session.call_tool("gpu_family", {"name": "M3", "fields": ["family", "nope"]})
                assert list(cut.structured_content) == ["family"], cut
                assert "fields" in tools.tools[0].input_schema["properties"]
                # the SDK parses a resource_link block, and checks perf_gate's structuredContent against its outputSchema
                runs = await session.call_tool("perf_runs", {})
                assert [c.type for c in runs.content] == ["text", "resource_link"], runs.content
                assert str(runs.content[1].uri) == "metal-trace://runs/r1_x", runs.content[1]
                gate = await session.call_tool("perf_gate", {"run": "latest", "fps_min": 30})
                assert not gate.is_error and gate.structured_content["run"] == "r1_x", gate
                return session.protocol_version, [t.name for t in tools.tools], result
    return anyio.run(main)


def test_official_client_modern(tmp_path):
    version, names, result = session_run(tmp_path, "discover")
    assert version == "2026-07-28", version
    assert sorted(names) == sorted(registry.TOOLS), names
    assert not result.is_error, result


def test_official_client_legacy(tmp_path):
    version, names, result = session_run(tmp_path, "initialize")
    assert version == "2025-11-25", version  # the newest initialize version both sides know
    assert sorted(names) == sorted(registry.TOOLS), names
    assert not result.is_error, result


def stdio_client_of(tmp_path, *args, **options):
    """Returns the SDK's high-level Client over a server started as `python args`."""
    return Client(StdioServerParameters(command=sys.executable, args=["-I", *map(str, args)],
                                        env={**os.environ, "METAL_TRACE_OUT": str(tmp_path), "METAL_TRACE_LOG": "off"}), **options)


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_official_client_reads_the_skill(tmp_path, mode):
    """The SDK finds the skill and checks its size, its digest and, with a real YAML parser, its front matter."""
    async def main():
        async with stdio_client_of(tmp_path, SERVER, mode=mode, extensions=[SkillsClientExtension()]) as client:
            served = client.extension(SkillsClientExtension)
            (skill,) = (await served.list_skills()).skills
            assert (await served.get_skill(skill.uri)).skill == skill
            return (await served.read_file(skill, "SKILL.md")).content
    content = anyio.run(main)
    assert (content if isinstance(content, bytes) else content.encode()) == (ROOT / "skills" / "metal-gpu-trace" / "SKILL.md").read_bytes()


# the real server with one tool that takes long or ends the process, as a recording or a crash would
SLOW_SERVER = """
import functools, os, sys, time
sys.path.insert(0, {src!r})
from metal_gpu_trace import metal_trace_mcp, registry
tool = registry.BRANCHES["gpu_family"][0]
@functools.wraps(tool)
def slow(name=None, **_):
    time.sleep(1.5) if name == "M3" else os._exit(1)
registry.BRANCHES["gpu_family"] = (slow, *registry.BRANCHES["gpu_family"][1:])
sys.argv = ["metal-gpu-trace"]
metal_trace_mcp.main()
"""


def test_a_client_tells_a_slow_tool_from_a_server_that_died(tmp_path):
    """A call that outlasts the client's limit is a timeout and the server goes on answering; a server that ends in the
    middle of a call is a closed connection at once, not a wait without end."""
    script = tmp_path / "slow.py"
    script.write_text(SLOW_SERVER.format(src=str(ROOT / "src")))

    async def main():
        async with stdio_client_of(tmp_path, script) as client:
            with pytest.raises(RequestTimeoutError):
                await client.call_tool("gpu_family", {"name": "M3"}, read_timeout_seconds=0.3)
            with anyio.fail_after(10):
                assert (await client.list_tools()).tools
            with anyio.fail_after(10), pytest.raises(ConnectionClosedError):
                await client.call_tool("gpu_family", {"name": "M4"})
    anyio.run(main)


def free_port():
    """Returns a loopback port nothing listens on right now."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_official_client_http(tmp_path):
    """The SDK's Streamable HTTP client discovers, lists the tools and calls one over --http, with the bearer token."""
    port, token = free_port(), secrets.token_hex(16)
    server = subprocess.Popen([sys.executable, "-I", str(SERVER), "--http", "--port", str(port)],
                              env={**os.environ, "METAL_TRACE_OUT": str(tmp_path), "METAL_TRACE_LOG": "off",
                                   "METAL_TRACE_TOKEN": token}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                break
            except OSError:
                assert time.monotonic() < deadline and server.poll() is None, "the HTTP server did not start"
                time.sleep(0.1)

        async def main():
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
                async with streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.discover()
                        tools = await session.list_tools()
                        result = await session.call_tool("gpu_family", {"name": "M3"})
                        return session.protocol_version, [t.name for t in tools.tools], result
        version, names, result = anyio.run(main)
    finally:
        server.terminate()
        server.wait(timeout=10)
    assert version == "2026-07-28", version
    assert sorted(names) == sorted(registry.TOOLS), names
    assert not result.is_error, result


# The tools that answer from the sample files prepare() writes, with their arguments; "{tmp}" is the temporary runs
# folder. perf_baseline saves the reference perf_check reads, so it comes before perf_check.
SAMPLED = {
    "perf_setup": {"action": "gpu_family", "name": "M3"},
    "perf_runs": {},
    "perf_compare": {"a": "r1_x", "b": "r2_x", "markdown": True},
    "perf_baseline": {"name": "base", "runs": ["r1_x", "r2_x", "r3_x"]},
    "perf_check": {"run": "r2_x", "baseline": "base"},
    "perf_diagnose": {"run": "r1_x"},
    "perf_export_trace": {"run": "r1_x"},
    "trace_query": {"trace": "r1_x", "schema": "metal-gpu-intervals", "limit": 2},
    "capture_read": {"capture": "{tmp}/frame.gputrace"},
    "screenshots_check": {"path": "{tmp}/shot.png"},
    "wine_log_census": {"path": "{tmp}/wine.log"},
    "perf_runs_delete": {"runs": ["r4_x"]},
}

# The tools this test cannot call: each records a program on real hardware or downloads something. One line of reason
# each.
NEEDS_HARDWARE_OR_NETWORK = {
    "perf_record": "starts xctrace or the Windows engine on a real program",
    "perf_experiment": "records multiple runs on real hardware",
    "perf_install": "downloads a test program or PresentMon over https",
}


def summary(label, fps):
    """Returns a saved summary shaped like a real recording's: the numbers compare, check, gate, history, diagnose and
    the memory breakdown read."""
    return {
        "schema_version": 3, "label": label, "tier": "standard", "template": "Metal System Trace",
        "layer": {"none": "native Metal, no translation layer"},
        "device": {"platform": "macOS", "model": "MacBook Pro", "memory-size": "17179869184"},
        "process": {"name": "drawstress", "pid": "4242", "arguments": "--mtl"},
        "machine": {"chip": "Apple M1 Pro", "ram_gib": 16, "screen_locked": False,
                    "power": {"start": {"low_power_mode": False, "thermal_warning": False},
                              "end": {"low_power_mode": False, "thermal_warning": False}, "changed": False}},
        "duration_s": 15.8,
        "gpu": {"frames": 120, "intervals": 120, "fps_estimate": fps, "fps_1pct_low": round(fps - 4, 1),
                "fps_01pct_low": round(fps - 8, 1), "stutter_rate_pct": 0.0, "frame_jitter_ms": 0.4,
                "frame_gpu_ms": {"count": 120, "mean": 16.0, "p50": 15.9, "p95": 17.2, "max": 24.0},
                "frame_interval_ms": {"count": 119, "mean": round(1000 / fps, 2), "p50": round(1000 / fps, 2),
                                      "p95": round(1000 / fps + 1.0, 2), "max": 30.0},
                "start_latency_ms": {"count": 120, "p50": 1.2}},
        "gpu_idle": {"idle_ms_per_frame": {"count": 120, "mean": 4.0, "p50": 3.8, "p95": 5.2, "max": 9.3},
                     "gaps_over_1ms": 12, "idle_share": 0.25},
        "encoders": {"per_frame": {"count": 120, "p50": 2},
                     "command_buffers_per_frame": {"count": 120, "p50": 1},
                     "short_share": {"10": 0.0, "25": 0.1, "50": 0.2, "100": 0.3, "250": 0.4, "500": 0.5,
                                     "1000": 0.5},
                     "by_label": [{"label": "Render", "per_frame": 2, "total_ms": 12.0}]},
        "hitches": {"count": 0, "causes": {}, "worst": []},
        "metal_memory_mib": {"peak": 512.0},
        "process_rss_mib": {"count": 21, "mean": 171.2, "p50": 230.0, "p95": 232.4, "max": 232.4},
        "resource_allocations": {
            "events": 455, "mib": 605.1, "per_frame": 3.05,
            "by_type": {"Buffer": {"count": 305, "mib": 34.9}, "Texture": {"count": 149, "mib": 570.1}},
            "live": {"count": 6, "mib": 78.1, "by_mode": {"Shared": {"count": 5, "mib": 68.5}},
                     "by_type": {"Buffer": {"count": 6, "mib": 69.1}, "Texture": {"count": 4, "mib": 9.0}}},
            "freed": {"count": 448, "mib": 527.0}, "freed_before_recording": 1,
            "after_3s": {"count": 391, "mib": 522.0}, "per_second": [0, 330, 304, 300, 309, 306, 309, 309]},
    }


def write_capture(path, draws):
    """Writes a .gputrace holding `draws` drawPrimitives records: the smallest capture gputrace_read reads."""
    body = bytes(0x24 - 8) + b"Cuu\0" + bytes(8)
    record = struct.pack("<Ii", 8 + len(body), -16218) + body
    path.mkdir()
    (path / "capture").write_bytes(b"MTSP" + bytes(4) + record * draws)


def write_tables(tmp_path, run):
    """Writes the tables file of `run` as a recording does, with one table of three GPU intervals."""
    cells = lambda start: [f'<start fmt="{start / 1e6} ms">{start}</start>',
                           '<duration fmt="100.0 us">100000</duration>', "<channel-name>Fragment</channel-name>",
                           '<process fmt="drawstress (4242)"><pid fmt="4242">4242</pid></process>']
    columns = "".join(f"<col><mnemonic>{c}</mnemonic></col>" for c in ("start", "duration", "channel-name", "process"))
    rows = "".join("<row>" + "".join(cells(1_000_000 * (i + 1))) + "</row>" for i in range(3))
    export = tmp_path / f"{run}.xml"
    export.write_text(f"<trace-query-result><node><schema>{columns}</schema>{rows}</node></trace-query-result>")
    writer = tabledb.Writer(tmp_path / f"{run}.tables.sqlite")
    try:
        for _ in perf_report.rows(str(export), sink=writer.table("metal-gpu-intervals")):
            pass
    except BaseException:
        writer.abort()
        raise
    assert writer.commit(), writer.failed


def write_png(path):
    """Writes a 4x4 8-bit RGB PNG: screenshots_check decodes it without Xcode or hardware."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    raw = b"".join(b"\x00" + bytes((32, 64, 128)) * 4 for _ in range(4))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def prepare(tmp_path):
    """Writes the recordings, tables file, captures, screenshot and Wine log the SAMPLED tools read, offline."""
    for label, fps in (("r1_x", 60.0), ("r2_x", 61.0), ("r3_x", 59.5), ("r4_x", 60.5)):
        (tmp_path / f"{label}.json").write_text(json.dumps(summary(label, fps)))
    (tmp_path / "r1_x.frames.csv").write_text("frame,start_ms,gpu_ms_total\n"
                                              + "".join(f"{i},{round(i * 1000 / 60, 3)},16.0\n" for i in range(120)))
    write_tables(tmp_path, "r1_x")
    write_capture(tmp_path / "frame.gputrace", 3)
    write_capture(tmp_path / "frame2.gputrace", 5)
    write_png(tmp_path / "shot.png")
    (tmp_path / "wine.log").write_text("0009:fixme:dxgi:dxgi_factory_EnumAdapterByLuid Unsupported adapter\n"
                                       "0.250:0009:err:d3d:wined3d_debug_callback Missing feature\n"
                                       "1.500:0009:warn:d3d:shader_parse Ignoring shader version\n")


def arguments_of(name, tmp_path):
    """Returns the sample arguments of `name`, with "{tmp}" replaced by the temporary runs folder."""
    def fill(value):
        if isinstance(value, str):
            return value.replace("{tmp}", str(tmp_path))
        if isinstance(value, list):
            return [fill(v) for v in value]
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items()}
        return value
    return fill(SAMPLED[name])


def test_every_tool_meets_its_output_schema(tmp_path):
    """Calls every tool that runs without hardware or network once with sample data: the SDK checks each answer's
    structuredContent against the outputSchema the tool declared and raises when it does not match."""
    assert not set(SAMPLED) & set(NEEDS_HARDWARE_OR_NETWORK), "a tool is in both lists"
    assert set(SAMPLED) | set(NEEDS_HARDWARE_OR_NETWORK) == set(registry.TOOLS), \
        "every tool belongs to SAMPLED or NEEDS_HARDWARE_OR_NETWORK; a new tool goes in one of them"
    prepare(tmp_path)

    async def main():
        params = StdioServerParameters(command=sys.executable, args=["-I", str(SERVER)],
                                       env={**os.environ, "METAL_TRACE_OUT": str(tmp_path), "METAL_TRACE_LOG": "off"})
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.discover()
                bad = []
                for name in SAMPLED:
                    try:
                        result = await session.call_tool(name, arguments_of(name, tmp_path))
                    except RuntimeError as error:  # the SDK's outputSchema check
                        bad.append(f"{name}: {error}")
                        continue
                    if result.is_error:
                        bad.append(f"{name}: is_error: {result.content}")
                    elif result.structured_content is None:
                        bad.append(f"{name}: no structuredContent to check")
                return bad
    bad = anyio.run(main)
    assert not bad, "\n".join(bad)
