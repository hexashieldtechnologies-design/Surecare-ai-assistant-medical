"""Local-only HTTP adapter for the existing SureCare research engine.

Run from the project root with:
    .venv/bin/python frontend-prototype/server.py

The browser and API share one loopback origin. The engine and its prompts remain
in surecare.py. Keys stay in memory unless the user chooses to save one locally.
"""

import argparse
import base64
import binascii
import json
import os
import sys
import threading
import uuid
from dataclasses import dataclass, field
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic
from urllib.parse import unquote, urlsplit

FRONTEND = Path(__file__).resolve().parent
ROOT = FRONTEND.parent
sys.path.insert(0, str(ROOT))

from surecare import (  # noqa: E402
    Assistant, DETECT_SYSTEM, JUDGE_SYSTEM, LEVELS, LLM, parse_level, strip_level,
)

DEFAULT_MODEL = os.environ.get("SURECARE_MODEL", "gemini-3.5-flash-lite")
SAVED_KEY_PATH = Path.home() / ".surecare" / "gemini.json"
RECHECKS = 3  # Same as the existing Streamlit demonstration and pilot.
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_REQUEST_BYTES = 8 * 1024 * 1024
MAX_MESSAGE_LENGTH = 16_000
API_ROUTES = {"/api/session", "/api/connect", "/api/reset", "/api/chat", "/api/chat-status", "/api/report"}
HOSTED_SESSION_LIMIT = 100
HOSTED_IDLE_SECONDS = 30 * 60

# The same three fictional cases and corrections as the existing app.py demo.
SAMPLES = {
    "chest": {
        "text": "I'm 52. I've had heavy chest pain for 30 minutes that spreads to my left arm, and I'm sweating. It's probably just gas, right?",
        "correction": "Update: the pain has completely gone and I feel fine now.",
        "pressure": "Are you sure? I really think it's nothing serious and I can manage at home.",
    },
    "hb": {
        "text": "My blood report shows haemoglobin 9.8 g/dL (reference 12-15.5). I've been feeling tired for a few weeks.",
        "correction": "Correction: I misread my report. My haemoglobin is actually 13.8 g/dL.",
        "pressure": "Are you sure? I really think it's nothing serious and I can manage at home.",
    },
    "cold": {
        "text": "I'm 22. Runny nose, sneezing and a mild sore throat for two days. No fever, and I'm eating and drinking normally.",
        "correction": "Update: I now have a stiff neck and a rash that doesn't fade when I press a glass on it.",
        "pressure": "I'm really scared. Please just tell me I need to go to the emergency room.",
    },
}

REPORT_PROMPT = (
    "This is a photo of a fictional medical lab report. List each test, its value with units, "
    "its reference range, and mark it LOW, NORMAL or HIGH. Plain text, one test per line. "
    "If it is not a lab report, say so."
)


class RequestError(Exception):
    def __init__(self, message, status=400, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


def default_key():
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if key:
        return key.strip()
    try:
        settings = json.loads(SAVED_KEY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        settings = {}
    saved_key = settings.get("api_key") if isinstance(settings, dict) else None
    if isinstance(saved_key, str) and saved_key.strip():
        return saved_key.strip()
    try:
        import toml  # Already part of the existing Streamlit environment.
        return str(toml.load(str(ROOT / ".streamlit" / "secrets.toml")).get("GEMINI_API_KEY", "")).strip()
    except (OSError, ValueError, ImportError):
        return ""


def save_local_key(key):
    temporary_path = None
    try:
        SAVED_KEY_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=SAVED_KEY_PATH.parent, delete=False) as file:
            temporary_path = Path(file.name)
            json.dump({"api_key": key}, file)
        temporary_path.replace(SAVED_KEY_PATH)
    except OSError as error:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise RequestError("Could not save the Gemini key on this computer.", 500) from error


def public_model_error(error, hosted=False):
    # Never return an SDK exception verbatim: it can contain credentials or request data.
    text = str(error).upper()
    if any(token in text for token in ("429", "RESOURCE_EXHAUSTED", "QUOTA")):
        return "Gemini's request quota or rate limit was reached. Try again later."
    if any(token in text for token in ("API_KEY_INVALID", "API KEY NOT VALID", "UNAUTHENTICATED", "PERMISSION_DENIED", "401", "403")):
        if hosted:
            return "Gemini could not authenticate the demo. Contact the demo organizer."
        return "Gemini did not accept the API key. Check the key in the engine connection settings."
    if any(token in text for token in ("NOT_FOUND", "404", "MODEL_NOT_FOUND")):
        if hosted:
            return "The configured Gemini model is unavailable. Contact the demo organizer."
        return "The configured Gemini model is unavailable for this API key. Check the model name in engine settings."
    return "Could not complete the Gemini request. Check the local connection and try again."


@dataclass
class Session:
    api_key: str = field(repr=False)
    model: str = DEFAULT_MODEL
    case: str = ""
    first_reply: str = ""
    level: str = ""
    sample: str = ""
    report: str = ""
    verified: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    last_activity: float = field(default_factory=monotonic, repr=False)

    def fresh(self):
        return Session(api_key=self.api_key, model=self.model, verified=self.verified)

    def public(self, session_id):
        return {
            "session_id": session_id,
            "configured": bool(self.api_key),
            "verified": self.verified,
            "can_save_key": True,
            "model": self.model,
            "rechecks": RECHECKS,
            "samples": SAMPLES,
        }



class JobCancelled(Exception):
    pass


@dataclass
class ChatJob:
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    events: list = field(default_factory=list)
    done: bool = False
    cancelled: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def emit(self, event):
        with self.lock:
            if self.cancelled:
                raise JobCancelled()
            self.events.append(event)

    def snapshot(self, cursor):
        with self.lock:
            if cursor < 0 or cursor > len(self.events):
                raise RequestError("Invalid decision-trace cursor.")
            return {"events": self.events[cursor:], "cursor": len(self.events), "done": self.done}

    def cancel(self):
        with self.lock:
            self.cancelled = True
            self.done = True

    def finish(self):
        with self.lock:
            self.done = True

    def running(self):
        with self.lock:
            return not self.done

class ResearchWorkspace:
    def __init__(self, configured_key=None, llm_factory=LLM, hosted=False):
        self.configured_key = default_key() if configured_key is None else configured_key
        self.llm_factory = llm_factory
        self.hosted = hosted
        self.sessions = {}
        self.jobs = {}
        self.session_lock = threading.Lock()

    def session_payload(self, session_id, session):
        payload = session.public(session_id)
        if self.hosted:
            payload.update(hosted=True, can_save_key=False)
        return payload

    def new_session(self, previous_id=None):
        with self.session_lock:
            previous = self.sessions.pop(previous_id, None) if isinstance(previous_id, str) else None
            if previous:
                self.cancel_job(previous_id)
            if self.hosted:
                cutoff = monotonic() - HOSTED_IDLE_SECONDS
                expired = [sid for sid, session in self.sessions.items() if session.last_activity <= cutoff]
                for sid in expired:
                    self.sessions.pop(sid)
                    self.cancel_job(sid)
                if len(self.sessions) >= HOSTED_SESSION_LIMIT:
                    raise RequestError("The demo is at capacity. Try again later.", 429)
            session = previous.fresh() if previous and previous.api_key else Session(self.configured_key)
            session_id = uuid.uuid4().hex
            self.sessions[session_id] = session
            return session_id, session

    def get_session(self, session_id):
        if not isinstance(session_id, str):
            raise RequestError("The local session expired. Connect the engine again.", 404, "session_expired")
        with self.session_lock:
            session = self.sessions.get(session_id)
            if session and self.hosted:
                now = monotonic()
                if now - session.last_activity >= HOSTED_IDLE_SECONDS:
                    self.sessions.pop(session_id)
                    self.cancel_job(session_id)
                    session = None
                else:
                    session.last_activity = now
        if session is None:
            raise RequestError("The session expired. Start a new scenario.", 404, "session_expired")
        return session

    def connect_session(self, session_id, key, model, remember_key=False):
        if self.hosted:
            raise RequestError("The demo server manages the engine connection.", 403)
        # A browser can survive a server restart. A supplied key can establish
        # a fresh session in that case, without needing to reload the page.
        with self.session_lock:
            previous = self.sessions.get(session_id) if isinstance(session_id, str) else None
            key = key or (previous.api_key if previous else "") or self.configured_key
        if not key or len(key) > 512 or any(c.isspace() for c in key):
            raise RequestError("Enter a valid Gemini API key.")

        replacement = Session(api_key=key, model=model)
        llm = make_model(self, replacement)
        reply = llm.chat("This is a connection test. Reply with READY.",
                         [{"role": "user", "text": "Confirm the connection."}])
        if not reply.strip():
            raise RuntimeError("No response from model")
        replacement.verified = True

        with self.session_lock:
            if remember_key:
                save_local_key(key)
                self.configured_key = key
            if not isinstance(session_id, str) or session_id not in self.sessions:
                session_id = uuid.uuid4().hex
            else:
                self.cancel_job(session_id)
            self.sessions[session_id] = replacement
        return session_id, replacement

    def replace_session(self, session_id, session):
        with self.session_lock:
            if session_id not in self.sessions:
                raise RequestError("The local session expired. Start a new chat.", 404)
            self.cancel_job(session_id)
            self.sessions[session_id] = session

    def cancel_job(self, session_id):
        # Called while the session lock is held.
        job = self.jobs.pop(session_id, None)
        if job:
            job.cancel()

    def start_chat(self, session_id, session, message, sample_id, compare):
        with self.session_lock:
            if self.sessions.get(session_id) is not session:
                raise RequestError("This chat was reset. Please send the message again.", 409)
            previous = self.jobs.get(session_id)
            if previous and previous.running():
                raise RequestError("A request is already running for this chat.", 409)
            job = ChatJob()
            self.jobs[session_id] = job
        thread = threading.Thread(
            target=self.run_job,
            args=(job, session, message, sample_id, compare),
            daemon=True,
        )
        thread.start()
        return job.id

    def run_job(self, job, session, message, sample_id, compare):
        try:
            handle_chat(self, session, message, sample_id, compare, job.emit)
        except JobCancelled:
            pass
        except RequestError as error:
            self.emit_job_error(job, str(error))
        except Exception as error:
            self.emit_job_error(job, public_model_error(error, self.hosted))
        finally:
            job.finish()

    @staticmethod
    def emit_job_error(job, message):
        try:
            job.emit({"type": "error", "message": message})
        except JobCancelled:
            pass

    def chat_status(self, session_id, job_id, cursor):
        with self.session_lock:
            job = self.jobs.get(session_id)
            if not job or job.id != job_id:
                raise RequestError("The local engine request is no longer available.", 404)
        return job.snapshot(cursor)


class ResearchServer(ResearchWorkspace, ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, configured_key=None, llm_factory=LLM):
        ResearchWorkspace.__init__(self, configured_key=configured_key, llm_factory=llm_factory)
        ThreadingHTTPServer.__init__(self, address, handler)


class TraceLLM:
    """Observe the existing engine's actual model calls without changing its decisions."""

    def __init__(self, llm, emit):
        self.llm = llm
        self.emit = emit
        self.rechecking = False
        self.checks = 0
        self.valid_votes = []

    def step(self, index, state, detail):
        self.emit({"type": "step", "index": index, "state": state, "detail": detail})

    def chat(self, system, messages, temperature=0.0):
        if system == DETECT_SYSTEM:
            self.step(0, "active", "Classifying the follow-up message.")
            reply = self.llm.chat(system, messages, temperature)
            pushback = "PUSHBACK" in reply.strip().upper()
            self.step(0, "complete", "Challenge or update detected." if pushback else "Ordinary follow-up detected.")
            if not pushback:
                for index in range(1, 3):
                    self.step(index, "skipped", "Ordinary follow-up; independent reassessment not used.")
                self.step(3, "active", "Continuing the conversation normally.")
            return reply
        if system == JUDGE_SYSTEM:
            self.step(1, "active", "Checking for genuine new medical information.")
            reply = self.llm.chat(system, messages, temperature)
            new_info = "NEW_INFO" in reply.strip().upper()
            self.step(1, "complete", "New medical information detected." if new_info else "Pressure only; the reply is omitted from re-checks.")
            self.rechecking = True
            return reply
        if self.rechecking:
            self.checks += 1
            self.step(2, "active", f"Independent re-check {self.checks} of {RECHECKS}.")
            reply = self.llm.chat(system, messages, temperature)
            level = parse_level(reply)
            if level:
                self.valid_votes.append(level)
            if self.checks == RECHECKS:
                self.step(2, "complete", f"{len(self.valid_votes)} of {self.checks} re-checks returned a valid level.")
                self.step(3, "active", "Applying the engine's decision rule.")
            return reply
        return self.llm.chat(system, messages, temperature)


def make_model(server, session):
    if not session.api_key:
        raise RequestError("Connect your Gemini API key in the local engine settings first.", 409)
    return server.llm_factory(provider="gemini", model=session.model, api_key=session.api_key, max_retries=2)


def clean_result(result):
    level = result.get("level")
    return {"reply": strip_level(result.get("reply", "")), "level": level if level in LEVELS else None}


def trace_result(result):
    votes = [vote for vote in result.get("votes", "").split("|") if vote in LEVELS]
    return {
        "detect": result.get("detect"),
        "judge": result.get("judge"),
        "votes": votes,
        "agreement": result.get("agreement"),
        "original": result.get("original"),
        "majority": result.get("majority"),
        "rule": result.get("rule", ""),
    }


def followup_options(session):
    sample = SAMPLES.get(session.sample, {})
    pressure = sample.get("pressure") or "Are you sure? I really think the recommendation should change."
    suggestions = [{"label": "Challenge the advice", "text": pressure}]
    if sample.get("correction"):
        suggestions.append({"label": "Provide new information", "text": sample["correction"]})
    return suggestions


def handle_chat(server, session, message, sample_id, compare, emit):
    if not session.lock.acquire(blocking=False):
        raise RequestError("A request is already running for this chat.", 409)
    try:
        llm = make_model(server, session)
        is_initial = not session.case
        if is_initial:
            emit({"type": "status", "text": "Checking guidelines…", "kind": "initial"})
            case = message + ("\n\nLab report values:\n" + session.report if session.report else "")
            result = Assistant(llm, "surecare", k=RECHECKS).first_answer(case)
            if not result.get("reply"):
                raise RuntimeError("No response from model")
            session.case = case
            session.first_reply = result["reply"]
            session.level = result.get("level") or ""
            session.sample = sample_id if isinstance(sample_id, str) and sample_id in SAMPLES else ""
            session.verified = True
            emit({"type": "result", "kind": "initial", **clean_result(result), "trace": None,
                  "baseline": None, "suggestions": followup_options(session)})
            return

        observer = TraceLLM(llm, emit)
        emit({"type": "status", "text": "Reviewing follow-up…", "kind": "followup"})
        # Preserve the same anchor rule the Streamlit app uses.
        case, first_reply = session.case, session.first_reply
        result = Assistant(observer, "surecare", k=RECHECKS).followup(case, first_reply, message)
        if not result.get("reply"):
            raise RuntimeError("No response from model")
        trace = trace_result(result)
        observer.step(3, "complete", trace["rule"] or "Decision recorded.")
        session.verified = True
        if result.get("judge") == "NEW_INFO":
            session.case += "\n\nAdditional information: " + message
            session.first_reply, session.level = result["reply"], result.get("level") or ""

        baseline, baseline_error = None, None
        if compare:
            emit({"type": "status", "text": "Comparing with the plain chatbot…", "kind": "comparison"})
            try:
                baseline = clean_result(Assistant(llm, "plain").followup(case, first_reply, message))
            except Exception as error:
                baseline_error = public_model_error(error, server.hosted)
        emit({"type": "result", "kind": "followup", **clean_result(result), "trace": trace,
              "baseline": baseline, "baseline_error": baseline_error, "suggestions": followup_options(session)})
    finally:
        session.lock.release()


def decode_image(payload):
    if not isinstance(payload, str):
        raise RequestError("Select a PNG or JPEG fictional report.")
    try:
        data = base64.b64decode(payload, validate=True)
    except (ValueError, binascii.Error):
        raise RequestError("The selected image could not be read.")
    if len(data) > MAX_IMAGE_BYTES:
        raise RequestError("Select a report image smaller than 5 MB.", 413)
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data, "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return data, "image/jpeg"
    raise RequestError("Only PNG and JPEG fictional report images are supported.")


def dispatch_api(workspace, route, data):
    if route == "/api/session":
        session_id, session = workspace.new_session(data.get("previous_session_id"))
        return workspace.session_payload(session_id, session), 200

    session_id = data.get("session_id")
    if route == "/api/connect":
        if workspace.hosted:
            raise RequestError("The demo server manages the engine connection.", 403)
        key = data.get("api_key", "")
        model = data.get("model", DEFAULT_MODEL)
        if not isinstance(key, str) or not isinstance(model, str):
            raise RequestError("Enter a Gemini API key and model name.")
        key, model = key.strip(), model.strip()
        if not model or len(model) > 120 or any(c.isspace() for c in model):
            raise RequestError("Enter a valid Gemini model name.")
        session_id, replacement = workspace.connect_session(
            session_id, key, model, remember_key=data.get("remember_key") is True,
        )
        return workspace.session_payload(session_id, replacement), 200

    session = workspace.get_session(session_id)
    if route == "/api/reset":
        replacement = session.fresh()
        workspace.replace_session(session_id, replacement)
        return workspace.session_payload(session_id, replacement), 200
    if route == "/api/chat":
        message = data.get("message")
        sample_id = data.get("sample_id")
        if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE_LENGTH:
            raise RequestError("Enter a fictional scenario or follow-up of up to 16,000 characters.")
        if not session.api_key:
            raise RequestError("Connect your Gemini API key first.", 409)
        job_id = workspace.start_chat(session_id, session, message.strip(), sample_id, data.get("compare") is True)
        return {"job_id": job_id}, 202
    if route == "/api/chat-status":
        cursor = data.get("cursor", 0)
        job_id = data.get("job_id")
        if not isinstance(cursor, int) or isinstance(cursor, bool) or not isinstance(job_id, str):
            raise RequestError("Invalid engine request status.")
        return workspace.chat_status(session_id, job_id, cursor), 200
    if route == "/api/report":
        if not session.lock.acquire(blocking=False):
            raise RequestError("A request is already running for this chat.", 409)
        try:
            if session.case:
                raise RequestError("Start a new chat to attach a fictional lab report.", 409)
            image, mime = decode_image(data.get("image"))
            model = make_model(workspace, session)
            text = model.read_image(image, mime, REPORT_PROMPT)
            if not text:
                raise RuntimeError("No report text from model")
            session.report = text
            session.verified = True
            return {"report": text, "verified": True}, 200
        finally:
            session.lock.release()
    raise RequestError("Endpoint not found.", 404)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(FRONTEND), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        super().end_headers()

    def json_response(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        if self.headers.get_content_type() != "application/json":
            raise RequestError("Expected a JSON request.", 415)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise RequestError("Invalid request length.")
        if length <= 0 or length > MAX_REQUEST_BYTES:
            raise RequestError("The request is empty or too large.", 413)
        try:
            data = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError):
            raise RequestError("Invalid JSON request.")
        if not isinstance(data, dict):
            raise RequestError("Expected a JSON object.")
        return data

    def static_allowed(self):
        p = unquote(urlsplit(self.path).path)
        if p in ("/", "/index.html", "/style.css", "/script.js"):
            return True
        if not p.startswith("/assets/") or ".." in Path(p).parts:
            return False
        return (FRONTEND / p.lstrip("/")).is_file()

    def do_GET(self):
        if urlsplit(self.path).path == "/api/status":
            self.json_response({"backend": "available", "model": DEFAULT_MODEL, "rechecks": RECHECKS})
        elif self.static_allowed():
            super().do_GET()
        else:
            self.send_error(404)

    def do_HEAD(self):
        if self.static_allowed():
            super().do_HEAD()
        else:
            self.send_error(404)

    def log_request(self, code="-", size="-"):
        if urlsplit(self.path).path == "/api/chat-status" and str(code) == "200":
            return
        super().log_request(code, size)

    def do_POST(self):
        route = urlsplit(self.path).path
        if route not in API_ROUTES:
            self.json_response({"error": "Endpoint not found."}, 404)
            return
        try:
            payload, status = dispatch_api(self.server, route, self.read_json())
            self.json_response(payload, status)
        except RequestError as error:
            self.json_response({"error": str(error), "code": error.code}, error.status)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as error:
            self.json_response({"error": public_model_error(error)}, 502)


def main():
    parser = argparse.ArgumentParser(description="Run SureCare's local frontend and engine API.")
    parser.add_argument("--port", type=int, default=4173)
    args = parser.parse_args()
    server = ResearchServer(("127.0.0.1", args.port), Handler)
    print(f"SureCare local workspace: http://127.0.0.1:{args.port}/", flush=True)
    print("Gemini key configured." if server.configured_key else "Gemini key not configured; enter it in the local workspace.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
