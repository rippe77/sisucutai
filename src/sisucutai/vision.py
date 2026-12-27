"""Validated, loopback-only inference with deterministic offline fixtures."""
import base64
import http.client
from io import BytesIO
import json
import math
import re
import shutil
import sys
import time
from urllib.parse import urlsplit

from .core import ROOT, ScoutError, digest, load, require, run

SCHEMA = load(ROOT / "templates/observation.schema.json")
PROMPT = (ROOT / "templates/observation-prompt.txt").read_text(encoding="utf-8-sig")


def request(cfg, route, payload=None):
    url = urlsplit(cfg.vision["endpoint"])
    require(url.scheme == "http" and url.netloc and not url.username and not url.password
            and url.hostname in ("localhost", "127.0.0.1", "::1") and url.path in ("", "/")
            and not url.query and not url.fragment, "Only a loopback Ollama endpoint is allowed.")
    # Direct connection, no redirects and no environment proxy.
    conn = http.client.HTTPConnection("::1" if url.hostname == "::1" else "127.0.0.1", url.port or 80,
                                      timeout=120 if payload else 3)
    try:
        conn.request("POST" if payload else "GET", "/api/" + route,
                     json.dumps(payload).encode() if payload else None, {"Content-Type": "application/json"})
        reply = conn.getresponse()
        data = json.loads(reply.read(4_000_000))
        if reply.status != 200 or "error" in data:
            if re.search(r"memory|out of memory|cuda|oom", str(data.get("error")), re.I):
                raise MemoryError
            raise ValueError("Ollama error")
        return data
    finally:
        conn.close()


def model(cfg):
    name = cfg.vision["model"]
    if cfg.vision["backend"] == "mock":
        return "mock-v3"
    try:
        models = request(cfg, "tags")["models"]
        return next((m["digest"] for m in models if m["name"] == name), None)
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException, MemoryError):
        return None


def usage(cfg, probe_model=True):
    info = {}
    if probe_model and cfg.vision["backend"] == "ollama":
        try:
            for m in request(cfg, "ps")["models"]:
                if m["name"] == cfg.vision["model"]:
                    size, vram = m.get("size"), m.get("size_vram")
                    info.update(model_bytes=size, vram_bytes=vram)
                    if size is not None and vram is not None:
                        info["cpu_resident_bytes"] = max(0, size-vram)
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException, MemoryError):
            pass
    if tool := shutil.which("nvidia-smi"):
        try:
            info["gpu"] = run([tool, "--query-gpu=name,memory.total,memory.used,utilization.gpu",
                               "--format=csv,noheader"], 8).decode(errors="replace").strip()
        except ScoutError:
            pass
    return info


def validate(obs, views):
    import jsonschema
    jsonschema.validate(obs, SCHEMA)
    require(obs["best_view"] is None or obs["best_view"] in views, "Unknown view.")
    require(all(obs[k] is None or math.isfinite(obs[k]) for k in ("confidence", "interest", "clarity", "occlusion")),
            "Invalid score.")
    return obs


def fixture(t, views):
    phase = (t // 4000) % 4
    return dict(tags=[["landscape"], ["ski_turn"], ["snow_spray"], ["reaction"]][phase],
                best_view=next(iter(views)), evidence="Synthetic fixture. Tags simulate story beats.",
                interest=0.85 if t % 4000 < 2000 else 0.45, clarity=0.8, confidence=0.9, occlusion=0.0)


class Vision:
    def __init__(self, cat, *, output=False):
        self.cat, self.cfg = cat, cat.cfg
        v = self.cfg.vision
        self.backend = v["backend"]
        require(self.backend in ("ollama", "mock"), "Local vision requires the Ollama or mock backend.")
        self.name = v["model"]
        self.opts = {k: v[k] for k in ("num_ctx", "num_predict", "temperature")}
        self.live = model(self.cfg)
        key = digest(self.backend, self.name, v["endpoint"])
        if self.live:
            cat.put("model", key, self.live)
        self.model_id = self.live or cat.get("model", key)
        self.prompt = (ROOT / "templates/output-prompt.txt").read_text(encoding="utf-8-sig") if output else PROMPT
        self.key = digest(self.backend, self.name, self.model_id, self.prompt, SCHEMA, self.opts, "compact-v2")
        self.calls = self.retries = 0

    def inference_key(self, views):
        if list(views) == ["flat"]:
            return digest(self.key, self.response_format(views))
        return self.key

    @staticmethod
    def response_format(views):
        if list(views) != ["flat"]:
            return SCHEMA
        # A decoded single view has no numbered direction to select.
        return dict(SCHEMA, properties=dict(SCHEMA["properties"],
                                            best_view={"type":"string", "enum":["flat"]}))

    def observe(self, sample, image, views, t):
        if not self.live:
            raise ScoutError("MODEL_OFFLINE", "No local model for missing samples.",
                             "Start Ollama with the configured model or use a completed catalogue.", 1)
        if self.backend == "mock":
            self.calls += 1
            return fixture(t, views), image.size
        import jsonschema
        v = self.cfg.vision
        prompt = self.prompt.replace("{view_ids}", ", ".join(views))
        correction = ""
        for attempt in range(1 + min(2, max(0, v["retry_limit"]))):
            if attempt:
                time.sleep(0.25 * attempt)
                self.retries += 1
            buf = BytesIO()
            image.save(buf, "JPEG", quality=90)
            data = dict(model=self.name, format=self.response_format(views), stream=False, options=self.opts, think=False,
                        messages=[dict(role="user", content=prompt+correction,
                                       images=[base64.b64encode(buf.getvalue()).decode("ascii")])])
            self.calls += 1
            try:
                response = request(self.cfg, "chat", data)
                obs = json.loads(response["message"]["content"])
                return validate(obs, views), image.size
            except MemoryError:
                image = image.resize(tuple(max(1, int(x*.75)) for x in image.size))
                self.cat.error(sample, "MEMORY", str(image.size))
                print(f"Reduced local image to {image.size} after memory failure.", file=sys.stderr)
            except jsonschema.ValidationError as exc:
                # Only report schema fields, never log the raw response or arbitrary media text.
                field = next(iter(exc.absolute_path), "record")
                if field not in SCHEMA["properties"]:
                    field = "record"
                hint = {"tags":"Use three unique lowercase tags with underscores instead of spaces.",
                        "evidence":"Write a single short sentence of eight words at most.",
                        "best_view":"Use one of the specified view IDs or null."}.get(
                            field, "Use a decimal between zero and one for every score.")
                correction = f"\nCheck {field}. {hint}"
                detail = f"{field} failed {exc.validator}"
                self.cat.error(sample, "RETRY", detail)
                print(f"Invalid local observation. {detail}.", file=sys.stderr, flush=True)
            except (ValueError, KeyError, TypeError, OSError, http.client.HTTPException, ScoutError) as exc:
                detail = type(exc).__name__
                correction = "\nUse only the given view IDs. Return a short valid JSON object."
                self.cat.error(sample, "RETRY", detail)
                print(f"Local observation failed ({detail}).", file=sys.stderr, flush=True)
        raise ScoutError("VISION_FAILED", "Invalid or missing local result.", "Repeat analyze to resume.", 1)
