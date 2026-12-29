# Design: why the server has this shape

**Reader:** people who change the structure of the server or wonder why a choice was made. Reviewed 2026-11-16.

[Index](./index.md)

**In short:** the server does one job at a time on purpose: two recordings at once would spoil both measurements. The
"doors" (stdio and HTTP) only receive and queue requests; one worker does the work, so the rules live in one place.
Labels (confirmed, probable, speculation) are in the [index](./index.md#how-to-read-the-labels).

## The choices

| Choice | Why | Left out |
|---|---|---|
| One recording thread, one write at a time (read-only tools on reader threads); transports queue, never run tools | Two programs sharing the GPU spoil both measurements (`stdio.py::serve_stdio`). The worker alone holds the cancel flags, the queue and the one-at-a-time rule, so stdio and HTTP cannot drift apart ([How it works](../how-it-works.md#two-rules-that-keep-it-testable)). A queue of 64 and one thread replaced one thread per call (`CHANGELOG.md`, "one queue of 64") | A thread per call (starts several recordings, refuses all but one; the queue refuses at once). Each transport running its own calls |
| The transport keeps reading while a call runs | A recording takes 30 s or more; the same loop must answer `ping` and `tools/list` and hear `notifications/cancelled` (`stdio.py::serve_stdio`) | Running the tool in the reading loop: a cancel could not be heard until the call ended |
| `configure()` hands `protocol` and `worker` what they need | `protocol` needs the entry point's text and version, `worker` the transport's `send` and the protocol's `answer`; both sit below them, so `metal_trace_mcp.py` passes them in (its `configure` calls). Both raise a clear error if used before (`worker.py::_not_configured`, `protocol.py::_require_configured`) | Importing upward: the architecture test forbids it |
| The tool list is one dictionary, `registry.TOOLS` | `tools/list`, the argument check and the function read the same row, so they cannot disagree (`protocol.py::handle`, `worker.py::_take`) | A decorator per function: **speculation** that a plain table is easier to test whole; no ADR records it |
| HTTP on 127.0.0.1 only, token, local Host, no foreign Origin; one POST, one JSON reply, no event stream | A web page on the same Mac can send requests to `127.0.0.1`, and a hostile name can point there (DNS rebinding); the Host and Origin checks stop it (`http_transport.py::http_handler`). Progress notifications are not streamed (`http_transport.py::http_handler`). `serve_http` reads the token from `METAL_TRACE_TOKEN` (`http_transport.py::serve_http`); **speculation:** a command-line argument would show in the process list; no ADR records it | Other addresses or TLS (the README says to use an SSH tunnel, section "HTTP"); server-sent events; a `--token` flag |
| Logs go to stderr, one short line | Over stdio, stdout is the protocol: anything else printed there breaks the client (`logs.py::log`) | A log file: nothing writes one |

## The pieces and where they live

| Piece | File | What it does |
|---|---|---|
| Entry point | `metal_trace_mcp.py` (`INSTRUCTIONS` `metal_trace_mcp.py::INSTRUCTIONS`, `main` `metal_trace_mcp.py::main`, `check_cli` `metal_trace_mcp.py::check_cli`); `__main__.py` (4 lines) calls `main()` so `python -m metal_gpu_trace` and the `metal-gpu-trace` command (`pyproject.toml:30-31`) start the same server | Holds the text clients read, configures `protocol` and `worker`, applies the project file, picks the transport |
| stdio | `stdio.py` (`serve_stdio` `stdio.py::serve_stdio`, `send` `stdio.py::send`) | One JSON message per line on stdin and stdout |
| HTTP | `http_transport.py` (`http_handler` `http_transport.py::http_handler`, `check_headers` `http_transport.py::check_headers`, `serve_http` `http_transport.py::serve_http`) | `POST /mcp` on 127.0.0.1 with a token |
| Protocol | `protocol.py` (`handle` `protocol.py::handle`, `answer` `protocol.py::answer`, `era` `protocol.py::era`) | One JSON-RPC request in, one reply out ([Eras](./eras.md)) |
| Worker | `worker.py` (`submit` `worker.py::submit`, `work` `worker.py::work`, `call` `worker.py::call`, `cancel_call` `worker.py::cancel_call`, `cancel_item` `worker.py::cancel_item`) | Queue, thread, cancel flags, checks before a tool runs |
| Registry | `registry.py` (`TOOLS` `registry.py::TOOLS`, `RESOURCES` `registry.py::RESOURCES`, `PROMPTS` `registry.py::PROMPTS`) | Tools with schemas, resources, prompts |
| Logs, settings | `logs.py` (9 lines); `config.py` (`MAX_QUEUE` `config.py::MAX_QUEUE`, `MIN_TOKEN` `config.py::MIN_TOKEN`, `MAX_BODY` `config.py::MAX_BODY`, `HTTP_TIMEOUT` `config.py::HTTP_TIMEOUT`, `MAX_TEXT` `config.py::MAX_TEXT`) | The one stderr writer; the limits, with numbers in [E3](./evidence.md#e3-the-limits-the-server-applies) |

Layers: 7 entry point, 6 transports, 5 protocol, 4 worker, 3 registry, 0 logs ([How it works](../how-it-works.md#layers); `LAYERS`, `tests/test_architecture.py::LAYERS`).
