"""The worker: read-only tools answer while a recording runs, recordings stay one at a time, and cancelling is safe with
reads in flight."""
import os
import threading

import support  # noqa: F401  (puts src/ on sys.path)
from support import hang_stubs, wait_until, slow  # noqa: E402


def call(i, name, arguments, replies):
    """Registers and submits a tools/call whose reply goes into replies[i]."""
    from metal_gpu_trace import worker
    worker.CALLS[i] = threading.Event()
    worker.submit({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
                  lambda reply: replies.__setitem__(i, reply))


def reset(worker):
    """Stops the worker threads and empties its tables, as a test leaves them."""
    worker.stop_worker()
    worker.WORKER.clear()
    worker.CALLS.clear()
    worker.CANCELLED.clear()


@slow
def test_read_while_recording(tmp_path):
    """A read-only tool answers while a recording is under way (xctrace started and never finishes), and the recording
    itself is still one thread: a second recording waits behind it."""
    from metal_gpu_trace import config, metal_trace_mcp, worker  # noqa: F401  (metal_trace_mcp configures the worker)
    stubs, out, program = hang_stubs(tmp_path)
    saved = config.OUT, os.environ.get("PATH"), os.environ.get("PERF_MIN_FREE_GB"), os.environ.get("METAL_TRACE_LOG")
    config.OUT = out
    os.environ.update(PATH=f"{stubs}:{saved[1]}", PERF_MIN_FREE_GB="1", METAL_TRACE_LOG="off")
    replies = {}
    try:
        call("rec", "perf_record", {"label": "hang", "program": str(program), "seconds": 1, "wine": "native"}, replies)
        wait_until(lambda: list(out.glob("*.trace")) or "rec" in replies, timeout=30)  # under way, or it failed at once
        assert "rec" not in replies, f"the recording failed instead of starting: {replies.get('rec')}"
        call("read", "perf_runs", {}, replies)
        wait_until(lambda: "read" in replies, timeout=10)
        assert replies["read"]["result"]["structuredContent"]["total"] == 0, replies["read"]
        assert "rec" not in replies, "the recording is still running"
        call("rec2", "perf_record", {"label": "second", "program": str(program), "seconds": 1, "wine": "native"}, replies)
        assert not wait_for(lambda: "rec2" in replies, 1.0), "a second recording must wait for the first"
        worker.cancel_call("rec")
        wait_until(lambda: "rec" in replies, timeout=30)
        assert "cancelled" in replies["rec"]["result"]["content"][0]["text"], replies["rec"]
        worker.cancel_call("rec2")
        wait_until(lambda: "rec2" in replies, timeout=30)
    finally:
        worker.cancel_call("rec")  # a failed assertion must not leave the hung recording to hold stop_worker
        worker.cancel_call("rec2")
        reset(worker)
        config.OUT = saved[0]
        for key, value in zip(("PATH", "PERF_MIN_FREE_GB", "METAL_TRACE_LOG"), saved[1:]):
            os.environ.pop(key) if value is None else os.environ.__setitem__(key, value)


def wait_for(predicate, seconds):
    """Returns True when predicate() turns true within `seconds`, else False."""
    try:
        wait_until(predicate, timeout=seconds)
    except AssertionError:
        return False
    return True


def test_cancel_with_reads_in_flight(tmp_path):
    """Cancelling one read leaves the others running, a queued read is answered at once, ids are forgotten when the
    replies are out, and stop_worker ends every thread."""
    from metal_gpu_trace import config, metal_trace_mcp, registry, worker  # noqa: F401
    gate, replies, started = threading.Event(), {}, []
    saved_log = os.environ.get("METAL_TRACE_LOG")
    os.environ["METAL_TRACE_LOG"] = "off"

    def slow_read(n=0):
        from metal_gpu_trace import recording
        started.append(n)
        while not gate.wait(0.02):
            if recording.cancelled():
                from metal_gpu_trace import paths
                raise paths.ToolError("the call was cancelled")
        return {"n": n}
    hint = {"readOnlyHint": True}
    schema = {"type": "object", "properties": {"n": {"type": "integer"}}}
    registry.TOOLS["slow_read"] = (slow_read, schema, hint)
    try:
        readers = worker.READ_THREADS
        for i in range(readers + 2):  # more reads than threads: the last two wait in the read queue
            call(f"r{i}", "slow_read", {"n": i}, replies)
        wait_until(lambda: len(started) == readers)
        assert len(worker.READS) == 2, "reads beyond the pool wait in their own queue, not in the recording's"
        assert not worker.QUEUE
        worker.cancel_call(f"r{readers + 1}")  # still queued: answered at once
        assert "cancelled" in replies[f"r{readers + 1}"]["result"]["content"][0]["text"]
        worker.cancel_call("r0")  # running: told to stop; the others carry on
        wait_until(lambda: "r0" in replies)
        assert replies["r0"]["result"]["isError"], replies["r0"]
        assert all(f"r{i}" not in replies for i in range(1, readers)), "the other reads are still running"
        gate.set()
        wait_until(lambda: len(replies) == readers + 2)
        assert replies["r1"]["result"]["structuredContent"] == {"n": 1}, replies["r1"]
        wait_until(lambda: not worker.CALLS and not worker.CANCELLED)
        threads = list(worker.READERS)
        worker.stop_worker()
        assert not any(t.is_alive() for t in threads) and not worker.READERS, threads
    finally:
        gate.set()
        del registry.TOOLS["slow_read"]
        if saved_log is None:
            os.environ.pop("METAL_TRACE_LOG", None)
        else:
            os.environ["METAL_TRACE_LOG"] = saved_log
        reset(worker)


def slow_tool(registry, gate):
    """Registers a writing tool `slow` that waits on `gate`, and returns nothing to undo: the caller deletes it."""
    registry.TOOLS["slow"] = (lambda: gate.wait(20) and {}, {"type": "object"}, {})


def test_same_id_from_two_http_clients_keeps_each_entry(tmp_path):
    """Two HTTP clients may share a request id (each has its own cancel event). A rejected call (queue full, or an
    answer that failed) removes only its own CALLS entry, and a finished call forgets a cancel only when no other call
    holds the id."""
    from metal_gpu_trace import config, metal_trace_mcp, protocol, registry, worker  # noqa: F401
    gate, replies, other = threading.Event(), {}, threading.Event()
    slow_tool(registry, gate)
    os.environ["METAL_TRACE_LOG"], saved_log = "off", os.environ.get("METAL_TRACE_LOG")

    def message(i):
        return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "slow", "arguments": {}}}
    try:
        # (a) queue full: the rejected call leaves the other client's entry
        first = worker.CALLS["first"] = threading.Event()
        worker.submit(message("first"), lambda r: replies.__setitem__("first", r), first)
        wait_until(lambda: not worker.QUEUE)  # taken, waiting on the gate
        for i in range(config.MAX_QUEUE):
            call(f"q{i}", "slow", {}, replies)
        mine = threading.Event()
        worker.CALLS["dup"] = other  # the other client registered the id after this one
        worker.submit(message("dup"), lambda r: replies.__setitem__("dup", r), mine)
        assert "waiting" in replies["dup"]["result"]["content"][0]["text"], replies.get("dup")
        assert worker.CALLS.get("dup") is other, "a rejected call took the other client's entry"
        # (b) an answer that failed removes only its own entry
        original, protocol.handle = protocol.handle, lambda m: (_ for _ in ()).throw(RuntimeError("boom"))
        worker.CURRENT.event = mine
        try:
            assert protocol.answer(message("dup"))["error"]["code"] == -32603
        finally:
            protocol.handle, worker.CURRENT.event = original, None
        assert worker.CALLS.get("dup") is other, "a failed answer took the other client's entry"
        for i in range(config.MAX_QUEUE):
            worker.cancel_call(f"q{i}")
        # (c) a call that finishes keeps the cancel aimed at the other call with its id
        worker.CALLS["first"] = other  # another client's call now holds the id the running call used
        worker.cancel_call("first")  # marks the other client's call
        assert "first" in worker.CANCELLED and other.is_set()
        gate.set()
        wait_until(lambda: "first" in replies)
        assert "first" in worker.CANCELLED, "the finished call forgot a cancel that was not its own"
    finally:
        gate.set()
        del registry.TOOLS["slow"]
        if saved_log is None:
            os.environ.pop("METAL_TRACE_LOG", None)
        else:
            os.environ["METAL_TRACE_LOG"] = saved_log
        reset(worker)
