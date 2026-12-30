"""The tool call a thread is serving: whether its client cancelled it, and how to tell the client how far it is."""
import threading

RUN = threading.local()  # the cancel event and progress sender of the tool call this thread is serving


def cancelled():
    """Returns whether the client cancelled the tool call this thread is serving."""
    event = getattr(RUN, "cancel", None)
    return bool(event and event.is_set())


def progress(done, total, message):
    """Tells the client how far the running tool call is, when it asked for progress; a no-op otherwise."""
    send = getattr(RUN, "progress", None)
    if send:
        send(done, total, message)
