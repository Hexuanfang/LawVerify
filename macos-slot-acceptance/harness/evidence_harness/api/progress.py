import asyncio
import json
from time import monotonic


MEDIA_TYPE = "text/event-stream"
MODEL_OUTPUT_HEADER = "X-Harness-Model-Output"


def wants_stream(accept):
    for value in accept:
        for entry in value.split(","):
            media, *parameters = entry.lower().split(";")
            if media.strip() != MEDIA_TYPE:
                continue
            options = dict((key.strip(), value.strip()) for key, _, value in
                           (parameter.partition("=") for parameter in parameters))
            try:
                quality = float(options.get("q", "1"))
            except ValueError:
                continue
            if 0 < quality <= 1:
                return True
    return False


class ProgressStream:
    def __init__(self, *, include_model_output=False):
        self.loop = asyncio.get_running_loop()
        self.ready = self.loop.create_future()
        self.queue = asyncio.Queue(maxsize=128)
        self.started = monotonic()
        self.run_id = None
        self.seq = 0
        self.closed = False
        self.include_model_output = include_model_output
        self.dropped = 0

    def begin(self, run_id):
        self.loop.call_soon_threadsafe(self._begin, run_id)

    def _begin(self, run_id):
        self.run_id = run_id
        self.ready.set_result(True)

    def emit(self, stage, state, **metrics):
        if not self.closed:
            self.loop.call_soon_threadsafe(
                self._put, {"stage": stage, "state": state, **metrics})

    def _put(self, payload):
        if self.closed:
            return
        if self.queue.full():
            self.queue.get_nowait()
            self.dropped += 1
        self.queue.put_nowait((self.elapsed(), payload))

    def finish(self, _task):
        if not self.ready.done():
            self.ready.set_result(False)
        elif self.run_id is not None:
            self._put(None)

    def elapsed(self):
        return round((monotonic() - self.started) * 1000)

    def frame(self, event, elapsed, payload):
        self.seq += 1
        body = {"seq": self.seq, "run_id": self.run_id, "elapsed_ms": elapsed, **payload}
        data = json.dumps(body, ensure_ascii=False, allow_nan=False)
        return f"event: {event}\ndata: {data}\n\n".encode("utf-8", errors="backslashreplace")

    async def frames(self, task):
        try:
            yield self.frame("progress", 0, {"stage": "accepted", "state": "completed"})
            while True:
                try:
                    elapsed, payload = await asyncio.wait_for(self.queue.get(), 15)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                if self.include_model_output and self.dropped:
                    dropped, self.dropped = self.dropped, 0
                    yield self.frame("progress", elapsed, {"stage": "stream_gap", "state": "completed", "dropped_count": dropped})
                if payload is None:
                    break
                yield self.frame("progress", elapsed, payload)
            response = task.result()
            data = json.loads(response.body)
            event = "result" if response.status_code == 200 else "error"
            payload = {"result": data} if event == "result" else {"http_status": response.status_code, **data}
            yield self.frame(event, self.elapsed(), payload)
        finally:
            self.closed = True
