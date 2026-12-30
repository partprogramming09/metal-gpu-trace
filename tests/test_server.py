"""Tests of the MCP server: protocol, queue, HTTP, cancellation and the protocol golden file."""
import contextlib
import json
import os
import re
import subprocess
import sys

from support import ROOT, PKG, write_capture, hang_stubs, golden, wait_until, posix_only, slow  # also puts src/ on sys.path


def test_perf_panel_is_gone():
    """The panel was removed in 0.25.0: no tool, and no word about it in what clients read first."""
    from metal_gpu_trace import metal_trace_mcp, registry
    assert "perf_panel" not in registry.TOOLS and len(registry.TOOLS) == 15
    assert "panel" not in metal_trace_mcp.INSTRUCTIONS.lower()


def test_readme_lists_every_tool(tmp_path):
    """Both READMEs name every tool the server offers, and name the words the 0.17.0 additions need."""
    import re
    from metal_gpu_trace import registry
    for name in ("README.md",):
        rows = set(re.findall(r"`([a-z_]+)`", (ROOT / name).read_text(encoding="utf-8")))
        missing = sorted(set(registry.TOOLS) - rows)
        assert not missing, f"{name} does not name {missing}"
        text = (ROOT / name).read_text(encoding="utf-8") + "".join(f.read_text(encoding="utf-8") for f in (ROOT / "docs" / "guides").rglob("*.md"))
        for word in ("mtl-x64", "bgfx-examples", "memory_free_pct", "gpu_state", "screen_locked", "resource_allocations"):
            assert word in text, f"{name} does not mention {word}"

def section(text, heading):
    """The text under a `## ` heading, up to the next one."""
    start = text.index(heading) + len(heading)
    end = text.find("\n## ", start)
    return text[start:end if end != -1 else len(text)]


def test_readme_has_plain_words_first():
    """The README opens with what the tool is in plain words (at most 150), before any recording command, explain the 15
    words a newcomer meets, and name a diagram that exists."""
    english = ("frame", "GPU ms per frame", "FPS", "1 % low", "hitch", "frame pacing", "encoder", "command buffer",
               "translation layer", "Wine", "Metal System Trace", ".trace", ".gputrace", "baseline", "regression")
    for name, plain, recording, words, terms, image in (
            ("README.md", "## In short", "## Recording", "## Words used here", english, "docs/guides/img/readme-flow"),):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert text.count(plain) == 1 and text.index(plain) < text.index(recording), f"{name}: plain words come first"

        assert len(section(text, plain).split()) <= 150, f"{name}: plain words are at most 150 words"
        glossary = section(text, words)
        missing = [term for term in terms if f"**{term}**" not in glossary]
        assert not missing, f"{name}: the glossary lacks {missing}"
        for scheme in ("dark", "light"):
            svg = f"{image}-{scheme}.svg"
            raw = "https://raw.githubusercontent.com/partprogramming09/metal-gpu-trace/main/"  # PyPI needs full URLs
            assert f'media="(prefers-color-scheme: {scheme})" srcset="{raw}{svg}"' in text and (ROOT / svg).is_file(), \
                f"{name}: the diagram has a {scheme} variant GitHub picks by colour scheme"



def test_readme_agent_example_uses_real_keys():
    """The folded agent example in the README quotes perf_compare and perf_diagnose with keys those tools return, and
    keeps the blank lines GitHub needs to render Markdown inside <details>."""
    import re
    from metal_gpu_trace import tool_schemas
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    block = text[text.index("<details>"):text.index("</details>") + len("</details>")]
    assert re.search(r"</summary>\n\n", block) and block.endswith("\n\n</details>"), "blank lines inside <details>"
    compare, diagnose = (json.loads(b) for b in re.findall(r"```json\n(.*?)```", block, re.S))
    for tool, quoted in (("perf_compare", compare), ("perf_diagnose", diagnose)):
        unknown = set(quoted) - set(tool_schemas.OUTPUTS[tool]["properties"])
        assert not unknown, f"{tool} returns no {unknown}"
    source = (PKG / "analysis_compare.py").read_text(encoding="utf-8")
    nested = [*compare["metrics"], *compare["encoders"]]
    assert all(f'"{key}":' in source for key in nested), nested

@posix_only("the xcrun stub is a #!/bin/sh script that Windows cannot run")
def test_server(tmp_path):
    """The server answers on stdout with JSON only, pages lists, refuses paths outside its directories and turns
    failures into isError results."""
    out = tmp_path / "runs"
    out.mkdir()
    for i in range(3):
        (out / f"run{i}_x.json").write_text(json.dumps({"gpu": {"frames": 100 * i}}))
    (out / "run3_x.json").write_text('{"gpu": {')
    (out / "run1_x.trace").mkdir()
    write_capture(out)
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "perf_runs", "arguments": {"limit": 2}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "trace_tables", "arguments": {"trace": str(out / "gone.trace")}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
         "params": {"name": "trace_tables", "arguments": {"trace": "/etc/hosts"}}},
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
         "params": {"name": "perf_compare", "arguments": {"a": "run0_x", "b": "../x"}}},
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "perf_runs", "arguments": {"bad": 1}}},
        {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "nope"}},
        {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
         "params": {"name": "gpu_family", "arguments": {"name": "M1 Pro"}}},
        {"jsonrpc": "2.0", "id": 10, "method": "tools/call",
         "params": {"name": "gpu_family", "arguments": {"name": "Z80"}}},
        {"jsonrpc": "2.0", "id": 11, "method": "resources/list"},
        {"jsonrpc": "2.0", "id": 12, "method": "resources/read", "params": {"uri": "metal-trace://gpu-families/apple9"}},
        {"jsonrpc": "2.0", "id": 13, "method": "resources/read", "params": {"uri": "metal-trace://nope"}},
        {"jsonrpc": "2.0", "id": 14, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}},
        [1],
        {"jsonrpc": "2.0", "id": 15, "method": "ping"},
        {"jsonrpc": "2.0", "id": 16, "method": "tools/list", "params": [1]},
        {"jsonrpc": "2.0", "id": 17, "method": "resources/templates/list"},
        {"jsonrpc": "2.0", "id": 18, "method": "tools/call",
         "params": {"name": "perf_attach", "arguments": {"label": "a", "process": "no-such-program-4242.exe"}}},
        {"jsonrpc": "2.0", "id": 19, "method": "tools/call", "params": {"name": "perf_runs", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 20, "method": "tools/call",
         "params": {"name": "trace_tables", "arguments": {"trace": "run0_x"}}},
        {"jsonrpc": "2.0", "id": 21, "method": "tools/call",
         "params": {"name": "capture_summary", "arguments": {"capture": str(out / "frame.gputrace")}}},
        {"jsonrpc": "2.0", "id": 22, "method": "prompts/list"},
        {"jsonrpc": "2.0", "id": 23, "method": "prompts/get",
         "params": {"name": "compare-layer", "arguments": {"workload": "drawstress", "api": "d3d11"}}},
        {"jsonrpc": "2.0", "id": 24, "method": "prompts/get",
         "params": {"name": "compare-layer", "arguments": {"api": "d3d12; rm -rf /"}}},
        {"jsonrpc": "2.0", "id": 25, "method": "prompts/get", "params": {"name": "nope"}},
        {"jsonrpc": "2.0", "id": 26, "method": "resources/read", "params": {"uri": "metal-trace://runs/run1_x"}},
        {"jsonrpc": "2.0", "id": 27, "method": "resources/read", "params": {"uri": "metal-trace://runs/../x"}},
        {"jsonrpc": "2.0", "id": 28, "method": "resources/read", "params": {"uri": "metal-trace://runs/gone"}},
    ]
    xcrun_stub = tmp_path / "xcrun-stub"  # preflight asks for xcrun before the attach call can say what it is about
    xcrun_stub.mkdir()
    (xcrun_stub / "xcrun").write_text("#!/bin/sh\n")
    (xcrun_stub / "xcrun").chmod(0o755)
    proc = subprocess.run([sys.executable, "-I", str(PKG / "metal_trace_mcp.py")], text=True, capture_output=True,
                          input="\n".join(json.dumps(r) for r in requests) + "\n", timeout=60,
                          cwd=tmp_path, env=dict(os.environ, METAL_TRACE_OUT=str(out), METAL_TRACE_LOG="info",
                                                 PATH=f"{xcrun_stub}:{os.environ['PATH']}"))
    lines = [json.loads(line) for line in proc.stdout.splitlines()]
    replies = {r["id"]: r for r in lines if r["id"] is not None}
    assert sorted(replies) == list(range(1, 29)), (replies, proc.stderr)
    tools = {t["name"]: t for t in replies[2]["result"]["tools"]}
    assert all("outputSchema" in t for t in tools.values()), "every tool declares its output"
    paged = replies[3]["result"]["structuredContent"]
    assert set(tools["perf_runs"]["outputSchema"]["anyOf"][0]["required"]) <= set(paged), paged
    assert [p["name"] for p in replies[22]["result"]["prompts"]] == ["compare-layer", "diagnose-stutter", "bisect-regression",
                                                                         "triage-regression", "audit-bgfx", "setup-ci-gate"]
    steps = replies[23]["result"]["messages"][0]["content"]["text"]
    assert all(w in steps for w in ("api=d3d11", "workload=drawstress", "perf_compare a=", "labels")), steps
    # an argument that is not a plain name is dropped, so the default api stays
    assert "rm -rf" not in replies[24]["result"]["messages"][0]["content"]["text"]
    assert replies[25]["error"]["code"] == -32602
    assert replies[1]["result"]["capabilities"]["prompts"] == {}
    assert [r["error"]["code"] for r in lines if r["id"] is None] == [-32600], lines
    assert replies[14]["result"]["protocolVersion"] == "2025-11-25"
    assert replies[15]["result"] == {} and replies[16]["error"]["code"] == -32600
    assert [x["uriTemplate"] for x in replies[17]["result"]["resourceTemplates"]] == ["metal-trace://runs/{run}"]
    assert json.loads(replies[26]["result"]["contents"][0]["text"]) == {"gpu": {"frames": 100}}
    assert replies[27]["error"]["code"] == replies[28]["error"]["code"] == -32002, "a bad run name is not found"
    assert len(replies[2]["result"]["tools"]) == 15
    assert replies[1]["result"]["capabilities"]["resources"] == {}
    assert "KEEP_TRACE=1" in replies[1]["result"]["instructions"]
    hints = {t["name"]: t["annotations"] for t in replies[2]["result"]["tools"]}
    asks = [t["name"] for t in replies[2]["result"]["tools"] if t.get("_meta", {}).get("anthropic/requiresUserInteraction")]
    assert asks == ["perf_install"] and hints["perf_install"]["openWorldHint"], (asks, hints)
    assert hints["perf_record"]["destructiveHint"] and not hints["perf_export_trace"]["destructiveHint"], hints
    assert hints["perf_runs"]["readOnlyHint"] and all(h["title"] for h in hints.values()), hints
    m1 = replies[9]["result"]["structuredContent"]
    assert m1["family"] == "Apple7" and m1["limits"]["mesh_grid_threadgroups"] == 1024, m1
    assert replies[10]["result"]["isError"] and "Apple7" in replies[10]["result"]["content"][0]["text"]
    assert len(replies[11]["result"]["resources"]) == 8
    apple9 = json.loads(replies[12]["result"]["contents"][0]["text"])
    assert apple9["family"] == "Apple9" and apple9["sources"]["feature_set_tables"].startswith("https://"), apple9
    assert replies[13]["error"]["code"] == -32002
    runs = replies[3]["result"]["structuredContent"]
    assert runs["total"] == 3 and len(runs["rows"]) == 2 and runs["next_offset"] == 2, runs
    kept = {r["run"]: r["trace_kept"] for r in replies[19]["result"]["structuredContent"]["rows"]}
    assert kept == {"run0_x": False, "run1_x": True, "run2_x": False}, kept
    capture = replies[21]["result"]["structuredContent"]
    assert capture["calls_total"] == 1 and len(capture["calls"]) == 1, capture
    for mid, words in ((4, "KEEP_TRACE"), (5, "outside"), (6, "only letters"), (7, "bad arguments"),
                       (18, "no running process matches"), (20, "KEEP_TRACE")):
        result = replies[mid]["result"]
        assert result.get("isError") and words in result["content"][0]["text"], (mid, result)
        assert str(tmp_path) not in result["content"][0]["text"], (mid, result)
    assert replies[8]["error"]["code"] == -32602
    assert proc.stderr.count("metal-trace:") == 11, proc.stderr

def test_no_runs_directory(tmp_path):
    """A server that only lists recordings does not create the recordings directory."""
    out = tmp_path / "never"
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "perf_runs", "arguments": {}}}
    proc = subprocess.run([sys.executable, "-I", str(PKG / "metal_trace_mcp.py")], text=True, capture_output=True,
                          input=json.dumps(request) + "\n", timeout=60,
                          cwd=tmp_path, env=dict(os.environ, METAL_TRACE_OUT=str(out), METAL_TRACE_LOG="off"))
    assert json.loads(proc.stdout)["result"]["structuredContent"]["total"] == 0, proc.stdout
    assert not out.exists()

@slow
def test_progress_and_cancel(tmp_path):
    """A recording reports progress to a client that sent a progressToken and stops, leaving no files, when the client
    cancels it; ping is answered while it runs."""
    import threading
    from metal_gpu_trace import call_context, config, paths, recording, registry, worker
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    import secrets
    from support import pids_named, stubborn_program
    stubs, out, program = hang_stubs(tmp_path)
    # a program that ignores SIGTERM, and another process of its name that the cancel must leave running
    stubborn = stubborn_program(tmp_path / f"ig-{secrets.token_hex(4)}")
    bystander = subprocess.Popen([str(stubborn)], start_new_session=True)
    seen, cancel = [], threading.Event()
    saved = config.OUT, config.PROGRESS_TICKS, os.environ["PATH"]
    config.OUT, config.PROGRESS_TICKS = out, 1
    os.environ["PATH"] = f"{stubs}:{saved[2]}"
    # cancelled from the second progress line on, once the script has found the program it launched (or 10 s on,
    # should it never find it: the assertions below then fail instead of the test waiting for the deadline)
    call_context.RUN.cancel = cancel
    call_context.RUN.progress = lambda *a: seen.append(a) or (
        len(seen) >= 2 and ((config.LOCK / "program").is_file() or len(seen) > 10) and cancel.set())
    try:
        recording.tool_perf_record("hang", str(stubborn), seconds=1, wine="native")
        raise AssertionError("a cancelled recording must fail")
    except paths.ToolError as error:
        assert "cancelled" in str(error), error
        assert bystander.poll() is None, "another process with the program's name must keep running"
        assert pids_named(stubborn.name) == [bystander.pid], "the launched program must be killed"
    finally:
        config.OUT, config.PROGRESS_TICKS, os.environ["PATH"] = saved
        call_context.RUN.cancel = call_context.RUN.progress = None
        subprocess.run(["pkill", "-KILL", "-x", stubborn.name], capture_output=True)
        bystander.wait()
    assert len(seen) >= 2 and seen[1][0] > seen[0][0] and seen[0][1] == recording.deadline(1), seen
    assert not list(out.iterdir()), list(out.iterdir())
    import io
    real, sys.stdout = sys.stdout, io.StringIO()
    registry.TOOLS["t"] = (lambda: call_context.progress(1, 2, "half") or {}, {"type": "object"}, None)
    try:
        worker.call("t", {}, 7, "tok")
        line = sys.stdout.getvalue()
    finally:
        sys.stdout = real
        del registry.TOOLS["t"]
    assert json.loads(line) == {"jsonrpc": "2.0", "method": "notifications/progress", "params": {
        "progressToken": "tok", "progress": 1, "total": 2, "message": "half"}}, line
    # over stdio: the cancel notification ends the call while the server still answers ping
    proc = subprocess.Popen([sys.executable, "-I", str(PKG / "metal_trace_mcp.py")], text=True, bufsize=1,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            cwd=tmp_path, env=dict(os.environ, METAL_TRACE_OUT=str(out), PATH=f"{stubs}:{os.environ['PATH']}"))
    def say(message):
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
    def reply():  # the next answer: progress notifications (the first one comes at once) are skipped
        while True:
            message = json.loads(proc.stdout.readline())
            if "id" in message:
                return message
    try:
        say({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "perf_record", "_meta": {"progressToken": "t"},
            "arguments": {"label": "hang", "program": str(program), "seconds": 1, "wine": "native"}}})
        wait_until(lambda: list(out.glob("*.trace")), timeout=30)  # the recording is under way: xctrace has started
        say({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        assert reply()["id"] == 2, "ping must be answered during a recording"
        say({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}})
        say({"jsonrpc": "2.0", "id": 3, "method": "ping"})
        assert reply()["id"] == 3, "a cancelled call is not answered (test_cancel_sends_nothing)"
        wait_until(lambda: not list(out.iterdir()))  # the recording stopped and left no files
    finally:
        proc.kill()
        proc.wait()
    assert not list(out.iterdir()), list(out.iterdir())

def test_check_cli(tmp_path):
    """`metal-gpu-trace check` exits 0 for same or improved, 1 for regressed, 2 for a run that cannot be judged (too
    short, or its program stopped presenting), and prints one JSON line without the full comparison."""
    from metal_gpu_trace import analysis, config

    def summary(fps, frames=300):
        return {"gpu": {"frames": frames, "fps_estimate": fps, "frame_gpu_ms": {"mean": 4.3, "p95": 8.0},
                        "frame_interval_ms": {"p95": 20.0}},
                "encoders": {"per_frame": {"p50": 7}, "command_buffers_per_frame": {"p50": 5},
                             "short_share": {"25": 0.5}, "by_label": []},
                "gpu_idle": {"idle_share": 0.4, "idle_ms_per_frame": {"p50": 4}}}
    stalled = dict(summary(61.0), gpu=dict(summary(61.0)["gpu"], unpresented={"frames": [9], "from_s": 3.0}))
    for name, s in {"r1": summary(60.0), "r2": summary(62.0), "ok": summary(61.0), "bad": summary(40.0),
                    "short": summary(61.0, frames=50), "stalled": stalled}.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(s))
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        analysis.tool_perf_baseline("ds", ["r1", "r2"])
    finally:
        config.OUT, config.BASELINES = saved

    def check(*args):
        proc = subprocess.run([sys.executable, "-I", str(PKG / "metal_trace_mcp.py"), "check", *args], text=True,
                              capture_output=True, cwd=tmp_path, env=dict(os.environ, METAL_TRACE_OUT=str(tmp_path)))
        return proc.returncode, proc.stdout, proc.stderr
    code, out, _ = check("ok", "ds")
    assert code == 0 and json.loads(out)["verdict"] == "same" and "comparison" not in out, (code, out)
    code, out, _ = check("bad", "ds")
    assert code == 1 and json.loads(out)["regressed"][0]["metric"] == "fps", (code, out)
    assert check("bad", "ds", "--margin-pct", "99")[0] == 0, "a wide margin lets it pass"
    assert check("short", "ds")[0] == 2, "a run under 100 frames cannot be judged"
    code, out, _ = check("stalled", "ds")
    assert code == 2 and "unpresented" in json.loads(out), "a run that stopped presenting cannot be judged"
    for bad in (("nope", "ds"), ("ok", "nope"), ("ok",), ("ok", "ds", "--margin-pct", "x")):
        assert check(*bad)[0] == 2, bad

@slow
def test_http(tmp_path):
    """`--http` serves POST /mcp on 127.0.0.1 only: it refuses to start without a token, answers 401 without the
    token, 403 for a foreign Host or Origin, 405 for GET and 202 for a notification, serves tools, and a cancel
    request from a second connection stops a running recording."""
    import http.client
    import socket
    import threading
    import time
    stubs, out, program = hang_stubs(tmp_path)
    script = [sys.executable, "-I", str(PKG / "metal_trace_mcp.py"), "--http", "--port"]
    env = dict(os.environ, METAL_TRACE_OUT=str(out), METAL_TRACE_LOG="off", PATH=f"{stubs}:{os.environ['PATH']}")
    without = subprocess.run([*script, "0"], cwd=tmp_path, capture_output=True, text=True, timeout=30,
                             env={k: v for k, v in env.items() if k != "METAL_TRACE_TOKEN"})
    assert without.returncode == 2 and "METAL_TRACE_TOKEN" in without.stderr, without
    assert subprocess.run([*script, "0"], cwd=tmp_path, capture_output=True, text=True, timeout=30,
                          env=dict(env, METAL_TRACE_TOKEN="short")).returncode == 2, "a short token is refused"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    token = "t" * 32
    proc = subprocess.Popen([*script, str(port)], cwd=tmp_path, env=dict(env, METAL_TRACE_TOKEN=token), stderr=subprocess.DEVNULL)

    def post(body, headers=None, path="/mcp", method="POST"):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        h = {"Content-Type": "application/json", "Authorization": f"Bearer {token}", **(headers or {})}
        conn.request(method, path, json.dumps(body) if body is not None else None, h)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, json.loads(data) if data else None
    try:
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)
        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        assert post(ping) == (200, {"jsonrpc": "2.0", "id": 1, "result": {}})
        assert post(ping, {"Authorization": "Bearer nope"})[0] == 401
        assert post(ping, {"Authorization": ""})[0] == 401
        assert post(ping, {"Origin": "http://evil.example"})[0] == 403
        assert post(ping, {"Origin": "http://localhost.evil.example"})[0] == 403
        assert post(ping, {"Host": "evil.example"})[0] == 403
        assert post(ping, {"Origin": f"http://localhost:{port}"})[0] == 200
        assert post(None, method="GET")[0] == 405
        assert post(ping, path="/other")[0] == 404
        assert post({"jsonrpc": "2.0", "method": "notifications/initialized"}) == (202, None)
        code, tools = post({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert code == 200 and len(tools["result"]["tools"]) == 15 and "perf_panel" not in json.dumps(tools)
        code, runs = post({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                           "params": {"name": "perf_runs", "arguments": {}, "_meta": {"progressToken": "x"}}})
        assert code == 200 and runs["result"]["structuredContent"]["total"] == 0, runs

        def get(path, headers=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            conn.request("GET", path, headers=headers or {})
            r = conn.getresponse()
            body = r.read().decode()
            conn.close()
            return r.status, r.getheader("Content-Type"), body
        auth = {"Authorization": f"Bearer {token}"}
        assert get("/panel", auth)[0] == 405 and get("/panel/data", auth)[0] == 405, "the panel is gone: any GET is refused"
        result = []
        call = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {
            "name": "perf_record", "arguments": {"label": "hang", "program": str(program), "seconds": 1, "wine": "native"}}}
        thread = threading.Thread(target=lambda: result.append(post(call)))
        thread.start()
        wait_until(lambda: list(out.glob("*.trace")), timeout=30)  # the recording is under way: xctrace has started
        assert post({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}})[0] == 202
        thread.join(30)
        code, reply = result[0]
        assert code == 200 and reply["result"]["isError"] and "cancelled" in reply["result"]["content"][0]["text"], reply
    finally:
        proc.kill()
        proc.wait()
    assert not list(out.iterdir()), list(out.iterdir())

def test_queue(tmp_path):
    """Tool calls wait in a queue of MAX_QUEUE: one past it is refused at once, and cancelling a queued call answers
    it at once instead of after the call ahead of it."""
    import threading
    from metal_gpu_trace import config, registry, worker
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    gate, replies, log = threading.Event(), {}, os.environ.get("METAL_TRACE_LOG")
    os.environ["METAL_TRACE_LOG"] = "off"
    registry.TOOLS["slow"] = (lambda: gate.wait(20) and {}, {"type": "object"}, {})

    def submit(i):
        worker.CALLS[i] = threading.Event()
        worker.submit({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "slow", "arguments": {}}},
                   lambda r: replies.__setitem__(i, r))
    try:
        submit(0)
        wait_until(lambda: not worker.QUEUE)  # the worker has taken call 0 and waits on the gate
        for i in range(1, config.MAX_QUEUE + 1):
            submit(i)
        submit(999)
        assert "waiting" in replies[999]["result"]["content"][0]["text"] and 999 not in worker.CALLS, replies.get(999)
        worker.cancel_call(5)
        assert 5 in replies and "cancelled" in replies[5]["result"]["content"][0]["text"], "a queued cancel answers at once"
        worker.cancel_call([1])  # an unhashable id is ignored
        worker.cancel_call(123456)
    finally:
        gate.set()
        worker.stop_worker()
        worker.WORKER.clear()
        del registry.TOOLS["slow"]
        os.environ.pop("METAL_TRACE_LOG") if log is None else os.environ.__setitem__("METAL_TRACE_LOG", log)
    assert sorted(replies) == sorted(set(range(config.MAX_QUEUE + 1)) | {999}), sorted(replies)
    assert not worker.CALLS, worker.CALLS

def test_worker_replies_in_the_era_of_the_request(tmp_path):
    """The replies the worker builds itself (queue full, cancelled before it started) say resultType complete when the
    request is modern, and do not when it is old; CANCELLED is empty once they are out."""
    import threading
    from metal_gpu_trace import config, registry, worker
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    gate, replies = threading.Event(), {}
    registry.TOOLS["slow"] = (lambda: gate.wait(20) and {}, {"type": "object"}, {})

    def submit(i, mid):
        message = modern("tools/call", {"name": "slow", "arguments": {}}, mid=mid) if i % 2 else {
            "jsonrpc": "2.0", "id": mid, "method": "tools/call", "params": {"name": "slow", "arguments": {}}}
        worker.CALLS[mid] = threading.Event()
        worker.submit(message, lambda r: replies.__setitem__(mid, r))
    try:
        submit(0, "first")
        wait_until(lambda: not worker.QUEUE)  # the worker took the first call and waits on the gate
        for i in range(1, config.MAX_QUEUE + 1):
            submit(i, f"q{i}")
        submit(1, "full-modern")
        submit(2, "full-legacy")
        worker.cancel_call("q1")
        worker.cancel_call("q2")
        wait_until(lambda: not worker.CANCELLED)  # emptied just after the reply is out
    finally:
        gate.set()
        worker.stop_worker()
        worker.WORKER.clear()
        del registry.TOOLS["slow"]
    for mid, modern_era in (("full-modern", True), ("q1", True), ("full-legacy", False), ("q2", False)):
        assert ("resultType" in replies[mid]["result"]) is modern_era, (mid, replies[mid])
    assert not worker.CALLS and not worker.CANCELLED, (worker.CALLS, worker.CANCELLED)

def test_rejected_call_leaves_no_entry(tmp_path):
    """A tools/call the protocol answers with an error before any tool runs (here an unknown tool) leaves nothing in
    CALLS, so a later cancel of that id marks nothing and a call reusing the id still gets its reply over stdio."""
    import threading
    from metal_gpu_trace import stdio, worker
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    replies = []
    try:
        worker.CALLS[7] = threading.Event()
        worker.submit({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "no_such_tool"}},
                      replies.append)
        wait_until(lambda: replies)
        wait_until(lambda: not worker.QUEUE)
        worker.stop_worker()
        worker.WORKER.clear()
        assert "error" in replies[0] or replies[0]["result"].get("isError"), replies[0]
        assert 7 not in worker.CALLS, worker.CALLS
        worker.cancel_call(7)
        assert 7 not in worker.CANCELLED, worker.CANCELLED
        sent = []
        original, stdio.send = stdio.send, sent.append
        try:
            stdio.reply_unless_cancelled({"jsonrpc": "2.0", "id": 7, "result": {}})
        finally:
            stdio.send = original
        assert sent, "a reply to a reused id is not swallowed"
    finally:
        worker.stop_worker()
        worker.WORKER.clear()
        worker.CALLS.clear()
        worker.CANCELLED.clear()

def test_rejected_call_spares_another_clients_entry(tmp_path):
    """An HTTP call the protocol rejects removes only its own entry: another client's call under the same id keeps it."""
    import threading
    from metal_gpu_trace import worker
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    replies, other = [], threading.Event()
    try:
        own = worker.CALLS[7] = threading.Event()
        worker.CALLS[7] = other  # a second client registered the same id after this call was queued
        worker.submit({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "no_such_tool"}},
                      replies.append, own)
        wait_until(lambda: replies)
        worker.stop_worker()
        worker.WORKER.clear()
        assert worker.CALLS.get(7) is other, worker.CALLS
    finally:
        worker.stop_worker()
        worker.WORKER.clear()
        worker.CALLS.clear()

def test_http_timeout(tmp_path):
    """A client that stalls in the middle of its request is dropped after HTTP_TIMEOUT instead of holding a thread."""
    import socket
    import threading
    from http.server import ThreadingHTTPServer
    from metal_gpu_trace import config, http_transport
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    saved, config.HTTP_TIMEOUT = config.HTTP_TIMEOUT, 1
    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), http_transport.http_handler("t" * 32))
    finally:
        config.HTTP_TIMEOUT = saved
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        stalled = socket.create_connection(server.server_address, timeout=3)
        stalled.sendall(b"POST /mcp HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\n")
        stalled.settimeout(10)
        assert stalled.recv(10) == b"", "the server must close a stalled connection"
        stalled.close()
    finally:
        server.shutdown()
        server.server_close()

GOLDEN_MESSAGES = [
    {"method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                        "clientInfo": {"name": "t", "version": "0"}}},
    {"method": "initialize", "params": {"protocolVersion": "1999-01-01", "capabilities": {},
                                        "clientInfo": {"name": "t", "version": "0"}}},
    {"method": "tools/list"},
    {"method": "resources/list"},
    {"method": "resources/templates/list"},
    {"method": "prompts/list"},
    {"method": "prompts/get", "params": {"name": "compare-layer", "arguments": {"workload": "drawstress"}}},
    {"method": "resources/read", "params": {"uri": "metal-trace://runs/none_such"}},
    {"method": "tools/call", "params": {"name": "gpu_family", "arguments": {"name": "M3"}}},
    {"method": "tools/call", "params": {"name": "no_such_tool", "arguments": {}}},
    {"method": "no/such/method"},
    {"method": "ping"},
]
MODERN_META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
               "io.modelcontextprotocol/clientCapabilities": {}}
GOLDEN_MESSAGES += [  # the 2026-07-28 era: the version and capabilities travel in each request's _meta
    {"method": "server/discover", "params": {"_meta": MODERN_META}},
    {"method": "tools/list", "params": {"_meta": MODERN_META}},
    {"method": "tools/call", "params": {"name": "gpu_family", "arguments": {"name": "M3"}, "_meta": MODERN_META}},
    {"method": "resources/read", "params": {"uri": "metal-trace://gpu-families", "_meta": MODERN_META}},
    {"method": "resources/read", "params": {"uri": "metal-trace://runs/none_such", "_meta": MODERN_META}},
    {"method": "ping", "params": {"_meta": MODERN_META}},
    {"method": "tools/list", "params": {"_meta": {**MODERN_META, "io.modelcontextprotocol/protocolVersion": "2099-01-01"}}},
    {"method": "tools/list", "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}},
]

def test_golden_protocol(tmp_path):
    """The server answers a fixed set of messages exactly as recorded in tests/golden/protocol.json."""
    from metal_gpu_trace import config, protocol
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    saved = config.OUT
    config.OUT = tmp_path
    try:
        replies = [protocol.handle({"jsonrpc": "2.0", "id": i, **m}) for i, m in enumerate(GOLDEN_MESSAGES)]
    finally:
        config.OUT = saved
    for reply in replies:
        result = reply.get("result") or {}
        for info in (result.get("serverInfo"), (result.get("_meta") or {}).get("io.modelcontextprotocol/serverInfo")):
            if info:
                info["version"] = "<version>"
    golden("protocol", replies)

def initialize(version):
    """Returns protocol.handle's answer to an initialize that asks for `version`."""
    from metal_gpu_trace import protocol
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    return protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": version}})

def test_legacy_versions(tmp_path):
    """initialize answers a listed old version with itself and any other with the newest old one, 2025-11-25."""
    assert initialize("2025-11-25")["result"]["protocolVersion"] == "2025-11-25"
    assert initialize("1999-01-01")["result"]["protocolVersion"] == "2025-11-25"

ALLOWED_SCHEMA_KEYS = {"type", "properties", "required", "additionalProperties", "description", "items", "enum",
                       "minimum", "maximum", "default", "anyOf", "minItems", "maxItems"}

def test_schemas_are_2020_12_objects(tmp_path):
    """Every inputSchema and outputSchema is an object schema that uses only the basic keywords of JSON Schema 2020-12
    (the default dialect of MCP 2025-11-25), at every depth, and names no other dialect."""
    from metal_gpu_trace import registry
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    from metal_gpu_trace import protocol

    def check(name, schema):
        assert isinstance(schema, dict), name
        unknown = set(schema) - ALLOWED_SCHEMA_KEYS
        assert not unknown, (name, unknown)
        assert "$schema" not in schema, name
        for key, sub in schema.get("properties", {}).items():
            check(f"{name}.{key}", sub)
        if isinstance(schema.get("items"), dict):
            check(f"{name}[]", schema["items"])
        for i, sub in enumerate(schema.get("anyOf", [])):
            check(f"{name}|{i}", sub)
    for tool in protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]:
        for kind in ("inputSchema", "outputSchema"):
            assert tool[kind].get("type") == "object", (tool["name"], kind)
            check(f"{tool['name']}.{kind}", tool[kind])
    assert registry.TOOLS

MODERN_META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}}

def modern(method, params=None, mid="m", meta=MODERN_META):
    """Returns a request of the 2026-07-28 era: its _meta carries the version and the client capabilities."""
    return {"jsonrpc": "2.0", "id": mid, "method": method, "params": {**(params or {}), "_meta": meta}}

def test_discover(tmp_path):
    """server/discover answers with the supported versions, capabilities, instructions and server info, cacheable."""
    from metal_gpu_trace import protocol
    from metal_gpu_trace import metal_trace_mcp
    result = protocol.handle(modern("server/discover", mid="d"))["result"]
    assert result["resultType"] == "complete"
    assert result["supportedVersions"] == ["2026-07-28"]
    assert result["capabilities"] == {"tools": {}, "resources": {}, "prompts": {},
                                      "extensions": {"io.modelcontextprotocol/skills": {}}}
    assert result["instructions"] == metal_trace_mcp.INSTRUCTIONS
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"] == {"name": "metal-trace",
                                                                       "version": metal_trace_mcp.__version__}
    assert result["ttlMs"] == 3600000 and result["cacheScope"] == "public"

def test_modern_meta_errors(tmp_path):
    """A modern request needs its version and client capabilities in _meta; initialize always answers the old way."""
    from metal_gpu_trace import protocol
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    no_caps = {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}
    assert protocol.handle(modern("tools/list", meta=no_caps))["error"]["code"] == -32602
    future = {**MODERN_META, "io.modelcontextprotocol/protocolVersion": "2099-01-01"}
    error = protocol.handle(modern("tools/list", meta=future))["error"]
    assert error["code"] == -32022 and error["data"] == {"supported": ["2026-07-28"], "requested": "2099-01-01"}, error
    assert initialize("2026-07-28")["result"]["protocolVersion"] == "2025-11-25"
    assert protocol.era({"method": "initialize", "params": {"_meta": MODERN_META}}) == "legacy"
    assert protocol.check_modern(modern("tools/list")) is None
    for odd in ({"method": "tools/list", "params": [1]}, {"method": "tools/list", "params": {"_meta": 5}}, [1]):
        assert protocol.era(odd) == "legacy", odd

def test_modern_tools_call(tmp_path):
    """tools/call without initialize gives the same structuredContent as the old way."""
    from metal_gpu_trace import protocol
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    call = {"name": "gpu_family", "arguments": {"name": "M3"}}
    old = protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call})["result"]
    new = protocol.handle(modern("tools/call", call))["result"]
    assert new["structuredContent"] == old["structuredContent"] and new["resultType"] == "complete"

def test_modern_ping_is_gone(tmp_path):
    """ping no longer exists in the 2026-07-28 era; without the modern _meta it still answers {}."""
    from metal_gpu_trace import protocol
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    assert protocol.handle(modern("ping"))["error"]["code"] == -32601
    assert protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "ping"})["result"] == {}

def test_modern_result_fields(tmp_path):
    """Every modern result says it is complete and names the server; lists and reads add how long they may be cached;
    a missing resource is -32602 there and still -32002 the old way."""
    from metal_gpu_trace import config, protocol
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    info = {"name": "metal-trace", "version": metal_trace_mcp.__version__}
    saved, config.OUT = config.OUT, tmp_path
    (tmp_path / "r1_x.json").write_text("{}")
    try:
        cases = [("tools/list", {}, 3600000, "public"), ("prompts/list", {}, 3600000, "public"),
                 ("resources/list", {}, 3600000, "public"), ("resources/templates/list", {}, 3600000, "public"),
                 ("resources/read", {"uri": "metal-trace://runs/r1_x"}, 0, "private"),
                 ("resources/read", {"uri": "metal-trace://gpu-families"}, 3600000, "public"),
                 ("resources/read", {"uri": "metal-trace://runs/latest"}, 0, "private")]
        for method, params, ttl, scope in cases:
            result = protocol.handle(modern(method, params))["result"]
            assert (result["ttlMs"], result["cacheScope"]) == (ttl, scope), (method, params, result.keys())
            assert result["resultType"] == "complete" and result["_meta"]["io.modelcontextprotocol/serverInfo"] == info
        for method, params in (("prompts/get", {"name": "compare-layer"}),
                               ("tools/call", {"name": "gpu_family", "arguments": {"name": "M3"}})):
            result = protocol.handle(modern(method, params))["result"]
            assert result["resultType"] == "complete" and "ttlMs" not in result, (method, result.keys())
        gone = {"uri": "metal-trace://runs/none"}
        assert protocol.handle(modern("resources/read", gone))["error"]["code"] == -32602
        assert protocol.handle(modern("resources/read", {"uri": "metal-trace://nope"}))["error"]["code"] == -32602
        old = protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": gone})
        assert old["error"]["code"] == -32002
        assert protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"].keys() == {"tools"}
    finally:
        config.OUT = saved

def test_live_resources_and_resource_links(tmp_path):
    """runs/latest, project and workloads read like the other resources (not cached: they change), runs/latest is the
    newest summary, and perf_runs and perf_record add resource_link blocks after their text."""
    import json as _json
    from metal_gpu_trace import call_context, config, protocol, registry, worker
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    saved, config.OUT = config.OUT, tmp_path
    try:
        uris = [r["uri"] for r in protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "resources/list"})["result"]["resources"]]
        for uri in registry.LIVE_RESOURCES:
            assert uri in uris, uri
        gone = protocol.handle(modern("resources/read", {"uri": "metal-trace://runs/latest"}))
        assert gone["error"]["code"] == -32602, "no recording yet: not found"
        for age, name in enumerate(("old_1", "new_2")):
            (tmp_path / f"{name}.json").write_text(_json.dumps({"label": name, "gpu": {"frames": 100}}))
            os.utime(tmp_path / f"{name}.json", (1_700_000_000 + age,) * 2)
        for uri in registry.LIVE_RESOURCES:
            result = protocol.handle(modern("resources/read", {"uri": uri}))["result"]
            assert (result["ttlMs"], result["cacheScope"]) == (0, "private"), uri
            assert result["contents"][0]["uri"] == uri and result["contents"][0]["mimeType"] == "application/json"
        latest = protocol.handle({"jsonrpc": "2.0", "id": 2, "method": "resources/read",
                                  "params": {"uri": "metal-trace://runs/latest"}})["result"]["contents"][0]["text"]
        assert _json.loads(latest)["label"] == "new_2", latest
        project = protocol.handle({"jsonrpc": "2.0", "id": 3, "method": "resources/read",
                                   "params": {"uri": "metal-trace://project"}})["result"]["contents"][0]["text"]
        assert "runs" in _json.loads(project) and str(tmp_path) not in project
        assert "workloads" in _json.loads(protocol.handle({"jsonrpc": "2.0", "id": 4, "method": "resources/read",
                      "params": {"uri": "metal-trace://workloads"}})["result"]["contents"][0]["text"])
        # perf_runs: its text first (unchanged), then one link per listed run
        runs = worker.call("perf_runs", {})
        assert runs["content"][0]["type"] == "text" and _json.loads(runs["content"][0]["text"]) == runs["structuredContent"]
        links = runs["content"][1:]
        assert [(c["type"], c["uri"]) for c in links] == [("resource_link", "metal-trace://runs/new_2"),
                                                          ("resource_link", "metal-trace://runs/old_1")], links
        assert len(worker.call("perf_runs", {"fields": ["run"]})["content"]) == 3, "a cut page still links"
        assert len(worker.call("perf_runs", {"limit": 1})["content"]) == 2
        # perf_record: the run it saved; a failed record adds nothing
        original = registry.BRANCHES["perf_record"]
        registry.BRANCHES["perf_record"] = (lambda label: (setattr(call_context.RUN, "last_run", "rec_3"), {"label": label})[1],
                                            original[1], original[2])
        try:
            done = worker.call("perf_record", {"label": "rec"})
            assert [c["type"] for c in done["content"]] == ["text", "resource_link"]
            assert done["content"][1]["uri"] == "metal-trace://runs/rec_3", done
            call_context.RUN.last_run = "stale"
            failed = worker.call("perf_record", {})  # missing label: refused before it runs
            assert failed["isError"] and len(failed["content"]) == 1, failed
        finally:
            registry.BRANCHES["perf_record"] = original
            call_context.RUN.last_run = None
    finally:
        config.OUT = saved

def test_tool_shape(tmp_path):
    """Each tool repeats its title at the top level, a tool without parameters says it takes none, and the texts Claude
    Code reads stay under its 4096-character cut."""
    from metal_gpu_trace import protocol
    from metal_gpu_trace import metal_trace_mcp
    tools = protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    assert len(tools) == 15
    info = next(t for t in tools if t["name"] == "perf_setup")
    assert info["annotations"]["readOnlyHint"] is True and "action" in info["inputSchema"]["properties"], info
    for tool in tools:
        assert tool["title"] == tool["annotations"]["title"], tool["name"]
        if not tool["inputSchema"].get("properties"):
            assert tool["inputSchema"].get("additionalProperties") is False, tool["name"]
        assert len(tool["description"]) < 4096, tool["name"]
    assert len(metal_trace_mcp.INSTRUCTIONS) < 4096

def test_public_texts_say_windows_is_recorded_with_presentmon():
    """INSTRUCTIONS, the PyPI and registry descriptions and the README's two summaries name the PresentMon Windows path,
    and no text holds a user path. INSTRUCTIONS stays under 3900 bytes."""
    import re
    from metal_gpu_trace import metal_trace_mcp
    text = metal_trace_mcp.INSTRUCTIONS
    assert "PresentMon" in text and "Windows" in text, text
    assert len(text.encode("utf-8")) < 3900, len(text.encode("utf-8"))
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^description = "(.*)"$', pyproject, re.M)
    assert match, "pyproject.toml has no one-line description = \"...\""
    pypi = match.group(1)
    registry = json.loads((ROOT / "server.json").read_text(encoding="utf-8")).get("description")
    assert isinstance(registry, str), "server.json has no string description"
    assert "PresentMon" in pypi and "Windows" in pypi, pypi
    assert "PresentMon" in registry and "Windows" in registry, registry
    assert len(registry) <= 100, len(registry)  # the MCP registry's description limit
    readme = (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
    for start in ("metal-gpu-trace measures how hard", "Measures how a Wine or macOS"):
        found = [l for l in readme if l.startswith(start)]
        assert len(found) == 1, f"expected one README line starting with {start!r}, found {len(found)}"
        assert "PresentMon" in found[0] and "Windows" in found[0], found[0]
    # Xcode is a macOS requirement: the README says so next to the recording sentence and in the requirements line
    for start in ("Ask your agent to record again", "Measures how a Wine or macOS"):
        found = [l for l in readme if l.startswith(start)]
        assert len(found) == 1, f"expected one README line starting with {start!r}, found {len(found)}"
        assert "Xcode" in found[0] and "on macOS" in found[0] and "PresentMon" in found[0], found[0]
    for value in (text, pypi, registry, "\n".join(readme)):
        assert "/Users/" not in value and "/Volumes/" not in value

def hang_call(label, mid, program, token=None):
    """Returns a perf_record tools/call of `program` whose xctrace (hang_stubs) never finishes."""
    params = {"name": "perf_record", "arguments": {"label": label, "program": str(program), "seconds": 1,
                                                   "wine": "native"}}
    if token:
        params["_meta"] = {"progressToken": token}
    return {"jsonrpc": "2.0", "id": mid, "method": "tools/call", "params": params}

def stdio_cancel_run(tmp_path, cancel, token):
    """Starts the stdio server on a recording that hangs, runs `cancel(say)` to cancel calls, then stops the first
    call and closes stdin. Returns every message the server wrote, and those it wrote after a ping that follows
    the cancels (so after they were all handled)."""
    import threading
    stubs, out, program = hang_stubs(tmp_path)
    proc = subprocess.Popen([sys.executable, "-I", str(PKG / "metal_trace_mcp.py")], text=True, bufsize=1,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            cwd=tmp_path, env=dict(os.environ, METAL_TRACE_OUT=str(out), METAL_TRACE_LOG="off",
                                     PATH=f"{stubs}:{os.environ['PATH']}"))
    guard = threading.Timer(60, proc.kill)
    guard.start()

    def say(message):
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
    try:
        say(hang_call("hang", 1, program, token))
        wait_until(lambda: any(out.iterdir()))  # xctrace started: the worker is busy with call 1
        cancel(say)
        say({"jsonrpc": "2.0", "id": 99, "method": "ping"})
        before = []
        while (message := json.loads(proc.stdout.readline())).get("id") != 99:
            before.append(message)
        say({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}})
        proc.stdin.close()
        after = [json.loads(line) for line in proc.stdout.read().splitlines()]
        proc.wait(30)
    finally:
        guard.cancel()
        proc.kill()
        proc.wait()
    return before, after

def test_cancel_sends_nothing(tmp_path):
    """Cancelling a queued call writes nothing for it: no reply with its id and no progress for its token. The
    queued call is a recording: reads answer at once on reader threads, so cancelling one would be a race."""
    def cancel(say):
        say(hang_call("queued", 2, "/bin/true", "p2"))
        say({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 2}})
    before, after = stdio_cancel_run(tmp_path, cancel, "p1")
    for message in before + after:
        assert message.get("id") != 2, message
        assert message.get("params", {}).get("progressToken") != "p2", message

def test_cancel_running_sends_nothing(tmp_path):
    """Cancelling the running call writes no reply for it and no progress after the cancel."""
    def cancel(say):
        say({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}})
    before, after = stdio_cancel_run(tmp_path, cancel, "p1")
    for message in before + after:
        assert message.get("id") != 1, message
    assert not [m for m in after if m.get("method") == "notifications/progress"], after

@contextlib.contextmanager
def local_http(tmp_path):
    """Serves POST /mcp in this process on a free port, with a recording that hangs (hang_stubs). Yields the server:
    .url_port, .token, .out, .program, .errors (exceptions its handler threads raised), .replies (what its handlers
    wrote, as (status, body)) and .finished (released once per connection the server is done with)."""
    import threading
    from http.server import ThreadingHTTPServer
    from metal_gpu_trace import config, http_transport, worker
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    stubs, out, program = hang_stubs(tmp_path)
    token = "t" * 32
    base = http_transport.http_handler(token)

    class Spy(base):
        def reply(self, code, body=None, kind="application/json"):
            self.server.replies.append((code, body))
            return super().reply(code, body, kind)

    class Server(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            self.errors.append(sys.exc_info()[1])

        def shutdown_request(self, request):
            super().shutdown_request(request)
            self.finished.release()

    server = Server(("127.0.0.1", 0), Spy)
    server.errors, server.replies, server.finished = [], [], threading.Semaphore(0)
    server.token, server.out, server.program, server.port = token, out, program, server.server_address[1]
    saved = config.OUT, os.environ["PATH"], os.environ.get("METAL_TRACE_LOG")
    saved_paths = config.READ, config.BASELINES  # tools read baselines from these, not from OUT
    config.OUT, os.environ["PATH"], os.environ["METAL_TRACE_LOG"] = out, f"{stubs}:{saved[1]}", "off"
    config.READ, config.BASELINES = [out], out / "baselines.json"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server
    finally:
        for call_id in list(worker.CALLS):
            worker.cancel_call(call_id)
            wait_until(lambda: not worker.CALLS, timeout=10)
        server.shutdown()
        server.server_close()
        config.OUT, os.environ["PATH"] = saved[:2]
        config.READ, config.BASELINES = saved_paths
        os.environ.pop("METAL_TRACE_LOG") if saved[2] is None else os.environ.__setitem__("METAL_TRACE_LOG", saved[2])

def http_post(server, body, headers=None, method="POST"):
    """Sends `body` to the server and returns (status, parsed body or None, response headers)."""
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=30)
    conn.request(method, "/mcp", json.dumps(body) if body is not None else None,
                 {"Content-Type": "application/json", "Authorization": f"Bearer {server.token}", **(headers or {})})
    response = conn.getresponse()
    data = response.read()
    conn.close()
    try:
        return response.status, json.loads(data) if data else None, response
    except ValueError:  # an error page that is not JSON
        return response.status, None, response

def modern_headers(method, name=None, version="2026-07-28"):
    """Returns the request headers the 2026-07-28 Streamable HTTP transport requires."""
    return {"MCP-Protocol-Version": version, "Mcp-Method": method, **({"Mcp-Name": name} if name else {})}

def test_http_legacy_cancel_keeps_reply(tmp_path):
    """Over HTTP the cancelled POST still gets an answer (the old era has no other way to end it): 200 with an isError
    result that says cancelled. This is the documented deviation from the SHOULD of not answering."""
    import threading
    from metal_gpu_trace import worker
    with local_http(tmp_path) as server:
        result = []
        call = hang_call("hang", 7, server.program)
        thread = threading.Thread(target=lambda: result.append(http_post(server, call)))
        thread.start()
        wait_until(lambda: any(server.out.iterdir()))
        cancel = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}}
        assert http_post(server, cancel)[:2] == (202, None)
        thread.join(30)
        code, reply, _ = result[0]
        assert code == 200 and reply["result"]["isError"] and "cancelled" in reply["result"]["content"][0]["text"], reply
        assert not worker.CALLS and not worker.CANCELLED, (worker.CALLS, worker.CANCELLED)

@slow
def test_http_close_cancels(tmp_path):
    """A modern client that closes its connection cancels the call within a second or two, and the server writes
    nothing back."""
    import socket
    from metal_gpu_trace import worker
    with local_http(tmp_path) as server:
        call = hang_call("hang", "c1", server.program)
        call["params"]["_meta"] = MODERN_META
        body = json.dumps(call).encode()
        head = (f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{server.port}\r\nAuthorization: Bearer {server.token}\r\n"
                f"Content-Type: application/json\r\nMCP-Protocol-Version: 2026-07-28\r\nMcp-Method: tools/call\r\n"
                f"Mcp-Name: perf_record\r\nContent-Length: {len(body)}\r\n\r\n").encode()
        sock = socket.create_connection(("127.0.0.1", server.port), timeout=5)
        sock.sendall(head + body)
        wait_until(lambda: any(server.out.iterdir()))  # the recording started
        sock.close()
        wait_until(lambda: "c1" not in worker.CALLS, timeout=10)  # poll, stop and clean-up, with room for a slow CI
        assert server.finished.acquire(timeout=5), "the handler thread must end"
        assert server.replies == [] and server.errors == [], (server.replies, server.errors)
        wait_until(lambda: not worker.CANCELLED)  # emptied just after the reply is out

def test_http_legacy_headers(tmp_path):
    """The old era checks MCP-Protocol-Version when it is sent: an unknown one is a 400, none is taken as 2025-03-26."""
    with local_http(tmp_path) as server:
        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        assert http_post(server, ping, {"MCP-Protocol-Version": "1999-01-01"})[0] == 400
        assert http_post(server, ping)[:2] == (200, {"jsonrpc": "2.0", "id": 1, "result": {}})
        assert http_post(server, ping, {"MCP-Protocol-Version": "2025-11-25"})[0] == 200
        assert http_post(server, ping, {"MCP-Protocol-Version": "2026-07-28"})[0] == 400, "a modern version needs _meta"

def test_http_modern_headers(tmp_path):
    """A modern POST needs MCP-Protocol-Version and Mcp-Method that match its body, and Mcp-Name on tools/call,
    prompts/get and resources/read: a failure is 400 -32020, an unknown version 400 -32022, an unknown method 404."""
    import base64
    with local_http(tmp_path) as server:
        def post(method, params=None, headers=None, meta=MODERN_META):
            body = modern(method, params, meta=meta)
            return http_post(server, body, headers)
        ok = modern_headers("tools/list")
        assert post("tools/list", headers=ok)[0] == 200
        for missing in ("MCP-Protocol-Version", "Mcp-Method"):
            status, reply, _ = post("tools/list", headers={k: v for k, v in ok.items() if k != missing})
            assert (status, reply["error"]["code"]) == (400, -32020), missing
        for bad in ({"Mcp-Method": "tools/call"}, {"MCP-Protocol-Version": "2025-11-25"}):
            status, reply, _ = post("tools/list", headers={**ok, **bad})
            assert (status, reply["error"]["code"]) == (400, -32020), bad
        call = {"name": "gpu_family", "arguments": {"name": "M3"}}
        named = modern_headers("tools/call", "gpu_family")
        assert post("tools/call", call, named)[0] == 200
        assert post("tools/call", call, modern_headers("tools/call", "=?base64?" + base64.b64encode(b"gpu_family").decode() + "?="))[0] == 200, "Base64 sentinel"
        for headers in (modern_headers("tools/call"), modern_headers("tools/call", "other"),
                        modern_headers("tools/call", "=?base64?!!!?=")):
            status, reply, _ = post("tools/call", call, headers)
            assert (status, reply["error"]["code"]) == (400, -32020), headers
        prompt = {"name": "compare-layer"}
        assert post("prompts/get", prompt, modern_headers("prompts/get", "compare-layer"))[0] == 200
        for headers in (modern_headers("prompts/get"), modern_headers("prompts/get", "x")):
            assert post("prompts/get", prompt, headers)[1]["error"]["code"] == -32020
        read = {"uri": "metal-trace://gpu-families"}
        assert post("resources/read", read, modern_headers("resources/read", "metal-trace://gpu-families"))[0] == 200
        for headers in (modern_headers("resources/read"), modern_headers("resources/read", "metal-trace://x")):
            assert post("resources/read", read, headers)[1]["error"]["code"] == -32020
        future = {**MODERN_META, "io.modelcontextprotocol/protocolVersion": "2099-01-01"}
        status, reply, _ = post("tools/list", headers=modern_headers("tools/list", version="2099-01-01"), meta=future)
        assert status == 400 and reply["error"]["code"] == -32022, reply
        assert reply["error"]["data"] == {"supported": ["2026-07-28"], "requested": "2099-01-01"}
        for method in ("no/such/method", "ping"):
            status, reply, _ = post(method, headers=modern_headers(method))
            assert (status, reply["error"]["code"]) == (404, -32601), method
        discover = {"jsonrpc": "2.0", "id": 1, "method": "server/discover"}  # no params, so no _meta to match
        assert http_post(server, discover, modern_headers("server/discover"))[1]["error"]["code"] == -32020
        assert http_post(server, {"jsonrpc": "2.0", "id": 1, "method": "ping"}, modern_headers("ping"))[0] == 400, \
            "an old-era body is held to the old versions, which 2026-07-28 is not"
        notification = {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {"_meta": MODERN_META}}
        assert http_post(server, notification)[0] == 202, "the spec defines no header rules for a modern notification"

def test_http_delete_is_405(tmp_path):
    """DELETE (the old way to end a session) is 405 Method Not Allowed, not 501."""
    with local_http(tmp_path) as server:
        assert http_post(server, None, method="DELETE")[0] == 405

def test_http_notification_202_empty(tmp_path):
    """A notification is answered 202 with an empty body: Content-Length 0 and no Content-Type."""
    with local_http(tmp_path) as server:
        status, body, response = http_post(server, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert (status, body) == (202, None)
        assert response.getheader("Content-Length") == "0" and response.getheader("Content-Type") is None

def test_tool_descriptions_have_no_indent(tmp_path):
    """No line of a tool description starts with whitespace, whatever the Python (before 3.13 docstrings keep their
    indent)."""
    from metal_gpu_trace import protocol
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    for tool in protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]:
        assert not any(line[:1].isspace() for line in tool["description"].splitlines()), tool["name"]


def test_tool_descriptions_name_a_neighbour_each_action_and_the_return():
    """An agent picks between close tools from the descriptions alone: each one names another public tool to use
    instead, every action of a merged tool, and what it returns."""
    from metal_gpu_trace import protocol, registry
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    tools = protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    names = {t["name"] for t in tools}
    for tool in tools:
        text = tool["description"]
        others = {n for n in names - {tool["name"]} if re.search(rf"\b{n}\b", text)}
        assert others, f"{tool['name']} names no neighbouring tool"
        assert re.search(r"\b[Rr]eturns\b", text), f"{tool['name']} does not say what it returns"
        for action in registry.MERGED.get(tool["name"], {}).get("actions", ()):
            assert f"action={action}" in text, f"{tool['name']} does not describe action={action}"


def test_every_tool_parameter_has_a_description():
    """Every property of every tool's inputSchema says what it is: a client reads the schema, not the docstring."""
    from metal_gpu_trace import protocol
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    for tool in protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]:
        for key, prop in tool["inputSchema"].get("properties", {}).items():
            assert prop.get("description", "").strip(), f"{tool['name']}: {key} has no description"


def test_http_cancel_hits_its_own_call():
    """Two HTTP clients may send the same JSON-RPC id. Closing A's connection stops A's running call and leaves B's
    queued call with that id alone: cancellation follows the call, not its id."""
    import threading
    import time
    from metal_gpu_trace import call_context, metal_trace_mcp, recording, registry, worker  # noqa: F401  (configures worker)
    from support import wait_until
    runs = []

    def tool():
        runs.append(1)
        if len(runs) == 1:  # A: runs until cancelled
            deadline = time.monotonic() + 5
            while not call_context.cancelled() and time.monotonic() < deadline:
                time.sleep(0.01)
        return {"cancelled": call_context.cancelled()}

    registry.TOOLS["same_id"] = (tool, {"type": "object"}, {})
    replies = {}
    try:
        events = {}
        for side in ("a", "b"):
            message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "same_id", "arguments": {}}}
            events[side] = (message, threading.Event())
            worker.CALLS[1] = events[side][1]
            worker.submit(message, lambda reply, side=side: replies.__setitem__(side, reply), events[side][1])
            if side == "a":
                wait_until(lambda: runs)
        worker.cancel_item(*events["a"])
        wait_until(lambda: len(replies) == 2, timeout=10)
    finally:
        del registry.TOOLS["same_id"]
        worker.CALLS.pop(1, None)
    assert replies["a"]["result"]["structuredContent"] == {"cancelled": True}, replies
    assert replies["b"]["result"]["structuredContent"] == {"cancelled": False}, replies


def test_worker_survives_a_failing_reply():
    """A reply callback that raises (a client gone mid-write) is logged and the worker thread goes on with the next
    call instead of dying and leaving every later call queued for ever."""
    from metal_gpu_trace import metal_trace_mcp, registry, worker  # noqa: F401  (configures worker)
    from support import wait_until
    registry.TOOLS["quick"] = (lambda: {}, {"type": "object"}, {})
    got = []
    try:
        def broken(reply):
            raise BrokenPipeError("client gone")
        for i, reply in enumerate((broken, got.append)):
            worker.submit({"jsonrpc": "2.0", "id": f"r{i}", "method": "tools/call",
                           "params": {"name": "quick", "arguments": {}}}, reply)
        wait_until(lambda: got, timeout=10)
    finally:
        del registry.TOOLS["quick"]
    assert got[0]["id"] == "r1", got


def test_cancel_item_takes_a_queued_call_out():
    """cancel_item on a queued call takes it out of the queue unanswered (its HTTP client is gone) and leaves the
    CALLS entry of another client that uses the same id."""
    import threading
    from metal_gpu_trace import metal_trace_mcp, registry, worker  # noqa: F401  (configures worker)
    from support import wait_until
    gate, started = threading.Event(), threading.Event()
    registry.TOOLS["gate"] = (lambda: started.set() or gate.wait(10) and {}, {"type": "object"}, {})
    replies = []
    try:
        worker.submit({"jsonrpc": "2.0", "id": "g", "method": "tools/call", "params": {"name": "gate", "arguments": {}}},
                      replies.append)
        wait_until(started.is_set)
        queued = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "gate", "arguments": {}}}
        mine, other = threading.Event(), threading.Event()
        worker.submit(queued, replies.append, mine)
        worker.CALLS[7] = other  # a second client sent id 7 after this one
        worker.cancel_item(queued, mine)
        assert all(item is None or item[0] is not queued for item in worker.QUEUE), worker.QUEUE
        assert worker.CALLS.get(7) is other and mine.is_set() and not other.is_set()
        gate.set()
        wait_until(lambda: replies, timeout=10)
    finally:
        gate.set()
        del registry.TOOLS["gate"]
        worker.CALLS.pop(7, None)
    assert [r["id"] for r in replies] == ["g"], replies


def test_bad_arguments_vs_internal():
    """A call that breaks the tool's schema (an unknown or a missing argument) is `bad arguments`; a TypeError raised
    inside a tool is an internal error, not the client's fault."""
    from metal_gpu_trace import metal_trace_mcp, registry, worker  # noqa: F401  (configures worker)

    def text(result):
        assert result["isError"], result
        return result["content"][0]["text"]
    assert text(worker.call("gpu_family", {"nombre": "M3"})).startswith("bad arguments: unknown argument nombre")
    assert text(worker.call("gpu_family", {})).startswith("bad arguments: missing argument name")
    registry.TOOLS["broken"] = (lambda: None + 1, {"type": "object"}, {})
    try:
        assert text(worker.call("broken", {})) == "internal error: TypeError"
    finally:
        del registry.TOOLS["broken"]


def test_envelope():
    """Each message is classified before it is dispatched: a request needs jsonrpc 2.0 and a string method (else
    -32600), a response from the client is ignored without a reply."""
    from metal_gpu_trace import protocol
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    for bad in ({"jsonrpc": "2.0", "id": 1}, {"jsonrpc": "2.0", "id": 1, "method": 5}, {"id": 1, "method": "ping"},
                {"jsonrpc": "1.0", "id": 1, "method": "ping"}):
        reply = protocol.handle(bad)
        assert reply["error"]["code"] == -32600 and reply["id"] == 1, (bad, reply)
    assert protocol.handle({"jsonrpc": "2.0", "id": 1, "result": {}}) is None
    assert protocol.handle({"jsonrpc": "2.0", "id": 1, "error": {"code": -1, "message": "x"}}) is None
    assert protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "ping"}) == {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert protocol.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_http_unreadable_body_is_a_parse_error(tmp_path):
    """A body that is not UTF-8, or nests so deep that the parser gives up, is answered 400 with -32700, and no
    exception reaches the handler thread (which would print a traceback)."""
    import http.client
    with local_http(tmp_path) as server:
        for body in (b'{"jsonrpc": "2.0", "id": 1, "method": "\xff\xfe"}', b"[" * 100000 + b"]" * 100000):
            conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=30)
            conn.request("POST", "/mcp", body, {"Authorization": f"Bearer {server.token}"})
            response = conn.getresponse()
            reply = json.loads(response.read())
            conn.close()
            # Python 3.15's parser reads any depth: its answer is then an ordinary -32600 for a message that is a list
            code = -32700 if response.status == 400 else -32600
            assert response.status in (200, 400) and reply["error"]["code"] == code and reply["id"] is None, (response.status, reply)
            assert response.status == 400 or body.startswith(b"["), "an unreadable body must not get past the parser"
        assert not server.errors, server.errors


def test_prompt_dispatch():
    """prompts/get renders the prompt it is asked for, not always compare-layer, and prompts/list does not show the
    render function."""
    from metal_gpu_trace import prompts, protocol
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    prompts.PROMPTS["t"] = {"description": "t", "arguments": [], "render": lambda: "T"}
    try:
        got = protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "prompts/get", "params": {"name": "t"}})["result"]
        assert got["description"] == "t" and got["messages"][0]["content"]["text"] == "T", got
        listed = protocol.handle({"jsonrpc": "2.0", "id": 2, "method": "prompts/list"})["result"]["prompts"]
        assert {p["name"] for p in listed} == {"compare-layer", "diagnose-stutter", "bisect-regression", "triage-regression", "audit-bgfx",
                                           "setup-ci-gate", "t"} and all("render" not in p for p in listed), listed
        assert "Compare drawstress" in protocol.handle(
            {"jsonrpc": "2.0", "id": 3, "method": "prompts/get", "params": {"name": "compare-layer"}}
        )["result"]["messages"][0]["content"]["text"]
    finally:
        del prompts.PROMPTS["t"]


def test_http_reply_broken_pipe():
    """A client that closed its connection before the reply is written costs one log line, not an exception."""
    from metal_gpu_trace import http_transport, logs
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)

    class Gone:
        def write(self, data):
            raise BrokenPipeError(32, "Broken pipe")

        def flush(self):
            pass
    handler_class = http_transport.http_handler("t" * 32)
    handler = handler_class.__new__(handler_class)  # no socket: only wfile is used
    handler.wfile, handler.request_version, handler.requestline, handler.command = Gone(), "HTTP/1.1", "POST /mcp HTTP/1.1", "POST"
    seen, real = [], logs.log
    logs.log = seen.append
    try:
        assert handler.reply(200, {}) is None
    finally:
        logs.log = real
    assert seen == ["client closed the connection"], seen


def test_instructions_spacing():
    """The text clients read on connecting has a space after each full stop: no `browser.trace_tables`."""
    import re
    from metal_gpu_trace import metal_trace_mcp
    assert not re.search(r"[a-z]\.(trace|perf|capture|gpu|workload)_", metal_trace_mcp.INSTRUCTIONS)


def test_http_modern_notification_without_meta(tmp_path):
    """A notification under the 2026-07-28 header but without _meta gets 202: the spec puts _meta on requests only and
    defines no header rules for notifications. A request without _meta under that header is still refused (400)."""
    with local_http(tmp_path) as server:
        notification = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 99}}
        assert http_post(server, notification, {"MCP-Protocol-Version": "2026-07-28"})[:2] == (202, None)
        assert http_post(server, {"jsonrpc": "2.0", "id": 1, "method": "ping"},
                         {"MCP-Protocol-Version": "2026-07-28"})[0] == 400


def test_http_close_spares_another_client_with_the_same_id(tmp_path):
    """Two clients over HTTP use the same id: A's recording runs, B's call waits in the queue. A closes its connection;
    A's call stops and B still gets 200 with its own result."""
    import socket
    import threading
    from metal_gpu_trace import worker
    with local_http(tmp_path) as server:
        call = hang_call("hang", "same", server.program)
        call["params"]["_meta"] = MODERN_META
        body = json.dumps(call).encode()
        head = (f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{server.port}\r\nAuthorization: Bearer {server.token}\r\n"
                f"Content-Type: application/json\r\nMCP-Protocol-Version: 2026-07-28\r\nMcp-Method: tools/call\r\n"
                f"Mcp-Name: perf_record\r\nContent-Length: {len(body)}\r\n\r\n").encode()
        sock = socket.create_connection(("127.0.0.1", server.port), timeout=5)
        sock.sendall(head + body)
        wait_until(lambda: any(server.out.iterdir()))  # A's recording started
        # perf_baseline is not read-only, so it waits behind the recording as a recording would (reads do not wait)
        b_call = modern("tools/call", {"name": "perf_baseline", "arguments": {}})
        b_call["id"] = "same"
        result = []
        thread = threading.Thread(target=lambda: result.append(
            http_post(server, b_call, modern_headers("tools/call", "perf_baseline"))))
        thread.start()
        wait_until(lambda: len(worker.QUEUE) > 0)  # B waits behind A
        sock.close()
        thread.join(30)
        status, reply, _ = result[0]
        assert status == 200 and not reply["result"].get("isError"), reply
        assert reply["result"]["structuredContent"] == {"baselines": []}, reply


def test_tool_schemas_match_signatures(tmp_path):
    """Every argument a tool function names is in its inputSchema (tools/call refuses names the schema lacks, so a
    missing one would break calls that used to work), every argument without a default is required, and a schema
    name the function does not take only appears when the function forwards **kwargs."""
    import inspect
    from metal_gpu_trace import registry
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    for name, (function, schema, _) in registry.BRANCHES.items():
        parameters = inspect.signature(function).parameters.values()
        named = {p.name: p for p in parameters if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)}
        forwards = any(p.kind == p.VAR_KEYWORD for p in parameters)
        properties, required = set(schema.get("properties", {})), set(schema.get("required", []))
        assert set(named) <= properties, (name, set(named) - properties)
        assert {n for n, p in named.items() if p.default is p.empty} <= required, name
        assert forwards or properties <= set(named), (name, properties - set(named))


def test_arguments_must_be_an_object(tmp_path):
    """tools/call with arguments that are not an object is a bad call, not a server fault."""
    from metal_gpu_trace import protocol
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    for arguments in (5, ["name"], "M3"):
        reply = protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": "gpu_family", "arguments": arguments}})
        assert reply["result"]["isError"], arguments
        assert "bad arguments: arguments must be an object" in reply["result"]["content"][0]["text"], reply


def test_http_modern_cancel_notification_cancels_nothing(tmp_path):
    """Under the 2026-07-28 header a client cancels by closing its connection, so a notifications/cancelled is
    accepted (202) and ignored: it cannot stop another client's call that shares the id."""
    import threading
    with local_http(tmp_path) as server:
        result = []
        call = hang_call("hang", 8, server.program)
        thread = threading.Thread(target=lambda: result.append(http_post(server, call)))
        thread.start()
        wait_until(lambda: any(server.out.iterdir()))
        cancel = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 8}}
        assert http_post(server, cancel, {"MCP-Protocol-Version": "2026-07-28"})[:2] == (202, None)
        from metal_gpu_trace import worker
        assert 8 not in worker.CANCELLED and not worker.CALLS[8].is_set(), "the old-era call goes on"
        worker.cancel_call(8)
        thread.join(30)


def test_experiments_refuse_label(tmp_path):
    """perf_ab, perf_cold_warm and perf_sweep name their runs themselves: a label they used to drop silently is now an
    unknown argument, refused before anything records."""
    from metal_gpu_trace import protocol
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    for tool, arguments in (("perf_ab", {"name": "t", "env_a": "", "env_b": "X=1"}), ("perf_cold_warm", {"name": "t"}),
                            ("perf_sweep", {"name": "t", "variable": "dim", "values": [1, 2]})):
        reply = protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": tool, "arguments": {**arguments, "label": "x"}}})
        assert "bad arguments: unknown argument label" in reply["result"]["content"][0]["text"], (tool, reply)


def test_capabilities_alone_make_a_modern_request(tmp_path):
    """A request whose _meta holds the client capabilities but no version is a modern request that lacks its version:
    -32602, not an old-era request served as usual."""
    from metal_gpu_trace import protocol
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    reply = protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list",
                             "params": {"_meta": {"io.modelcontextprotocol/clientCapabilities": {}}}})
    assert reply["error"]["code"] == -32602, reply


def test_broken_project_file_is_explained_not_ignored(tmp_path):
    """With a broken metal-gpu-trace.json the server still starts and lists its tools, and every tool call, every run
    resource and the HTTP endpoint answer with what is wrong in the file instead of reading ./perf-runs."""
    import http.client
    import socket
    import time
    (tmp_path / "metal-gpu-trace.json").write_text('{"name": "m", "runs": "r", "folder": "x"}')
    (tmp_path / "perf-runs").mkdir()
    (tmp_path / "perf-runs" / "a.json").write_text("{}")
    env = dict(os.environ, METAL_TRACE_LOG="off", HOME=str(tmp_path / "h"))
    env.pop("METAL_TRACE_OUT", None)
    messages = [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "perf_runs", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "metal-trace://runs/a"}}]
    proc = subprocess.run([sys.executable, "-I", str(PKG / "metal_trace_mcp.py")], input="".join(
        json.dumps(m) + "\n" for m in messages), capture_output=True, text=True, timeout=60, cwd=tmp_path, env=env)
    replies = {r["id"]: r for r in map(json.loads, proc.stdout.splitlines())}
    assert replies[1]["result"]["tools"], replies[1]
    assert replies[2]["result"]["isError"] and "folder" in replies[2]["result"]["content"][0]["text"], replies[2]
    assert "folder" in replies[3]["error"]["message"], replies[3]
    assert str(tmp_path) not in proc.stdout
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    token = "t" * 32
    server = subprocess.Popen([sys.executable, "-I", str(PKG / "metal_trace_mcp.py"), "--http", "--port", str(port)],
                              cwd=tmp_path, env=dict(env, METAL_TRACE_TOKEN=token), stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                conn.request("POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                                                         "params": {"name": "perf_runs", "arguments": {}}}),
                             {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
                reply = conn.getresponse()
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise AssertionError("the HTTP server did not start")
        body = json.loads(reply.read())
        assert reply.status == 200 and body["result"]["isError"] and "folder" in body["result"]["content"][0]["text"], (reply.status, body)
    finally:
        server.kill()
        server.wait()


def test_stdio_invalid_utf8_is_a_parse_error_and_the_server_keeps_serving(tmp_path):
    """A line that is not UTF-8 gets -32700 like on HTTP, and the next line is still served (it used to end the server)."""
    ping = json.dumps({"jsonrpc": "2.0", "id": 5, "method": "ping"}).encode() + b"\n"
    proc = subprocess.run([sys.executable, "-I", str(PKG / "metal_trace_mcp.py")], input=b"\xff\xfe\n" + ping,
                          capture_output=True, cwd=tmp_path, timeout=30,
                          env=dict(os.environ, METAL_TRACE_OUT=str(tmp_path / "runs")))
    replies = [json.loads(line) for line in proc.stdout.decode().splitlines() if line.strip()]
    assert [r.get("error", {}).get("code") for r in replies] == [-32700, None] and replies[1]["id"] == 5, (replies, proc.stderr)


def _call_fields(tmp_path, name, arguments):
    """Returns worker.call's answer for `name` with `arguments`, with the runs folder in `tmp_path`."""
    from metal_gpu_trace import config, metal_trace_mcp, worker  # noqa: F401  (metal_trace_mcp configures the worker)
    saved = config.OUT
    config.OUT = tmp_path
    try:
        return worker.call(name, arguments)
    finally:
        config.OUT = saved


def test_fields_projects_a_summary(tmp_path):
    """`fields` keeps only the dotted paths asked for, in structuredContent and in the text alike, and a path that is
    not there is named in _meta without touching the body."""
    full = _call_fields(tmp_path, "perf_setup", {"action": "gpu_family", "name": "M1 Pro"})
    result = _call_fields(tmp_path, "perf_setup", {"action": "gpu_family", "name": "M1 Pro", "fields": ["family", "limits.texture_2d_px", "nope.x"]})
    assert result["structuredContent"] == {"family": "Apple7", "limits": {"texture_2d_px": 16384}}
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    assert result["_meta"] == {"fields_missing": ["nope.x"]}
    assert "_meta" not in full and len(full["structuredContent"]) > 2
    whole = _call_fields(tmp_path, "perf_setup", {"action": "gpu_family", "name": "M1 Pro", "fields": ["limits"]})
    assert whole["structuredContent"] == {"limits": full["structuredContent"]["limits"]}
    assert _call_fields(tmp_path, "perf_setup", {"action": "gpu_family", "name": "M1 Pro", "fields": []}) == full  # empty: everything


def test_fields_projects_inside_pages(tmp_path):
    """On a paged tool `fields` cuts each row and keeps total, offset, rows and next_offset."""
    for i in range(3):
        (tmp_path / f"run{i}_x.json").write_text(json.dumps({"gpu": {"frames": 100 * i}}))
    result = _call_fields(tmp_path, "perf_runs", {"limit": 2, "fields": ["run", "frames", "gone"]})
    page = result["structuredContent"]
    assert {"total", "offset", "rows", "next_offset"} <= set(page) and page["total"] == 3 and page["next_offset"] == 2
    assert page["rows"] == [{"run": "run2_x", "frames": 200}, {"run": "run1_x", "frames": 100}]
    assert json.loads(result["content"][0]["text"]) == page
    assert result["_meta"] == {"fields_missing": ["gone"]}
    # only the page keys: every row is empty, and the page still answers
    assert _call_fields(tmp_path, "perf_runs", {"fields": ["total"]})["structuredContent"]["rows"] == [{}] * 3


def test_fields_is_checked_before_the_tool(tmp_path):
    """`fields` is not an argument of the tool, so it passes check_arguments; a wrong type is a clear error, and
    other unknown arguments are still refused."""
    for bad in ("run", [1], ["a", ""], {"a": 1}):
        result = _call_fields(tmp_path, "perf_runs", {"fields": bad})
        assert result["isError"] and "fields" in result["content"][0]["text"], result
    result = _call_fields(tmp_path, "project_info", {"fields": ["project"]})  # a tool with no properties
    assert not result.get("isError"), result
    assert _call_fields(tmp_path, "perf_runs", {"fields": ["run"], "bad": 1})["isError"]


def test_fields_in_tools_list_and_output_schema(tmp_path):
    """Every tool declares `fields` in tools/list (none closes its schema without it), and the outputSchema holds
    with and without `fields`."""
    from metal_gpu_trace import metal_trace_mcp, protocol, registry, tool_schemas  # noqa: F401
    tools = protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    assert len(tools) == len(registry.TOOLS)
    for tool in tools:
        field = tool["inputSchema"]["properties"]["fields"]
        assert field["type"] == "array" and field["items"] == {"type": "string"}, tool["name"]
        assert "fields" not in tool["inputSchema"].get("required", ())
    (tmp_path / "run0_x.json").write_text(json.dumps({"gpu": {"frames": 1}}))
    for arguments in ({}, {"fields": ["run"]}, {"fields": ["nope"]}):
        page = _call_fields(tmp_path, "perf_runs", arguments)["structuredContent"]
        assert set(tool_schemas.PAGED["required"]) <= set(page), page


def test_tools_list_stays_short():
    """tools/list is what every client reads on connect, in every session. The limit is a budget, not a record: a new
    argument or action frees its characters elsewhere, and raising the limit needs the owner's decision (shorter
    descriptions save context but can lower the directory's description score)."""
    from metal_gpu_trace import metal_trace_mcp, protocol  # noqa: F401
    tools = protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    # 45 186 characters before fields; 31 546 with it; 33 072 once trace_query took the tables-file filters (+1 526): a
    # budget, so a new argument has to earn its characters; 33 466 with fingerprint_paths on two tools, 33 652 with
    # perf_sweep's metric (+186); 34 891 with the new
    # tool screenshots_check (+1 239, about what one tool costs); 35 787 with wine_log_census (+896); 36 126 with the disk and tier advice moved here from
    # the server instructions (-807 bytes there, +339 here); 36 845 with latest/prev,
    # the perf_runs filters and perf_attach's wait_s (+719); 37 377 with the tool
    # perf_doctor (+532); 40 338 with the output schemas of perf_compare, perf_diagnose, perf_check and perf_gate (+2 961: the
    # keys each really returns, so an agent reads them before the first call)
    size = len(json.dumps(tools, ensure_ascii=False))
    assert size <= 40900, f"tools/list is {size} characters, over its budget of 40 900: free characters elsewhere"  # 40 852 with perf_check noise; 40 797 with screenshots_check grid_cells; 40 603 with perf_diagnose incidents and soak; 46 035 before F8; 31 489 after merging 30 tools into 14; 32 970 with perf_runs_delete; 39 696 with each tool's neighbours, limits and return (F10); 39 982 with mismatch and equivalence (F14); 40 243 with memory_faults


def test_fields_cuts_a_big_answer_before_the_size_limit(tmp_path):
    """An answer over MAX_TEXT is refused as it is but fits once `fields` cuts it; a cut that leaves an object empty
    answers {} instead of dropping it."""
    from metal_gpu_trace import config
    for i in range(30):
        (tmp_path / f"run{i:02d}_x.json").write_text(json.dumps({"gpu": {"frames": i}, "program": "p" * 200}))
    saved = config.MAX_TEXT
    config.MAX_TEXT = 2000
    try:
        refused = _call_fields(tmp_path, "perf_runs", {"limit": 30})
        cut = _call_fields(tmp_path, "perf_runs", {"limit": 30, "fields": ["run"]})
    finally:
        config.MAX_TEXT = saved
    assert refused["isError"] and "smaller page" in refused["content"][0]["text"]
    assert not cut.get("isError") and len(cut["structuredContent"]["rows"]) == 30
    empty = _call_fields(tmp_path, "perf_setup", {"action": "gpu_family", "name": "M1 Pro", "fields": ["limits.nope"]})
    assert empty["structuredContent"] == {} and empty["_meta"] == {"fields_missing": ["limits.nope"]}


def test_fields_keeps_a_null_value_and_reports_only_missing_paths():
    from metal_gpu_trace import worker
    # null means "not measured" in a summary: it is a present field, not a missing one
    summary = {"common": {"frame_pacing": {"fps": 60, "low": None}}}
    cut, missing = worker.cut(summary, ["common.frame_pacing.low", "common.frame_pacing.nope"])
    assert cut == {"common": {"frame_pacing": {"low": None}}}
    assert missing == ["common.frame_pacing.nope"]
    page = {"rows": [{"a": None, "b": 1}, {"b": 2}], "total": 2}
    cut, missing = worker.cut(page, ["a"], paged=True)
    assert cut == {"rows": [{"a": None}, {}], "total": 2}
    assert missing == []


def test_instructions_stay_under_3200_bytes_and_keep_the_usage_rules():
    """Clients read INSTRUCTIONS on connect: it stays under 3 200 bytes and keeps the four rules every run depends on."""
    from metal_gpu_trace import metal_trace_mcp
    text = metal_trace_mcp.INSTRUCTIONS
    assert len(text.encode()) < 3200, len(text.encode())
    for rule in ("One recording runs at a time", "30 s or more", "100 frames or more", "repeat a run before calling"):
        assert rule in text, rule


def test_f8_public_tools_list_has_15_names():
    """tools/list exposes exactly the 14 merged public tools and perf_runs_delete."""
    from metal_gpu_trace import metal_trace_mcp, protocol  # noqa: F401
    tools = protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    names = [t["name"] for t in tools]
    expected = [
        "perf_record", "perf_baseline", "perf_experiment", "perf_install", "perf_setup",
        "perf_runs", "perf_runs_delete", "perf_compare", "perf_check", "perf_diagnose", "trace_query",
        "capture_read", "perf_export_trace", "screenshots_check", "wine_log_census",
    ]
    assert sorted(names) == sorted(expected), names


def test_f8_route_all_30_old_names_and_deprecated_meta(tmp_path):
    """Every one of the 30 old names routes to itself; old names carry _meta.deprecated, public names do not."""
    from metal_gpu_trace import metal_trace_mcp, protocol, registry  # noqa: F401
    old_names = [
        "perf_record", "perf_baseline_record", "perf_sweep", "perf_ab", "perf_cold_warm",
        "perf_attach", "perf_doctor", "project_info", "perf_runs", "perf_compare",
        "perf_matrix", "perf_baseline", "perf_check", "perf_export_trace", "perf_gate",
        "perf_history", "perf_diagnose", "perf_memory_breakdown", "trace_tables", "trace_count",
        "trace_query", "capture_summary", "capture_diff", "capture_records", "screenshots_check",
        "wine_log_census", "gpu_family", "workload_list", "workload_fetch", "presentmon_install",
    ]
    assert len(old_names) == 30
    for old in old_names:
        branch, cleaned = registry.route(old, {"x": 1})
        assert branch == old and cleaned == {"x": 1}, (old, branch, cleaned)

    # Same structuredContent via public name+action and via old name; deprecation only on old name
    pub = _call_fields(tmp_path, "perf_setup", {"action": "gpu_family", "name": "M1 Pro"})
    old_res = _call_fields(tmp_path, "gpu_family", {"name": "M1 Pro"})
    assert not pub.get("isError") and not old_res.get("isError")
    assert pub["structuredContent"] == old_res["structuredContent"]
    assert "deprecated" not in (pub.get("_meta") or {})
    assert "perf_setup" in (old_res.get("_meta") or {}).get("deprecated", "")
    assert "action=gpu_family" in old_res["_meta"]["deprecated"]

    # Default action on a public name that also existed before is not deprecated
    (tmp_path / "run0_x.json").write_text(json.dumps({"gpu": {"frames": 100}}))
    default_call = _call_fields(tmp_path, "perf_runs", {})
    assert not default_call.get("isError")
    assert "deprecated" not in (default_call.get("_meta") or {})


def test_f8_branch_validation_unknown_action_and_readonly_hints(tmp_path):
    """Cross-branch arguments and unknown actions fail clearly; merged readOnlyHint matches every branch."""
    from metal_gpu_trace import metal_trace_mcp, registry  # noqa: F401
    bad_arg = _call_fields(tmp_path, "perf_compare", {"action": "matrix", "a": "r1"})
    assert bad_arg.get("isError") and "unknown argument a" in bad_arg["content"][0]["text"], bad_arg

    bad_action = _call_fields(tmp_path, "perf_compare", {"action": "nope"})
    assert bad_action.get("isError")
    msg = bad_action["content"][0]["text"]
    assert "pair" in msg and "matrix" in msg, msg

    for pub_name, spec in registry.MERGED.items():
        pub_ro = registry.TOOLS[pub_name][2].get("readOnlyHint")
        for branch_name in spec["actions"].values():
            assert registry.BRANCHES[branch_name][2].get("readOnlyHint") == pub_ro, (pub_name, branch_name)


def test_route_rejects_bad_arguments_and_present_bad_action():
    """Non-object arguments say so; an action that is present but not a known string is unknown, not missing."""
    from metal_gpu_trace import metal_trace_mcp, paths, registry  # noqa: F401
    cases = [("perf_runs", ["x"], "arguments must be an object"), ("perf_runs", "x", "arguments must be an object"),
             ("perf_runs", {"action": None}, "unknown action None"), ("perf_runs", {"action": 3}, "unknown action 3"),
             ("perf_runs", {"action": "nope"}, "unknown action 'nope'"), ("perf_install", {}, "missing argument action")]
    for name, arguments, message in cases:
        try:
            registry.route(name, arguments)
        except paths.ToolError as error:
            assert message in str(error), (name, arguments, str(error))
        else:
            raise AssertionError((name, arguments))
    assert registry.route("perf_runs", None) == ("perf_runs", None) and registry.route("perf_runs", {})[0] == "perf_runs"


def test_new_diagnose_actions_are_not_old_names():
    """incidents and soak are reached as perf_diagnose actions only: they are not listed as deprecated old names and a
    call by their branch name is an unknown tool."""
    from metal_gpu_trace import paths, registry
    for action, branch in (("incidents", "perf_incidents"), ("soak", "perf_soak"), ("passes", "perf_passes")):
        assert registry.route("perf_diagnose", {"action": action, "run": "r"}) == (branch, {"run": "r"})
        assert branch not in registry.DEPRECATED and registry.deprecation_notice(branch) is None
        try:
            registry.route(branch, {"run": "r"})
            raise AssertionError(branch)
        except paths.ToolError as e:
            assert "unknown tool" in str(e)


def test_action_only_branch_names_are_unknown_tools():
    """tools/call with perf_incidents or perf_soak as the name gets JSON-RPC -32602, like any unknown tool."""
    from metal_gpu_trace import metal_trace_mcp, protocol  # noqa: F401
    for name in ("perf_incidents", "perf_soak", "perf_passes"):
        reply = protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": name, "arguments": {"run": "r"}}})
        assert reply["error"]["code"] == -32602, reply
