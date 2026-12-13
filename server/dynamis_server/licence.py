"""May a model's inference be sold? A rules pass over the licence id, then, if enabled, an LLM's reading of the text.

Both are advice: the operator decides on /admin, and the decision is logged. Only public text leaves the relay: the
licence id, name and the licence file published with the model.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from typing import Any

from . import governance

VERDICTS = ("allowed", "not_allowed", "unclear")
# Licence ids as Hugging Face cards give them (SPDX where one exists).
PERMISSIVE = {"apache-2.0", "mit", "bsd-2-clause", "bsd-3-clause", "isc", "cc0-1.0", "unlicense", "cc-by-4.0",
              "cc-by-sa-4.0", "cc-by-3.0", "artistic-2.0", "bsl-1.0", "zlib", "mpl-2.0", "openrail", "openrail++",
              "bigscience-openrail-m", "creativeml-openrail-m", "afl-3.0", "ecl-2.0", "wtfpl", "postgresql", "ncsa"}
CONDITIONAL = {  # commercial use allowed under the licence's own conditions, which the operator should read
    "llama2": "Meta Llama 2 Community License: commercial use allowed; a separate licence above 700 million monthly users.",
    "llama3": "Meta Llama 3 Community License: commercial use allowed; attribution; a separate licence above 700 million monthly users.",
    "llama3.1": "Meta Llama 3.1 Community License: as Llama 3.",
    "llama3.2": "Meta Llama 3.2 Community License: as Llama 3.",
    "llama3.3": "Meta Llama 3.3 Community License: as Llama 3.",
    "gemma": "Gemma Terms of Use: commercial use allowed; Google's prohibited use policy applies.",
    "qwen": "Qwen licence: commercial use allowed; a separate licence above 100 million monthly users.",
    "tongyi-qianwen": "Tongyi Qianwen licence: commercial use allowed; a separate licence above 100 million monthly users.",
    "deepseek": "DeepSeek model licence: commercial use allowed; use-based restrictions apply.",
}
NON_COMMERCIAL = re.compile(r"(^|[-_. ])nc($|[-_. ])|non[-_ ]?commercial|research[-_ ]?only|research[-_ ]licen[cs]e|"
                            r"^mrl$|mistral[-_ ]research|^cc-by-nc|academic", re.I)


def rules(licence: dict[str, Any]) -> dict[str, Any]:
    lid = str(licence.get("id") or "unknown").lower()
    name = str(licence.get("name") or "")
    if NON_COMMERCIAL.search(lid) or NON_COMMERCIAL.search(name):
        return {"verdict": "not_allowed", "reasons": [f"the licence id {lid!r} marks non-commercial or research use"]}
    if lid in PERMISSIVE:
        return {"verdict": "allowed", "reasons": [f"{lid} is a permissive licence that allows commercial use"]}
    if lid in CONDITIONAL:
        return {"verdict": "allowed", "reasons": [CONDITIONAL[lid]], "conditions": True}
    return {"verdict": "unclear", "reasons": [f"the licence {lid!r}{' (' + name + ')' if name else ''} is not one the rules know"]}


PROMPT = """You read a machine-learning model's licence for an operator who wants to SELL INFERENCE: run the model on
GPUs and charge outside buyers for its answers (no redistribution of the weights).
Answer with JSON only: {"verdict": "allowed" | "not_allowed" | "unclear", "reasons": [short strings],
"quotes": [exact short clauses from the text that decide it], "conditions": [obligations the operator must meet]}.
"allowed" only if the text permits commercial use of the model's outputs or of the model as a hosted service.
"not_allowed" if it forbids commercial use, limits use to research or evaluation, or forbids offering the model as a
service. "unclear" if the text is missing, truncated or ambiguous. Quote the text; do not invent clauses."""


def analyse(licence: dict[str, Any], text: str, settings: dict[str, Any] | None = None, key: str | None = None,
            timeout: float = 60) -> dict[str, Any]:
    """The configured model's verdict on the licence text. Raises RuntimeError when the endpoint fails."""
    s = settings or governance.licence_settings()
    key = governance.licence_key() if key is None else key
    base, model = str(s.get("baseUrl") or "").rstrip("/"), str(s.get("model") or "")
    if not base.startswith("https://") or not model:
        raise RuntimeError("the licence analyser needs an https base URL and a model name")
    if not key:
        raise RuntimeError("no API key is set for the licence analyser")
    content = (f"Licence id: {licence.get('id')}\nLicence name: {licence.get('name') or '-'}\n"
               f"Licence link: {licence.get('link') or '-'}\n\nLicence text:\n{text[:60000] or '(no licence file)'}")
    # Room for a reasoning model's thinking before its answer; non-thinking models stop long before this.
    body = {"model": model, "temperature": 0, "max_tokens": 4000, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": content}]}
    req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", "authorization": "Bearer " + key,
                                          "user-agent": "dynamis-licence-check/1"})
    started = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            reply = json.loads(r.read(2 << 20))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{base} answered {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"{base} did not answer: {e}") from None
    try:
        msg = reply["choices"][0]["message"]
        if not (msg.get("content") or "").strip() and msg.get("reasoning_content"):
            # Seen 2026-12-12: DeepSeek's "deepseek-flash" thinks first and can run out of tokens before answering;
            # "deepseek-chat" is the same model without thinking.
            raise RuntimeError(f"{model} spent its whole answer on reasoning; choose a non-thinking model "
                               "(for DeepSeek: deepseek-chat)")
        raw = msg["content"]
        raw = raw[raw.index("{"):raw.rindex("}") + 1]
        out = json.loads(raw)
    except (KeyError, IndexError, ValueError, TypeError):
        raise RuntimeError("the licence analyser did not answer with JSON") from None
    verdict = out.get("verdict") if out.get("verdict") in VERDICTS else "unclear"
    clip = lambda xs: [str(x)[:400] for x in (xs if isinstance(xs, list) else [])][:8]  # noqa: E731
    return {"verdict": verdict, "reasons": clip(out.get("reasons")), "quotes": clip(out.get("quotes")),
            "conditions": clip(out.get("conditions")), "provider": s.get("preset"), "baseUrl": base,
            "model": reply.get("model") or model, "seconds": round(time.time() - started, 1)}


def review(licence: dict[str, Any], text: str) -> dict[str, Any]:
    """The rules pass, plus the analyser's reading when it is switched on. A "not allowed" from either side wins: an id
    that marks non-commercial use is not cleared by an analyser that saw no text. Otherwise the analyser's verdict
    decides, and the rules when the analyser is off or fails. Either way the operator can override on /admin."""
    out: dict[str, Any] = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "licence": licence,
                           "rules": rules(licence), "analysis": None, "analysisError": None}
    if governance.licence_settings().get("enabled"):
        try:
            out["analysis"] = analyse(licence, text)
        except RuntimeError as e:
            out["analysisError"] = str(e)
    verdicts = [out["rules"]["verdict"]] + ([out["analysis"]["verdict"]] if out["analysis"] else [])
    out["verdict"] = "not_allowed" if "not_allowed" in verdicts else (out["analysis"] or out["rules"])["verdict"]
    return out
