"""Opravila v ozadju (branje/pisanje postaje) z napredkom."""
import logging
import threading
import time
import traceback
import uuid

LOG = logging.getLogger(__name__)


class ReadCancelled(Exception):
    """Branje se ustavi na meji prenosa, kjer gonilnik zapre povezavo."""


class Job:
    def __init__(self, kind: str, title: str):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.title = title
        self.state = "running"  # running | done | error
        self.progress = 0.0
        self.message = "Pripravljam ..."
        self.result = None
        self.error = None
        self.started = time.time()
        self.finished = None
        self._logged_step = None
        self._cancel = threading.Event()
        self._cancel_lock = threading.Lock()
        self.cancellable = kind == "desktop-read"

    def cancel(self):
        with self._cancel_lock:
            if not self.cancellable or self.state != "running":
                return False
            self._cancel.set()
            self.message = "Prekinjam branje. Počakaj, da se povezava zapre …"
            return True

    def finish_read(self):
        # Serialize the last cancellation point with publishing the result.
        with self._cancel_lock:
            self.cancellable = False
            if self._cancel.is_set():
                raise ReadCancelled()


    def set_progress(self, pct: float, message: str | None = None):
        if self._cancel.is_set():
            raise ReadCancelled()
        self.progress = max(0.0, min(100.0, float(pct)))
        if message:
            self.message = message
        step = int(self.progress // 10)
        if step != self._logged_step:
            LOG.debug("job=%s progress=%d%%", self.id, int(self.progress))
            self._logged_step = step

    def as_dict(self):
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "state": self.state,
            "progress": round(self.progress, 1),
            "message": self.message,
            "result": self.result,
            "error": self.error,
        }


class JobManager:
    def __init__(self):
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def start(self, kind: str, title: str, fn, *args) -> Job:
        job = Job(kind, title)
        with self._lock:
            self._jobs[job.id] = job

        def runner():
            start = time.monotonic()
            LOG.info("job=%s start kind=%s title=%s", job.id, job.kind, job.title)
            try:
                result = fn(job, *args)
                job.finish_read()
                job.result = result
                job.progress = 100.0
                job.state = "done"
                if job.message in ("Pripravljam ...", ""):
                    job.message = "Končano"
            except ReadCancelled:
                job.message = "Branje preklicano."
                job.state = "cancelled"
            except (Exception, SystemExit, KeyboardInterrupt) as e:
                LOG.error("job=%s kind=%s error_type=%s: %s\n%s", job.id, kind, type(e).__name__, e, traceback.format_exc())
                job.error = friendly_error(e)
                job.state = "error"
            finally:
                job.finished = time.time()
                LOG.info("job=%s state=%s elapsed=%.3fs", job.id, job.state, time.monotonic() - start)

        threading.Thread(target=runner, name=f"job-{kind}", daemon=True).start()
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def forget(self, job_id: str):
        with self._lock:
            self._jobs.pop(job_id, None)

    def any_running(self) -> bool:
        with self._lock:
            return any(j.state == "running" for j in self._jobs.values())


def friendly_error(e: Exception) -> str:
    """Napako prevede v slovenščino, ki jo razume vsak."""
    text = str(e) or e.__class__.__name__
    low = text.lower()
    hints = [
        (("could not open port", "filenotfounderror", "the system cannot find"),
         "Kabla ne najdem na izbranih vratih. Preveri, ali je kabel priklopljen v računalnik, "
         "in izberi prava vrata."),
        (("access is denied", "permissionerror", "zavrnjen"),
         "Vrata so zasedena. Zapri druge programe za postaje (CHIRP, CPS) in poskusi znova."),
        (("radio did not respond", "no response", "timeout", "radio not responding",
          "did not ack", "failed to communicate", "unexpected response", "radio refused"),
         "Postaja se ne odziva. Preveri: kabel je do konca potisnjen v postajo, postaja je "
         "prižgana, glasnost je odprta. Postajo ugasni in prižgi ter poskusi znova."),
        (("incorrect model", "wrong model", "model mismatch", "unsupported model",
          "identif", "ident "),
         "Postaja se ni prepoznala kot izbrani model. Preveri, ali je izbran pravi model, "
         "postajo ugasni in prižgi ter poskusi znova."),
    ]
    for keys, msg in hints:
        if any(k in low for k in keys):
            return f"{msg}\n\n(Tehnično: {text})"
    return text
