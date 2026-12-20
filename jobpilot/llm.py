"""AI backends (PLAN R9, R10, R13).

Every backend returns schema-validated output or raises LLMError. Job descriptions are
untrusted input: the Claude CLI runs with no tools, no MCP servers, no user settings or
hooks, no saved session, in an empty working directory.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
from typing import TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    pass


def _strip_fence(t: str) -> str:
    t = t.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t[3:]
        t = t.rsplit("```", 1)[0]
    i, j = t.find("{"), t.rfind("}")
    return t[i:j + 1] if i >= 0 and j > i else t


def _schema(model: type[BaseModel]) -> dict:
    """Plain JSON schema: no numeric/length constraints (validated in Python instead),
    every object closed with additionalProperties:false, every property required."""
    schema = model.model_json_schema()

    def walk(node):
        if isinstance(node, dict):
            for k in ("minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems", "title", "default"):
                node.pop(k, None)
            if node.get("type") == "object" and "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node["properties"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    return schema


class Backend:
    """Each call stores its token usage thread-locally; callers read it with last_usage()."""
    name = "base"

    def __init__(self, ai_cfg):
        self.cfg = ai_cfg
        self._tl = threading.local()

    def _set_usage(self, model: str, inp: int = 0, out: int = 0, cache_read: int = 0,
                   cache_write: int = 0, cost: float = 0.0) -> None:
        self._tl.usage = {"model": model, "input": int(inp or 0), "output": int(out or 0),
                          "cache_read": int(cache_read or 0), "cache_write": int(cache_write or 0),
                          "cost_usd": float(cost or 0)}

    def last_usage(self) -> dict | None:
        u = getattr(self._tl, "usage", None)
        self._tl.usage = None
        return u

    def json(self, system: str, prompt: str, out: type[T], model: str, effort: str = "low") -> T:
        raise NotImplementedError

    def text(self, system: str, prompt: str, model: str, effort: str = "medium") -> str:
        raise NotImplementedError


class ClaudeCLI(Backend):
    name = "claude_cli"

    def _run(self, system: str, prompt: str, model: str, effort: str, schema: dict | None) -> dict:
        env = dict(os.environ)
        # Each job posting is sent once; the CLI's 1-hour cache write costs 2x input for no reuse.
        env.setdefault("DISABLE_PROMPT_CACHING", "1")
        exe = shutil.which("claude")
        if not exe:
            raise LLMError("claude CLI not found on PATH")
        cmd = [exe, "-p", "--tools", "", "--strict-mcp-config", "--setting-sources", "",
               "--no-session-persistence", "--model", model, "--effort", effort,
               "--output-format", "json", "--system-prompt", system]
        if schema:
            cmd += ["--json-schema", json.dumps(schema)]
        with tempfile.TemporaryDirectory(prefix="jobpilot-llm-") as cwd:
            try:
                p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=cwd,
                                   timeout=self.cfg.timeout_seconds, env=env)
            except subprocess.TimeoutExpired as e:
                raise LLMError(f"claude timed out after {self.cfg.timeout_seconds}s") from e
        try:
            data = json.loads(p.stdout)
        except json.JSONDecodeError as e:
            raise LLMError(f"claude exit {p.returncode}: {(p.stderr or p.stdout)[-300:]}") from e
        u = data.get("usage") or {}
        self._set_usage(model, u.get("input_tokens"), u.get("output_tokens"), u.get("cache_read_input_tokens"),
                        u.get("cache_creation_input_tokens"), data.get("total_cost_usd"))
        if data.get("is_error") or data.get("subtype") != "success":
            raise LLMError(f"claude error: {str(data.get('result'))[:300]}")
        return data

    def json(self, system, prompt, out, model, effort="low"):
        """Token diet: one turn of plain JSON, validated here. (`--json-schema` costs a second model
        turn that repeats the whole answer — measured ~2.5x the output tokens.) Falls back to it
        only if the plain answer doesn't validate."""
        sys2 = (system + "\n\nReply with ONLY one minified JSON object (no prose, no code fence) matching "
                "this JSON schema:\n" + json.dumps(_schema(out), separators=(",", ":")))
        try:
            data = self._run(sys2, prompt, model, effort, None)
            return out.model_validate_json(_strip_fence(data.get("result") or ""))
        except (ValidationError, LLMError) as first:
            first_usage = self.last_usage()
            if isinstance(first, LLMError) and "timed out" in str(first):
                self._tl.usage = first_usage
                raise
        data = self._run(system, prompt, model, effort, _schema(out))
        u = self._tl.usage or {}
        for k in ("input", "output", "cache_read", "cache_write", "cost_usd"):
            u[k] = u.get(k, 0) + (first_usage or {}).get(k, 0)     # account for both attempts
        raw = data.get("structured_output")
        if raw is None:
            try:
                raw = json.loads(data.get("result") or "")
            except json.JSONDecodeError as e:
                raise LLMError("no structured output returned") from e
        try:
            return out.model_validate(raw)
        except ValidationError as e:
            raise LLMError(f"output failed validation: {e.errors()[:2]}") from e

    def text(self, system, prompt, model, effort="medium"):
        return str(self._run(system, prompt, model, effort, None).get("result") or "")


class AnthropicAPI(Backend):
    """Needs `pip install anthropic` and credentials (`ant auth login` or ANTHROPIC_API_KEY)."""
    name = "anthropic_api"
    _ALIASES = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5"}

    def __init__(self, ai_cfg):
        super().__init__(ai_cfg)
        try:
            import anthropic
        except ImportError as e:
            raise LLMError("anthropic_api backend needs: .venv/bin/pip install anthropic") from e
        self._anthropic = anthropic
        self.client = anthropic.Anthropic(timeout=float(ai_cfg.timeout_seconds), max_retries=2)

    def _call(self, system, prompt, model, effort, schema):
        model = self._ALIASES.get(model, model)
        kwargs: dict = dict(model=model, max_tokens=16000, system=system,
                            messages=[{"role": "user", "content": prompt}],
                            output_config={"effort": effort, **({"format": {"type": "json_schema", "schema": schema}} if schema else {})})
        if model in ("claude-opus-5-5", "claude-fable-5-2", "claude-sonnet-5-5"):
            # Server-side fallback on a refusal, routed by category (see Anthropic docs).
            kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
            create = self.client.beta.messages.create
        else:
            create = self.client.messages.create
        try:
            resp = create(**kwargs)
        except self._anthropic.APIError as e:
            raise LLMError(f"Anthropic API: {e}") from e
        u = resp.usage
        self._set_usage(model, u.input_tokens, u.output_tokens, getattr(u, "cache_read_input_tokens", 0),
                        getattr(u, "cache_creation_input_tokens", 0))
        if resp.stop_reason == "refusal":
            raise LLMError("model declined this request")
        return "".join(b.text for b in resp.content if b.type == "text")

    def json(self, system, prompt, out, model, effort="low"):
        txt = self._call(system, prompt, model, effort, _schema(out))
        try:
            return out.model_validate_json(txt)
        except ValidationError as e:
            raise LLMError(f"output failed validation: {e.errors()[:2]}") from e

    def text(self, system, prompt, model, effort="medium"):
        return self._call(system, prompt, model, effort, None)


class Ollama(Backend):
    """Free + fully local. `brew install ollama && ollama pull llama3.1:8b`."""
    name = "ollama"

    def _call(self, system, prompt, schema):
        import requests
        body = {"model": self.cfg.ollama_model, "stream": False, "options": {"temperature": 0},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
        if schema:
            body["format"] = schema
        try:
            r = requests.post("http://127.0.0.1:11434/api/chat", json=body, timeout=self.cfg.timeout_seconds)
            r.raise_for_status()
        except requests.RequestException as e:
            raise LLMError(f"ollama: {e} (is `ollama serve` running?)") from e
        d = r.json()
        self._set_usage(self.cfg.ollama_model, d.get("prompt_eval_count"), d.get("eval_count"))
        return d["message"]["content"]

    def json(self, system, prompt, out, model, effort="low"):
        try:
            return out.model_validate_json(self._call(system, prompt, _schema(out)))
        except ValidationError as e:
            raise LLMError(f"output failed validation: {e.errors()[:2]}") from e

    def text(self, system, prompt, model, effort="medium"):
        return self._call(system, prompt, None)


def get_backend(ai_cfg) -> Backend | None:
    return {"claude_cli": ClaudeCLI, "anthropic_api": AnthropicAPI, "ollama": Ollama}.get(ai_cfg.backend, lambda c: None)(ai_cfg)
