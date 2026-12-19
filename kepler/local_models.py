"""Optional loopback-only, read-only second opinions. No automatic model selection."""

import base64
import io
import json
import os
import shutil
import subprocess
from pathlib import Path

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


MINI = "MiniCPM5-2B-MLX"
CHECKS = {
    "DETECTOR": "Check neighboring stars and detector artifacts at the predicted times.",
    "MORE": "Test the fixed timing in another TESS sector.",
    "BINARY": "Compare alternating eclipses and check the opposite phase at twice the period.",
    "ROTATION": "Compare the stellar period and fit the variation outside the dips.",
    "REVIEW": "Check pixel centroids, blending and catalog matches.",
}


def mlx_installation():
    runner = (
        shutil.which("mlx_lm.generate")
        or Path.home() / "miniforge3/bin/mlx_lm.generate"
    )
    model = Path.home() / "Models" / MINI
    if Path(runner).is_file() and (model / "model.safetensors").is_file():
        return str(runner), str(model)


def context(rid):
    with autonomy.db() as db:
        row = db.execute(
            """SELECT tic,sector,result FROM auto_queue WHERE state='done'
            AND json_extract(result,'$.transit')=?""",
            (rid,),
        ).fetchone()
        if not row:
            return {}
        tic, sector, raw = row
        result = json.loads(raw)
        tests = []
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mcp_checks'"
        ).fetchone():
            for (data,) in db.execute(
                "SELECT data FROM mcp_checks WHERE fit=? ORDER BY created DESC LIMIT 8",
                (rid,),
            ):
                test = json.loads(data)
                tests.append(
                    {k: test.get(k) for k in ("sector", "depth", "state", "warnings")}
                )
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='deep_reviews'"
        ).fetchone():
            for (raw,) in db.execute(
                "SELECT data FROM deep_reviews WHERE tic=? AND state!='error' ORDER BY updated DESC LIMIT 12",
                (tic,),
            ):
                other = json.loads(raw)
                if (
                    sector in other["training"]
                    and result.get("period")
                    and abs(other["fit"]["period_d"] / result["period"] - 1) < 0.01
                ):
                    check = other["holdout"]
                    tests.append(
                        dict(
                            sector=check["sector"],
                            related_period=other["fit"]["period_d"],
                            state=check["state"],
                            warnings=other.get("cautions", check.get("warnings", [])),
                        )
                    )
        return dict(
            sector=sector,
            stellar_period=result.get("stellar_period"),
            cautions=result.get("reasons", []),
            checks=tests,
        )


def diagnostic_prompt(task):
    return (
        """Classify this TESS follow-up task using exactly one of these words.
If the timing is seen in comparison stars, reply DETECTOR.
If it has only one observing sector, reply MORE.
If odd and even dips differ, reply BINARY.
If near a stellar rotation harmonic or depths change, reply ROTATION.
Otherwise reply REVIEW.
Examples:
Only one sector, a strong signal -> MORE
Odd-even depth discrepancy -> BINARY
Stellar harmonic, two sectors -> ROTATION
Shared dip in comparison stars -> DETECTOR
Two sectors without any flags -> REVIEW
Task: """
        + task
        + " ->"
    )


def explain_choice(choice, reasons):
    if choice not in CHECKS:
        raise ValueError(
            "No usable diagnostic returned. Check the recorded evidence manually."
        )
    advice = [CHECKS[choice]]
    # A model can rank one check. It cannot suppress contradictory measurements.
    flags = " ".join(reasons).lower()
    for code, markers in [
        ("DETECTOR", ("timing also matches",)),
        (
            "BINARY",
            ("odd/even", "secondary eclipse", "opposite-phase", "missing parity"),
        ),
        (
            "ROTATION",
            (
                "stellar period",
                "variability period",
                "depth differs",
                "smooth variability",
            ),
        ),
        ("MORE", ("only one sector",)),
    ]:
        if code != choice and any(marker in flags for marker in markers):
            advice.append("Also flagged by Kepler · " + CHECKS[code])
    return "\n".join(advice)


def mini_advice(facts):
    from .instances import lock

    install = mlx_installation()
    if not install:
        raise ValueError("Local MiniCPM installation unavailable")
    runner, folder = install
    reasons = list(facts["flags"]) + facts.get("cautions", [])
    checks = facts.get("checks", [])
    for test in checks:
        reasons.extend(test.get("warnings") or [])
        prefix = "Similar period" if "related_period" in test else "Fixed timing"
        reasons.append(f"{prefix} in S{test['sector']} · {test['state']}")
    if not checks:
        reasons.append("Only one sector in this evidence")
    task = ". ".join(dict.fromkeys(reasons)) or "Multiple sectors. No concerns found."
    with lock("local-mlx") as acquired:
        if not acquired or autonomy.pace()[1]:
            raise ValueError("Local model busy or Mac resting")
        output = subprocess.run(
            [
                runner,
                "--model",
                folder,
                "--prompt",
                "-",
                "--temp",
                "0",
                "--max-tokens",
                "8",
                "--verbose",
                "False",
                "--chat-template-config",
                '{"enable_thinking":false}',
            ],
            input=diagnostic_prompt(task),
            text=True,
            capture_output=True,
            check=True,
            timeout=75,
            env=dict(os.environ, HF_HUB_OFFLINE="1", TOKENIZERS_PARALLELISM="false"),
        )
    choice = output.stdout.strip()
    return explain_choice(choice, reasons) + "\n\nEvidence supplied to MiniCPM\n" + task


def run(role, rid=None):
    conf = profile(role)
    native = role == "reasoning" and mlx_installation()
    ids = [MINI] if native else []
    if rid is None or conf["model"] not in ids:
        try:
            ids.extend(m["id"] for m in request(conf["port"], "models")["data"])
        except (requests.RequestException, ValueError):
            if not native or rid is not None:
                raise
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
    facts.update(context(rid))
    if native and conf["model"] == MINI:
        return dict(model=MINI, run=rid, advice=mini_advice(facts))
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
