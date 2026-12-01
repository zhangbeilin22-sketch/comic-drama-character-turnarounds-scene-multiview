"""Cancellation of generation work owned by the web server."""
import multiprocessing

from .providers import generate_cloud
from .utils import AgentError


class JobStopped(Exception):
    pass


def checkpoint(event):
    if event is not None and event.is_set():
        raise JobStopped()


def _cloud_worker(writer, args):
    try:
        writer.send((True, generate_cloud(*args)))
    except Exception as exc:
        writer.send((False, str(exc)))
    finally:
        writer.close()


def cloud_request(event, *args):
    # Synchronous provider SDK/HTTP calls cannot be interrupted in a thread.
    checkpoint(event)
    ctx = multiprocessing.get_context("spawn")
    reader, writer = ctx.Pipe(duplex=False)
    worker = ctx.Process(target=_cloud_worker, args=(writer, args), daemon=True)
    try:
        worker.start()
        writer.close()
        while not reader.poll(0.15):
            checkpoint(event)
        checkpoint(event)
        ok, result = reader.recv()
        if not ok:
            raise AgentError(result)
        return result
    finally:
        writer.close()
        reader.close()
        if worker.pid is not None:
            if worker.is_alive():
                worker.terminate()
            worker.join()
            worker.close()
