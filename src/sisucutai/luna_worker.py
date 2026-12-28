"""One local Codex app-server per active recording slot. No daemon or network listener."""
import base64
import io
import json
import queue
import shutil
import subprocess
import tempfile
import threading
import time

import jsonschema

from . import luna
from .core import ScoutError, require

ASTRA = "gpt-6.3-astra"


def jpeg(image):
    """Encode reduced pixels without metadata. Both services receive exactly these bytes."""
    require(max(image.size) <= 768, "Only reduced images can be sent for analysis.")
    rgb = image.convert("RGB")
    rgb.info.clear()
    out = io.BytesIO()
    rgb.save(out, "JPEG", quality=90)
    return base64.b64encode(out.getvalue()).decode("ascii")


def attachment(image):
    return dict(type="image", url="data:image/jpeg;base64," + jpeg(image))


def _reader(stream, inbox):
    try:
        for line in stream:
            inbox.put(json.loads(line))
    except (ValueError, OSError):
        pass
    finally:
        inbox.put(None)


class Worker:
    """The coordinator leases a worker exclusively until that recording's final turn."""
    visual_model = luna.MODEL

    def __init__(self):
        self.home = self.proc = self.reader = None
        self.thread = None
        self.model = luna.MODEL
        self.seq = self.starts = 0

    def close(self):
        proc, self.proc = self.proc, None
        self.thread = None
        if proc:
            try:
                proc.stdin.close()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait()
            self.reader.join(timeout=2)
            proc.stdout.close()
        if self.home:
            self.home.cleanup()
            self.home = None

    def _send(self, **msg):
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def _read(self):
        msg = self.inbox.get(timeout=max(0, self.deadline-time.monotonic()))
        if msg is None:
            raise OSError("Codex exited")
        if "id" in msg and "method" in msg:
            raise ScoutError("CODEX_TOOL", "Unexpected server request. No tools are allowed.")
        return msg

    def _request(self, method, **params):
        self.seq += 1
        self._send(id=self.seq, method=method, params=params)
        while True:
            msg = self._read()
            if msg.get("id") != self.seq:
                continue
            if "error" in msg:
                code = msg["error"].get("code")
                raise ScoutError("CODEX_FAILED", f"Codex rejected {method} ({code}).",
                                 "Check Codex sign-in, session history and model access.", 1)
            return msg["result"]

    def _open(self):
        self.home = tempfile.TemporaryDirectory(prefix="scout_worker_")
        self.inbox = queue.Queue()
        args = [shutil.which("codex") or "codex", "app-server", "--listen", "stdio://",
                "--forced-login-method", "chatgpt", "-c", 'web_search="disabled"',
                "-c", "project_doc_max_bytes=0"]
        for feature in ("shell_tool", "multi_agent", "multi_agent_v2", "plugins", "apps", "hooks"):
            args.extend(["--disable", feature])
        self.proc = subprocess.Popen(args, cwd=self.home.name, env=luna.environment(),
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace")
        self.starts += 1
        self.reader = threading.Thread(target=_reader, args=(self.proc.stdout, self.inbox), daemon=True)
        self.reader.start()
        self._request("initialize", clientInfo=dict(name="sisucutai", title="SisuCutAI", version="1.0"))
        self._send(method="initialized")

    def _bind(self, thread, model=luna.MODEL):
        require(model == luna.MODEL or (model == ASTRA and not thread),
                "Only Luna can resume a recording thread.", code="CODEX_THREAD")
        if thread:
            luna.thread_id(thread)
        if self.proc is None:
            self._open()
        if thread and thread == self.thread and self.model == model:
            return
        if self.thread:
            self._request("thread/unsubscribe", threadId=self.thread)
        params = dict(model=model, sandbox="read-only", approvalPolicy="never", cwd=self.home.name,
                      config={"web_search":"disabled", "project_doc_max_bytes":0})
        if thread:
            info = self._request("thread/resume", threadId=thread, **params)
        else:
            info = self._request("thread/start", ephemeral=model == ASTRA, **params)
        current = luna.thread_id(info["thread"]["id"])
        require(info["model"] == model and (not thread or current == thread) and
                (thread or current != self.thread),
                "Codex changed the model or recording conversation.", code="CODEX_THREAD")
        self.thread = current
        self.model = model

    def _turn(self, prompt, shape, images, effort):
        parts = [attachment(im) for im in images]
        parts.append(dict(type="text", text=prompt, text_elements=[]))
        turn = self._request("turn/start", threadId=self.thread, model=self.model, effort=effort,
                             input=parts, outputSchema=shape)["turn"]["id"]
        last = answer = None
        while True:
            msg = self._read()
            p = msg.get("params", {})
            if p.get("threadId") != self.thread or p.get("turnId", turn) != turn:
                continue
            method = msg.get("method")
            if method == "item/completed":
                item = p["item"]
                if item["type"] == "agentMessage":
                    answer = item["text"]
                elif item["type"] not in ("userMessage", "reasoning", "contextCompaction"):
                    raise ScoutError("CODEX_TOOL", "Unexpected Codex action during image analysis.")
            if method == "thread/tokenUsage/updated":
                last = p["tokenUsage"]["last"]
            if method == "turn/completed" and p["turn"]["id"] == turn:
                require(p["turn"]["status"] == "completed", "Codex could not finish this turn.",
                        "Check service health and account limits before resuming.", code="CODEX_FAILED")
                break
        data = json.loads(answer)
        jsonschema.validate(data, shape)
        usage = dict(count=len(images), thread_id=self.thread, effort=effort, transport="app-server",
                     input_tokens=last["inputTokens"], cached_input_tokens=last["cachedInputTokens"],
                     output_tokens=last["outputTokens"], reasoning_output_tokens=last.get("reasoningOutputTokens", 0))
        require(usage["input_tokens"] >= usage["cached_input_tokens"] >= 0 and usage["output_tokens"] > 0,
                "Invalid Codex token counts.", code="CODEX_RESPONSE")
        return data, usage

    def invoke(self, prompt, shape, images, *, thread, effort, model=luna.MODEL):
        require(len(images) <= luna.LIMIT and (images or thread) and effort in ("low","medium","high"),
                "A text-only check needs an existing recording thread.")
        start = time.monotonic()
        self.deadline = start + 240
        try:
            self._bind(thread, model)
            data, usage = self._turn(prompt, shape, images, effort)
            usage["elapsed_s"] = round(time.monotonic()-start, 3)
            return data, usage
        except ScoutError:
            self.close()
            raise
        except (OSError, queue.Empty, ValueError, TypeError, KeyError, AttributeError,
                jsonschema.ValidationError) as exc:
            self.close()
            code = "CODEX_UNAVAILABLE" if isinstance(exc, (OSError, queue.Empty)) else "CODEX_RESPONSE"
            raise ScoutError(code, "Lost Codex worker or invalid turn.",
                             "Resume from the last saved turn.", 1) from exc
