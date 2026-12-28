"""One small wrapper around the LLM providers in assistant/config.py.

Gemini (Google AI Studio) and Groq both expose an OpenAI-compatible API,
so a single `openai` client works for either. The provider named in
LLM_PROVIDER is tried first; if it fails (rate limit, outage) and the other
provider has a key, that one is tried next.
"""
import os
import sys
import time

from openai import OpenAI

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from assistant import config  # noqa: E402
import debuglog  # noqa: E402

_clients = {}
_gone = set()   # (provider, model) pairs that returned 404 this session


def _order():
    first = config.LLM_PROVIDER if config.LLM_PROVIDER in config.PROVIDERS else "gemini"
    names = [first] + [n for n in config.PROVIDERS if n != first]
    usable = [n for n in names if config.PROVIDERS[n]["key"]]
    if not usable:
        raise RuntimeError("No LLM key set. Put GEMINI_API_KEY (or GROQ_API_KEY) in the .env file.")
    return usable


def _client(name):
    if name not in _clients:
        p = config.PROVIDERS[name]
        # No built-in retries: on a limit or busy error, moving to the next model is faster.
        # 6 s: a normal answer takes 1-2 s; a model that hangs (2026-12-17: 15.6 s, then the next one
        # answered in 1.9 s) is given up quickly, so the patient never waits for it.
        _clients[name] = OpenAI(api_key=p["key"], base_url=p["url"], max_retries=0, timeout=AI_TIMEOUT)
    return _clients[name]


AI_TIMEOUT = 6           # seconds a model gets before the next one is tried


def _reason(e):
    """Short, readable error text (the API's message, not just 'Error code: 404')."""
    body = getattr(e, "body", None)
    if isinstance(body, list) and body:
        body = body[0]
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict) and err.get("message"):
            return f"{getattr(e, 'status_code', '')} {err['message']}".strip()
    return str(e)


def _ask(name, model, messages, response_format, tokens, purpose, errors):
    """One request to one model: its reply text, or None (the error is noted in `errors`)."""
    import usage
    kwargs = {"model": model, "messages": messages}
    if response_format:
        kwargs["response_format"] = response_format
    key, start = name.upper() + "_API_KEY", time.monotonic()
    try:
        r = _client(name).chat.completions.create(**kwargs)
        real = getattr(getattr(r, "usage", None), "total_tokens", None)
        usage.used(model, real if isinstance(real, int) else tokens)
        debuglog.event("ai", name, model, key, debuglog.ms_since(start), True, purpose=purpose)
        return r.choices[0].message.content
    except Exception as e:  # try the next model / provider
        reason = _reason(e)
        usage.used(model, tokens)                    # Google counts refused requests too
        if usage.is_limit(e):
            usage.refused(model, reason)             # rest it: the next request goes elsewhere at once
        debuglog.event("ai", name, model, key, debuglog.ms_since(start), False, purpose=purpose,
                       error=reason[:120])
        if getattr(e, "status_code", None) == 404:   # retired: don't retry it this session
            _gone.add((name, model))
        print(f"[llm] {name}/{model} failed: {reason[:200]}", file=sys.stderr)
        errors.append(f"{name}/{model}: {reason[:200]}")
        return None


def chat(messages, response_format=None):
    """Try each provider (and each of its models) in order; return the first reply text.
    A model at its free-tier limit (usage.py) is skipped without asking it, but only to save time:
    if every model looks full, they are asked anyway (the counts are estimates), never just failed."""
    import usage
    errors, skipped = [], []
    purpose = sys._getframe(1).f_code.co_name        # which question this was, for the timing log
    tokens = usage.estimate_tokens(sum(len(str(m.get("content", ""))) for m in messages)
                                   + len(str(response_format or "")))
    for name in _order():
        for model in config.PROVIDERS[name]["models"]:
            if (name, model) in _gone:
                continue
            free, why = usage.ready(model, tokens)
            if not free:
                debuglog.event("ai", name, model, name.upper() + "_API_KEY", 0, False, purpose=purpose,
                               error="skipped: " + why, skipped=True)
                errors.append(f"{name}/{model}: skipped, {why}")
                skipped.append((name, model))
                continue
            reply = _ask(name, model, messages, response_format, tokens, purpose, errors)
            if reply is not None:
                return reply
    for name, model in skipped:                      # everything looked full: try them all the same
        if (name, model) not in _gone:
            reply = _ask(name, model, messages, response_format, tokens, purpose, errors)
            if reply is not None:
                return reply
    raise RuntimeError("All LLM providers failed:\n  " + "\n  ".join(errors))
