"""Runs tool calls with cancellation and progress: recordings one at a time, read-only tools on their own threads."""
import collections
import json
import subprocess
import threading
import time

from metal_gpu_trace import call_context, config, logs, paths, project, registry


def _not_configured(message):
    raise RuntimeError("worker.configure() was not called: import metal_gpu_trace.metal_trace_mcp first")


_send = _not_configured  # set by configure(): writes one JSON-RPC message to the client
_answer = _not_configured  # set by configure(): returns the reply to one tools/call
_finish = lambda message, reply: reply  # set by configure(): puts a reply built here in the era of its request


def configure(send, answer, finish=None):
    """Sets how call() sends progress notifications (`send(message)`), how the worker answers a tools/call
    (`answer(message)`) and how it words the replies it builds itself (`finish(message, reply)`). They come in from
    outside because this module sits below the protocol and the transports."""
    global _send, _answer, _finish
    _send, _answer = send, answer
    if finish is not None:
        _finish = finish


CALLS = {}  # request id -> cancel event, for the tool calls in flight
CANCELLED = set()  # ids of calls the client cancelled and whose reply is not out yet: stdio sends nothing for them
# Two groups of threads share one lock (WAKE guards QUEUE, READS, CALLS, CANCELLED and the thread lists). Recording and
# every tool that writes or is not read-only run one at a time on the one WORKER thread, since only one recording may
# run at once; tools with readOnlyHint run on up to READ_THREADS reader threads, so a read answers while a recording runs.
QUEUE, READS, WAKE = collections.deque(), collections.deque(), threading.Condition()
WORKER, READERS = [], []
READ_THREADS = 4
IDLE = [0]  # reader threads waiting for a call
CURRENT = threading.local()  # the cancel event of the call the thread runs, when its transport gave one


def register(request_id, event=None):
    """Registers the cancel event of the call `request_id` (a new one unless `event` is given) and returns it. Every
    change of CALLS happens under WAKE, so a cancel, a finish and a rejection never see it half done."""
    event = threading.Event() if event is None else event
    with WAKE:
        CALLS[request_id] = event
    return event


def forget(request_id, event=None):
    """Removes the entry of `request_id` from CALLS. With `event` only if it is still that one: another client's call
    may have taken the id since (HTTP clients share ids); without, whatever is there (stdio ids are unique)."""
    with WAKE:
        if event is None or CALLS.get(request_id) is event:
            CALLS.pop(request_id, None)


def error_result(request_id, text):
    """Returns a tools/call reply that failed with `text`."""
    return {"jsonrpc": "2.0", "id": request_id, "result": {"content": [{"type": "text", "text": text}], "isError": True}}


def is_read(message):
    """Returns whether the tools/call `message` names a tool that only reads (readOnlyHint); an unknown tool or a
    malformed message is not, and goes to the recording thread, which answers its error."""
    params = message.get("params") if isinstance(message, dict) else None
    name = params.get("name") if isinstance(params, dict) else None
    if not isinstance(name, str):
        return False
    try:
        branch, _ = registry.route(name, params.get("arguments") or {})
    except paths.ToolError:
        return False
    entry = registry.entry_for(branch)
    return bool(entry and entry[2] and entry[2].get("readOnlyHint"))


def submit(message, reply, event=None):
    """Queues a tools/call: a read-only tool for the reader threads, any other for the worker thread, which runs them
    one at a time; `reply` receives its JSON-RPC reply. A queue of MAX_QUEUE calls is answered at once with an error
    instead of growing without limit. `event`, when given, is this call's own cancel event: HTTP clients may share an
    id, so they cancel with cancel_item."""
    reading = is_read(message)
    queue = READS if reading else QUEUE
    with WAKE:
        full = len(queue) >= config.MAX_QUEUE
        if not full:
            queue.append((message, reply, event))
            if reading:
                if len(READERS) < READ_THREADS and len(READS) > IDLE[0]:
                    READERS.append(threading.Thread(target=work, args=(READS, True), daemon=True))
                    READERS[-1].start()
            elif not WORKER:
                WORKER.append(threading.Thread(target=work, args=(QUEUE, False), daemon=True))
                WORKER[0].start()
            WAKE.notify_all()
        elif event is None or CALLS.get(message["id"]) is event:  # not another client's entry under the same id
            CALLS.pop(message["id"], None)
    if full:
        reply(_finish(message, error_result(message["id"],
                                            f"{config.MAX_QUEUE} calls are already waiting; try again when one finishes")))


def work(queue, reader):
    """Runs the calls of `queue` in order until it takes the None that stop_worker queues."""
    while True:
        with WAKE:
            while not queue:
                IDLE[0] += reader
                try:
                    WAKE.wait()
                finally:
                    IDLE[0] -= reader
            item = queue.popleft()
        if item is None:
            return
        message, reply, CURRENT.event = item
        with WAKE:
            entry = item[2] or CALLS.get(message["id"])  # the transport's entry: a reply sent before call() leaves it
        try:
            reply(_answer(message))
        except Exception as error:  # a client gone mid-write must not end the thread every later call waits on
            logs.log(f"reply to {message.get('id')!r} failed: {type(error).__name__}")
        finally:
            CURRENT.event = None
            with WAKE:  # under the lock cancel_call holds from its check of CALLS to its add: no id is left behind
                if entry is not None and CALLS.get(message["id"]) is entry:
                    CALLS.pop(message["id"], None)
                if CALLS.get(message["id"]) is None:  # a cancel aimed at another call that holds the id stays
                    CANCELLED.discard(message["id"])


def stop_worker():
    """Lets the queued tool calls finish, then ends the worker and reader threads."""
    with WAKE:
        threads = [*WORKER, *READERS]
        if WORKER:
            QUEUE.append(None)
        READS.extend(None for _ in READERS)
        WAKE.notify_all()
    for thread in threads:
        thread.join()
    with WAKE:
        for thread in threads:
            for group in (WORKER, READERS):
                if thread in group:
                    group.remove(thread)


def cancel_call(request_id):
    """Cancels the tool call `request_id`: one still queued is answered at once, a running one is told to stop. Either
    way the id goes into CANCELLED until its reply is out, and a transport that can stay silent sends nothing."""
    try:
        hash(request_id)
    except TypeError:
        return
    with WAKE:
        queued, queue = None, None
        for queue in (QUEUE, READS):
            queued = next((item for item in queue if item and item[0].get("id") == request_id), None)
            if queued:
                queue.remove(queued)
                break
        if queued or request_id in CALLS:
            CANCELLED.add(request_id)
        if queued:
            CALLS.pop(request_id, None)
        event = None if queued else CALLS.get(request_id)
    if queued:
        try:
            queued[1](_finish(queued[0], error_result(request_id, "the call was cancelled before it started")))
        finally:
            with WAKE:
                CANCELLED.discard(request_id)
    elif event and request_id in CANCELLED:
        event.set()


def cancel_item(message, event):
    """Cancels one call by identity, not by id: the queued `message` leaves the queue unanswered (its client is gone),
    and a running call sees its own `event` set. Used when an HTTP client closes its connection."""
    with WAKE:
        for queue in (QUEUE, READS):
            queued = next((item for item in queue if item and item[0] is message), None)
            if queued:
                queue.remove(queued)
                if CALLS.get(message.get("id")) is event:
                    CALLS.pop(message.get("id"), None)
                break
    event.set()


def check_arguments(schema, arguments):
    """Returns why `arguments` do not fit the tool `schema`, or None when they do: it checks only the `required` names
    and, when the schema lists `properties`, the names it does not know. Types stay with each tool."""
    if not isinstance(arguments, dict):
        return "arguments must be an object"
    unknown = sorted(k for k in arguments if k not in schema["properties"]) if "properties" in schema else []
    missing = [k for k in schema.get("required", ()) if k not in arguments]
    for word, names in (("unknown", unknown), ("missing", missing)):
        if names:
            return f"{word} argument{'s' if len(names) > 1 else ''} {', '.join(names)}"
    return None


MISSING = object()  # a path that matches nothing; None is a real value ("not measured") and must survive


def _take(value, parts):
    """Returns the part of `value` at the dotted path `parts` (inside a list, in every item), or MISSING if absent."""
    if not parts:
        return value
    if isinstance(value, dict):
        sub = _take(value[parts[0]], parts[1:]) if parts[0] in value else MISSING
        return MISSING if sub is MISSING else {parts[0]: sub}
    if isinstance(value, list):
        items = [_take(item, parts) for item in value]
        return MISSING if value and all(item is MISSING for item in items) else [{} if item is MISSING else item for item in items]
    return MISSING


def _merge(a, b):
    """Returns `a` and `b` joined: objects by key, lists item by item."""
    if isinstance(a, dict) and isinstance(b, dict):
        return {**a, **{k: _merge(a[k], v) if k in a else v for k, v in b.items()}}
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [_merge(x, y) for x, y in zip(a, b)]
    return b


def cut(value, fields, paged=False):
    """Returns `value` cut to the dotted paths in `fields` and the paths that matched nothing. On a page (`paged`)
    the paths apply to each row and the page's own keys stay. An object left empty stays, as {}."""
    target = value["rows"] if paged else value
    kept, missing = None, []
    for path in fields:
        part = _take(target, path.split("."))
        if part is MISSING:
            missing.append(path)
        else:
            kept = part if kept is None else _merge(kept, part)
    kept = kept if kept is not None else ([{} for _ in target] if paged else {})
    return ({**value, "rows": kept} if paged else kept), missing


def call(name, arguments, request_id=None, token=None):
    """Runs one tool and returns its MCP result, with failures as isError results that say what to do. A client's
    notifications/cancelled for `request_id` stops it; `token` is the client's progressToken, if it sent one."""
    started = time.monotonic()
    own = getattr(CURRENT, "event", None)
    with WAKE:
        call_context.RUN.cancel = own or (CALLS.setdefault(request_id, threading.Event()) if request_id is not None else None)
    call_context.RUN.last_run = None
    call_context.RUN.progress = None if token is None else lambda done, total, message: request_id in CANCELLED or _send(
        {"jsonrpc": "2.0", "method": "notifications/progress",
         "params": {"progressToken": token, "progress": done, "total": total, "message": message}})
    try:
        if call_context.cancelled():
            raise paths.ToolError("the call was cancelled before it started")
        project.check()
        # `fields` belongs to every tool and is not one of its arguments: it leaves before the check
        fields = None
        if isinstance(arguments, dict):
            arguments = dict(arguments)
            fields = arguments.pop("fields", None)
        if fields is not None and not (isinstance(fields, list) and all(isinstance(f, str) and f for f in fields)):
            raise paths.ToolError("bad arguments: fields must be a list of dotted paths such as common.frame_pacing")
        branch, branch_args = registry.route(name, arguments)
        entry = registry.entry_for(branch)
        if (problem := check_arguments(entry[1], branch_args)) is not None:
            raise paths.ToolError(f"bad arguments: {problem}")
        value = entry[0](**branch_args)
        if not isinstance(value, dict):
            raise RuntimeError(f"{branch} returned {type(value).__name__}, not an object")
        links = registry.LINKS[branch](value) if branch in registry.LINKS else []  # from the whole result, before `fields` cuts it
        missing = []
        if fields:  # before the size limit, so a big answer is cut to size instead of refused
            value, missing = cut(value, fields, branch in registry.PAGED_TOOLS)
        text = json.dumps(value, ensure_ascii=False)
        if len(text) > config.MAX_TEXT:
            raise paths.ToolError(f"the result has {len(text)} characters; ask for a smaller page with limit")
        result = {"content": [{"type": "text", "text": text}], "structuredContent": value}
        result["content"] += links  # after the text: a client that does not know resource_link reads the text alone
        meta = {}
        if missing:
            meta["fields_missing"] = missing
        if notice := registry.deprecation_notice(name):
            meta["deprecated"] = notice
        if meta:
            result["_meta"] = meta
    except (paths.ToolError, FileNotFoundError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        result = {"content": [{"type": "text", "text": str(error)}], "isError": True}
    except Exception as error:  # an unexpected failure is reported to the client, not fatal to the server
        result = {"content": [{"type": "text", "text": f"internal error: {type(error).__name__}"}], "isError": True}
    with WAKE:
        if CALLS.get(request_id) is call_context.RUN.cancel:  # another client's call with this id keeps its entry
            CALLS.pop(request_id, None)
    logs.log(f"{name} {'error' if result.get('isError') else 'ok'} in {time.monotonic() - started:.1f} s")
    return result
