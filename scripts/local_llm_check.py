#!/usr/bin/env python3
"""Does the university's open-model server answer as LiteRev will ask it? Check it, for free.

Before the panel hands it a role (LLM_LOCAL_ROLES), from the machine that will call it (the API
server reads LOCAL_LLM_BASE_URL, LOCAL_LLM_API_KEY and LOCAL_LLM_MODEL from its canonical env file):

  1. the server lists its models (`GET /models`), and the one LOCAL_LLM_MODEL names is among them;
  2. one small request shaped as the passes over the articles send theirs (a JSON schema, a
     ceiling on the answer, temperature 0), through `local_provider` itself: the answer parses,
     with its latency and its output tokens per second;
  3. optionally (`--long N`), a prompt of about N thousand tokens, to see the context window take
     what the structured extraction sends (EXTRACTION_MAX_CHARS, 300,000 characters by default,
     some 75,000 tokens): a smaller window sends those calls to OpenAI.

It prints counts, booleans and timings only, never the address, the key nor an answer: the
server's logs are public. Nothing is metered: the node bills nothing per token.

  python3 scripts/local_llm_check.py
  python3 scripts/local_llm_check.py --long 60
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

SCHEMA = {"name": "check", "strict": True, "schema": {
    "type": "object", "additionalProperties": False, "required": ["population", "n"],
    "properties": {"population": {"type": "string"}, "n": {"type": ["integer", "null"]}}}}
ABSTRACT = ("Background: Influenza-like illness was monitored in 1,204 children under five attending "
            "primary care in Geneva during the 2023-2024 season. Methods: weekly sentinel reports. "
            "Results: the peak came in week 52.")


def _call(model: str, prompt: str, ceiling: int) -> tuple[float, object]:
    import local_provider as lp
    started = time.monotonic()
    resp = lp.create({"model": model, "temperature": 0, "seed": 42, "max_completion_tokens": ceiling,
                      "response_format": {"type": "json_schema", "json_schema": SCHEMA},
                      "messages": [{"role": "system", "content": "Extract the study population and its "
                                    "size from the abstract. Answer in JSON."},
                                   {"role": "user", "content": prompt}]}, timeout=900)
    return time.monotonic() - started, resp


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--role", choices=("bulk", "write", "chat"), default="bulk")
    ap.add_argument("--long", type=int, default=0, help="also send a prompt of about N thousand tokens")
    a = ap.parse_args(argv)
    try:
        from env_files import load_env
        load_env()
    except Exception:                                        # noqa: BLE001 - the environment alone
        pass
    import llm_usage
    import local_provider as lp

    print(f"== server named {bool(lp.base_url())} | key set {lp.has_key()} | "
          f"model named for {a.role} {bool(lp.served_model(a.role))}")
    model = llm_usage.local_model_for(a.role)
    if not model:
        print("== nothing to check: set LOCAL_LLM_BASE_URL and LOCAL_LLM_MODEL")
        return 1
    try:
        listed = [m.id for m in lp._client(False, 0).models.list()]
        print(f"== models listed {len(listed)} | the named one among them {lp.bare(model) in listed}")
    except Exception as e:                                   # noqa: BLE001 - said, never fatal
        print(f"== listing the models failed ({lp.category_of(e)[0]}); the call below says more")
    try:
        took, resp = _call(model, ABSTRACT, 400)
    except Exception as e:                                   # noqa: BLE001 - said by its category
        print(f"== the test call failed: {getattr(e, 'category', type(e).__name__)}")
        return 2
    content = resp.choices[0].message.content or ""
    try:
        answer = json.loads(content)
        parsed = isinstance(answer, dict) and set(answer) >= {"population", "n"}
        right = parsed and answer.get("n") == 1204
    except ValueError:
        parsed = right = False
    usage = getattr(resp, "usage", None)
    out_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
    print(f"== test call: {took:.1f} s | output tokens {out_tokens} | "
          f"{(out_tokens / took if took else 0):.0f} tokens/s | JSON as asked {parsed} | size read right {right} | "
          f"finish {getattr(resp.choices[0], 'finish_reason', '?')}")
    if a.long > 0:
        filler = (ABSTRACT + " ") * max(1, (a.long * 1000) // 60)
        try:
            took, resp = _call(model, filler, 400)
            usage = getattr(resp, "usage", None)
            print(f"== long prompt: {took:.1f} s | prompt tokens {getattr(usage, 'prompt_tokens', '?')} | taken")
        except Exception as e:                               # noqa: BLE001 - said by its category
            print(f"== long prompt refused: {getattr(e, 'category', type(e).__name__)} | "
                  f"too long for its window {bool(getattr(e, 'too_long', False))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
