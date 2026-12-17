"""Optional loopback-only, read-only second opinions. No automatic model selection."""

import base64
import io
import json

import requests

from . import autonomy, lab

ROLES = ("reasoning", "vision")


def configure(role, port, model):
    if role not in ROLES or not 1 <= int(port) <= 65535 or len(model) > 160:
        raise ValueError("Invalid local model profile")
    autonomy.put(**{"local-" + role: dict(port=int(port), model=model.strip())})


def profile(role):
    if role not in ROLES:
        raise ValueError("Select reasoning or vision")
    return autonomy.get("local-" + role, dict(port=11434, model=""))


def request(port, path, payload=None):
    with requests.Session() as session:
        session.trust_env = False
        with session.request(
            "POST" if payload else "GET",
            f"http://127.0.0.1:{int(port)}/v1/{path}",
            json=payload,
            allow_redirects=False,
            timeout=(3, 90),
            stream=True,
        ) as r:
            if r.status_code != 200:
                raise ValueError(f"Local endpoint returned HTTP {r.status_code}")
            data = bytearray()
            for block in r.iter_content(65536):
                data.extend(block)
                if len(data) > 1048576:
                    raise ValueError("Local response too large")
            return json.loads(data)


def chart(r):
    from matplotlib.figure import Figure

    fig = Figure(figsize=(7, 4), layout="constrained")
    ax = fig.subplots()
    t = r["table"]
    ax.scatter(t["phase"], t["observed"], s=1, alpha=0.35)
    ax.set(
        xlabel="Orbital phase",
        ylabel="Normalized brightness",
        title="TESS folded light curve",
    )
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def run(role, rid=None):
    conf = profile(role)
    ids = [m["id"] for m in request(conf["port"], "models")["data"]]
    if rid is None:
        return {"models": ids}
    if not conf["model"] or conf["model"] not in ids:
        raise ValueError("Select an installed model first")
    doc = lab.load(rid)
    if doc["engine"] != "transit":
        raise ValueError("Select a transit result")
    r = doc["result"]
    facts = {
        k: r[k]
        for k in (
            "period_d",
            "duration_h",
            "depth",
            "score",
            "flags",
            "events_sampled",
            "odd_even_z",
            "secondary_z",
        )
    }
    content = (
        "Review this preliminary box fit. Identify likely false positives and the best next check in under 80 words. Do not claim discovery. "
        + json.dumps(facts)
    )
    if role == "vision":
        content = [
            dict(type="text", text=content),
            dict(type="image_url", image_url=dict(url=chart(r))),
        ]
    response = request(
        conf["port"],
        "chat/completions",
        dict(
            model=conf["model"],
            messages=[dict(role="user", content=content)],
            temperature=0,
            max_tokens=250,
        ),
    )
    text = response["choices"][0]["message"]["content"]
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Empty local answer")
    return dict(model=conf["model"], run=rid, advice=text[:2500])
