"""Image requests through Claude Code. Haiku looks at the frames with the editor's own sign-in.

Every request is one short `claude -p` process without tools, project files, plugins or MCP servers.
Claude Code stores the conversation of a recording on this computer and resumes it by its exact ID.
"""
from functools import partial
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import uuid

import jsonschema

from . import luna, luna_worker
from .core import ScoutError, require

MODEL = "claude-haiku-5-5"
TRANSPORT = "claude-code"
TIMEOUT = 240
SYSTEM = ("You analyse reduced video frames for a film editor. Judge only what is visible. "
          "Return the requested structured data and nothing else.")
# These locate the installation. Everything else about the calling session stays out of the request.
KEEP = ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH")


def environment():
    """Use the claude.ai sign-in. Ignore API keys and the settings of a surrounding session."""
    return {k: v for k, v in os.environ.items()
            if k.upper() in KEEP or not k.upper().startswith(("CLAUDE", "ANTHROPIC"))}


def executable():
    exe = shutil.which("claude")
    # A .cmd launcher would pass the JSON schema through the Windows command interpreter.
    return exe if exe and (os.name != "nt" or exe.lower().endswith(".exe")) else None


def available():
    exe = executable()
    if not exe:
        return False
    try:
        status = subprocess.run([exe, "auth", "status"], capture_output=True, timeout=20,
                                stdin=subprocess.DEVNULL, env=environment())
        info = json.loads(status.stdout)
        return info["loggedIn"] is True and info["authMethod"] == "claude.ai"
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        return False


def message(prompt, images):
    """Number every image. Haiku mixes up neighbouring samples in a long unnumbered message."""
    parts = []
    for slot, im in enumerate(images, 1):
        parts += [dict(type="text", text=f"Slot {slot}:"),
                  dict(type="image", source=dict(type="base64", media_type="image/jpeg", data=luna_worker.jpeg(im)))]
    return json.dumps(dict(type="user", message=dict(role="user", content=[*parts, dict(type="text", text=prompt)])))


def outline(shape):
    """The schema that Claude Code enforces. fit() and decode() apply the strict one afterwards.

    Claude Code rejects a whole answer for one long summary and Haiku writes every item again. Text length
    and extra keys are therefore corrected here. One schema for every batch size keeps the prompt cache.
    """
    if isinstance(shape, list):
        return [outline(v) for v in shape]
    if not isinstance(shape, dict):
        return shape
    result = {k: outline(v) for k, v in shape.items() if k not in ("maxLength", "additionalProperties")}
    if "maxLength" in shape:
        result["description"] = f"At most {shape['maxLength']} characters."
    properties = result.get("properties")
    if properties and "slot" in shape["properties"].get("items", {}).get("items", {}).get("properties", {}):
        rows = properties["items"]
        rows.update(minItems=1, maxItems=luna.LIMIT)
        rows["items"]["properties"]["slot"]["maximum"] = luna.LIMIT
        # Samples come first. A long text before the list sometimes swallowed the list.
        result["properties"] = dict(items=rows, **{k: v for k, v in properties.items() if k != "items"})
    return result


def shorten(text, limit):
    """Cut after the last full sentence that fits, otherwise after a word."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    end = max(head.rfind(mark) for mark in (". ", "; ")) + 1
    return head[:end] if end > limit//2 else head[:limit-1].rsplit(" ", 1)[0] + "…"


def fit(data, shape):
    """Remove unknown keys and shorten text. Everything else must already match."""
    if isinstance(data, dict) and "properties" in shape:
        return {k: fit(v, shape["properties"][k]) for k, v in data.items() if k in shape["properties"]}
    if isinstance(data, list) and isinstance(shape.get("items"), dict):
        return [fit(v, shape["items"]) for v in data]
    if isinstance(data, str) and "maxLength" in shape and "pattern" not in shape:
        return shorten(data, shape["maxLength"])
    return data


def decode(output, returncode, shape, thread=None):
    """Accept one structured answer from Haiku. Never repeat model or account text in an error."""
    try:
        events = [json.loads(line) for line in output.splitlines() if line.strip()]
        result = next((e for e in reversed(events) if e["type"] == "result"), {})
        blocked = any(e["type"] == "rate_limit_event" and e["rate_limit_info"]["status"] == "rejected"
                      for e in events)
        if returncode or result.get("is_error") or not result:
            if result.get("startup_failure_reason") == "resume_target_not_found":
                raise ScoutError("CLAUDE_HISTORY", "Claude Code no longer has this recording conversation.",
                                 "Repeat the analysis to start it again. Accepted observations are saved.", 1)
            if result.get("subtype") == "error_max_structured_output_retries":
                raise ScoutError("CLAUDE_RESPONSE", "Haiku did not return the requested structure.",
                                 "Resume to retry the missing work.", 1)
            if blocked or result.get("api_error_status") == 429:
                raise ScoutError("CLAUDE_LIMIT", "The Claude usage limit is reached.",
                                 "Check /usage in Claude Code. Resume later. Accepted observations are saved.", 1)
            raise ScoutError("CLAUDE_FAILED", "Claude Code could not finish a request "
                             f"({result.get('api_error_status') or result.get('subtype') or returncode}).",
                             "Check the Claude Code sign-in, access to Haiku and the network, then resume.", 1)
        blocks = [(e["message"]["model"], b) for e in events if e["type"] == "assistant"
                  for b in e["message"]["content"]]
        tools = {name for e in events if e["type"] == "system" and e.get("subtype") == "init" for name in e["tools"]}
        tools |= {b["name"] for _, b in blocks if b["type"] == "tool_use"}
        require(tools <= {"StructuredOutput"}, "Unexpected tool during image analysis.",
                "Check the managed Claude Code settings.", "CLAUDE_TOOL")
        require({model for model, _ in blocks} == {MODEL}, "Claude Code changed the model.",
                "Check access to Haiku and the managed model settings.", "CLAUDE_MODEL")
        require(thread is None or result["session_id"] == thread, "The recording conversation changed.",
                code="CLAUDE_THREAD")
        data = fit(result["structured_output"], shape)
        jsonschema.validate(data, shape)
        usage = result["usage"]
        cached = usage["cache_read_input_tokens"]
        return data, dict(
            input_tokens=usage["input_tokens"]+usage["cache_creation_input_tokens"]+cached,
            cached_input_tokens=cached, output_tokens=usage["output_tokens"],
            reasoning_output_tokens=(usage.get("output_tokens_details") or {}).get("thinking_tokens", 0))
    except (ValueError, KeyError, TypeError, AttributeError, jsonschema.ValidationError) as exc:
        raise ScoutError("CLAUDE_RESPONSE", "Invalid or missing Haiku result.",
                         "Resume to retry the missing work.", 1) from exc


def request(prompt, shape, images, *, thread, effort, restart=False):
    """None keeps no history. An empty string starts a recording. A UUID continues it.

    A restart leaves that conversation and starts another one, which the result names in replaces.
    """
    require(len(images) <= luna.LIMIT, "Too many samples for one request.")
    exe = executable()
    if not exe:
        raise ScoutError("CLAUDE_UNAVAILABLE", "Claude Code is missing.",
                         "Install the native Claude Code build and sign in.", 1)
    start = time.monotonic()
    args = [exe, "-p", "--model", MODEL, "--effort", effort, "--system-prompt", SYSTEM,
            "--safe-mode", "--strict-mcp-config", "--tools", "", "--disable-slash-commands", "--no-chrome",
            "--permission-mode", "dontAsk", "--input-format", "stream-json", "--output-format", "stream-json",
            "--verbose", "--json-schema", json.dumps(outline(shape))]
    if thread is None:
        args.append("--no-session-persistence")
    elif thread and not restart:
        args += ["--resume", luna.thread_id(thread)]
    else:
        previous, thread = thread, str(uuid.uuid4())
        args += ["--session-id", thread]
    # Claude Code reports its working directory to the model. Use an empty one with a neutral name.
    home = Path(tempfile.gettempdir())/"sisucutai-vision"
    try:
        home.mkdir(exist_ok=True)
        reply = subprocess.run(args, input=message(prompt, images)+"\n", cwd=home, capture_output=True,
                               encoding="utf-8", errors="replace", timeout=TIMEOUT, env=environment())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ScoutError("CLAUDE_UNAVAILABLE", "Claude Code could not complete a request.",
                         "Check the installation and the network, then resume.", 1) from exc
    data, usage = decode(reply.stdout, reply.returncode, shape, thread)
    if thread is not None:
        usage["thread_id"] = thread
        if restart:
            usage["replaces"] = previous
    return data, dict(count=len(images), effort=effort, transport=TRANSPORT,
                      elapsed_s=round(time.monotonic()-start, 3), **usage)


def invoke(prompt, shape, images=(), views=None):
    """Independent request with the same interface as luna.invoke."""
    data, stats = request(prompt, shape, images, thread=None, effort=luna.EFFORT)
    return (luna.slots(data, views) if views is not None else data), stats


class Haiku(luna.Luna):
    """Independent batches for the pilot, dense and legacy passes."""
    backend = "claude"
    model_id = MODEL

    def bind(self, fn):
        return partial(fn, send=invoke)

    def check(self):
        require(self.cfg.settings["privacy"]["allow_claude_images"] is True,
                "Sending reduced images to Claude is disabled in this configuration.",
                "Ask the editor before setting allow_claude_images = true under [privacy].", "CLAUDE_IMAGES_DISABLED")
        if not available():
            raise ScoutError("MODEL_OFFLINE", "Claude Code with a claude.ai sign-in is required for new images.",
                             "Run claude auth status, or choose Codex with vision --use codex. "
                             "Cached observations remain available.", 1)


class Worker:
    """Continue one conversation per recording. Same interface as the Codex worker."""
    visual_model = MODEL

    def __init__(self):
        self.starts = 0

    def close(self):
        """Nothing stays running between turns."""

    def invoke(self, prompt, shape, images, *, thread, effort, model=MODEL, restart=False):
        require(model == MODEL and (images or thread) and effort in ("low", "medium", "high"),
                "A text-only check needs an existing recording thread.")
        self.starts += 1
        return request(prompt, shape, images, thread=thread, effort=effort, restart=restart)
