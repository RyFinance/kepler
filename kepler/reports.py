import textwrap
from html import escape
from pathlib import Path

from . import lab
from . import store as s


def export(rid, parent):
    import matplotlib
    from astropy.table import Table

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages

    doc = lab.load(rid)
    r = doc["result"]
    eng = doc["engine"]
    folder = Path(parent) / rid
    folder.mkdir(parents=True, exist_ok=True)

    def write(name, x):
        (folder / name).write_text(x)

    write("evidence.json", s.dumps(doc))
    config = {key: doc[key] for key in ["key", "engine", "params", "stage", "question"]}
    config["checksums"] = [x["sha256"] for x in doc["manifest"]]
    # Portable private snapshot, including time-dependent ephemerides.
    import shutil

    config["snapshot"] = doc["manifest"]
    config["name"] = doc["name"]
    raw = folder / "sources"
    raw.mkdir(exist_ok=True)
    for f in doc["manifest"]:
        shutil.copyfile(s.blob(f), raw / f["sha256"])
    write("experiment.json", s.dumps(config))
    write("reviews.json", s.dumps([h for h in s.listing("review") if h["run"] == rid]))

    lines = [
        doc["name"] + "  /  " + eng.upper(),
        doc["question"] or "Exploratory signal analysis",
        doc["stage"] + "  •  " + doc["started"],
        f"Kepler {doc['versions']['kepler-workstation']}   /   {rid}",
        "",
        "Method and results",
    ]
    table = Table(r.get("table", r.get("periods", [])))
    if eng == "period":
        table = Table(
            {
                k: [p[k] for p in r["periods"]]
                for k in r["periods"][0]
                if k != "daily_alias_hours"
            }
        )
    for ext, fmt in [
        ("csv", "ascii.csv"),
        ("ecsv", "ascii.ecsv"),
        ("fits", "fits"),
        ("xml", "votable"),
    ]:
        table.write(folder / ("samples." + ext), format=fmt, overwrite=True)
    fig, (ax, sub) = plt.subplots(
        2, 1, figsize=(8, 5), layout="constrained", height_ratios=[2, 1]
    )
    if eng == "parallax":
        from . import parallax as p

        mesh = p.surface(r["parameters"])
        for ext in ["obj", "ply", "stl", "glb"]:
            mesh.export(folder / ("relative." + ext))
        lines.extend(
            [
                f"{r['model']} • LS / Lambert facet integration • {r['points']} samples",
                f"Period {r['period_h']:.6f} h • J2000 ecliptic pole {r['pole_deg'][0]:.1f}, {r['pole_deg'][1]:.1f} deg",
                f"Training RMS {r['train_rms']:.5f} • held RMS {r['held_rms']:.5f} • flat {r['constant_held_rms']:.5f}",
            ]
        )
        if r["bootstrap"]:
            periods = [b["period_h"] for b in r["bootstrap"]]
            lines.append(
                f"Local group resamples ({len(periods)}) range {min(periods):.7f}–{max(periods):.7f} h"
            )
            scales = [b["parameters"][1] for b in r["bootstrap"]]
            lines.append(
                f"Short-axis scale across draws {min(scales):.3f}–{max(scales):.3f} relative to the middle axis"
            )
        lines.append(
            f"Strongest screening assignment {r['periods'][0]['hours']:.5f} h • test harmonics and aliases"
        )
        if r["status"] <= 0:
            lines.append("WARNING • optimizer did not converge")
        if "comparison" in r:
            ref = r["comparison"]
            lines.extend(
                [
                    "Post-fit comparison • reference unavailable to the optimizer",
                    f"Pole separation {ref['pole_error_deg']:.2f} deg • support RMS {ref['support_rms']:.4f} at unit length",
                    f"Short / middle extent {ref['axis_ratios'][2]:.3f} vs reference {ref['reference_ratios'][2]:.3f}",
                    f"Volume ratio at equal longest extent {ref['normalized_volume_ratio']:.3f}",
                    "Agreement in period does not establish correct thickness or volume.",
                    ref["reference"],
                ]
            )
        if "citations" in r:
            write("photometry-references.txt", r["citations"])
        g = max(
            set(table["group"][table["held"] == 1]),
            key=lambda k: sum(table["group"] == k),
        )
        a = table[table["group"] == g]
        a.sort("jd")
        x = (a["jd"] - a["jd"].min()) * 24
        ax.set_title(f"Held curve {g} • JD {a['jd'].min():.5f}")
        ax.scatter(x, a["observed"], s=5, label="Measured")
        ax.plot(x, a["predicted"], color="#c65a14", label="Predicted")
        ax.legend()
        ax.set_ylabel("Relative intensity")
        sub.scatter(x, a["residual"], s=5)
        sub.axhline(0, c="k", lw=0.6)
        sub.set(xlabel="Elapsed hours", ylabel="Residual")
    elif eng in ("transit", "anomaly", "flare"):
        lines.append(
            f"Quality zero • median detrending • {r['points']} accepted, {r['rejected']} excluded"
        )
        if eng == "transit":
            lines.extend(
                [
                    f"BLS {r['period_d']:.6f} d • epoch {r['epoch_bjd_tdb']:.5f} BJD TDB",
                    f"Depth {r['depth']:.6f} ± {r['depth_err']:.6f} • duration {r['duration_h']:.2f} h • {r['events_sampled']} events",
                    f"Formal box S/N {r['score']:.1f} • opposite-phase and parity diagnostics in evidence.json",
                    *r["flags"],
                ]
            )
            if "catalogue" in r:
                lines.append(
                    f"NASA Exoplanet Archive {r['match']} • published {r['catalogue']['pl_orbper']} d"
                )
            if doc["params"].get("mask"):
                p, t0, d = doc["params"]["mask"]
                lines.append(
                    f"Search excluded {sum(table['used'] == 0)} points around dips with P={p:.6f} d, epoch {t0:.6f}, half-width {0.65 * d:.6f} d."
                )
                table = table[table["used"] == 1]
            table.sort("phase")
            ax.plot(table["phase"], table["predicted"], c="#c65a14")
            x = table["phase"]
            ax.set_xlabel("Orbital phase (cycles)")
        elif eng == "flare":
            lines.append(
                f"{len(r['events'])} candidate brightenings, {len(r['negative_events'])} inverted triggers"
            )
            for ev in r["events"][:8]:
                lines.append(
                    f"BJD TDB {ev['time']:.6f} • +{ev['excess_pct']:.2f}% • {ev['points']} samples • score {ev['robust_z']:.1f}"
                )
            if r["events"]:
                ev = r["events"][0]
                x = (table["bjd_tdb"] - ev["time"]) * 1440
                use = abs(x) < max(25, 1.5 * ev["span_min"])
                x = x[use]
                table = table[use]
                ax.set_xlabel("Minutes from brightest sample")
            else:
                x = table["bjd_tdb"]
                ax.set_xlabel("BJD TDB")
        else:
            lines.append(
                f"Robust scatter {r['dispersion']:.6g} • {len(r['events'])} excursions • unresolved"
            )
            x = table["bjd_tdb"]
            ax.set_xlabel("BJD TDB")
        ax.scatter(x, table["observed"], s=1)
        ax.set_ylabel("Relative flux")
        sub.plot(r["periodogram"]["period"], r["periodogram"]["power"])
        sub.set(
            xlabel="Period (days)",
            ylabel="BLS log likelihood" if eng == "transit" else "LS power",
        )
    elif eng == "track":
        lines.append(f"WCS centroids and linear motion • {len(r['tracks'])} links")
        for a in r["tracks"][:5]:
            lines.append(
                f"{a.get('match', 'Unresolved')} • RMS {a['rms_arcsec']:.3f} arcsec"
            )
            if "match" in a and "separation_arcsec" in a["table"]:
                lines.append(
                    f"Matched {len(a['table']['frame'])} of {r['points']} frames • maximum separation {max(a['table']['separation_arcsec']):.3f} arcsec"
                )
            lines.append(
                f"East {a['rate_arcsec_h'][0]:+.3f}, north {a['rate_arcsec_h'][1]:+.3f} arcsec/h"
            )
        if r["tracks"]:
            ax.plot(table["ra_deg"], table["dec_deg"], "o-")
            ax.invert_xaxis()
            ax.set(xlabel="ICRS RA (deg)", ylabel="Dec (deg)")
            sub.plot(table["jd_utc"], table["residual_arcsec"], "o")
            sub.set(xlabel="JD UTC", ylabel="Residual (arcsec)")
        else:
            ax.text(0.5, 0.5, "No linked sources", ha="center")
    else:
        lines.append("Lomb–Scargle screening • both harmonic assignments retained")
        ax.scatter(table["hours"], table["power"])
        sub.scatter(table["hours"], table["pdm"])
        ax.set_ylabel("LS power")
        sub.set(xlabel="Trial period (h)", ylabel="PDM")
    lines += [
        "",
        "Interpretation limits",
        r["limitations"],
        "",
        "Configuration",
        s.dumps(doc.get("effective_parameters", doc["params"])),
        "",
        "Replication",
        "kepler experiment run experiment.json",
        "Original files are in sources/. Check redistribution terms before sharing.",
        "",
        "Sources",
    ]
    lines.extend(
        f"{f['role']} • {f['source']}\nSHA256 {f['sha256']}" for f in doc["manifest"]
    )
    body = "\n".join(lines)
    write("report.md", "# " + body + "\n\n![Evidence](figure.png)\n")
    write(
        "report.html",
        '<!doctype html><meta charset="utf-8"><title>Kepler research record</title><main style="max-width:880px;margin:auto"><img width="100%" src="figure.png"><pre style="white-space:pre-wrap;overflow-wrap:anywhere">'
        + escape(body)
        + "</pre></main>",
    )
    fig.savefig(folder / "figure.png", dpi=150)
    with PdfPages(folder / "report.pdf") as pdf:
        pdf.savefig(fig)
        wrapped = [
            x for line in body.splitlines() for x in (textwrap.wrap(line, 88) or [""])
        ]
        for i in range(0, len(wrapped), 48):
            page = plt.figure(figsize=(8.27, 11.7))
            page.text(
                0.08,
                0.94,
                "\n".join(wrapped[i : i + 48]),
                va="top",
                fontsize=9,
                family="monospace",
                linespacing=1.5,
                parse_math=False,
            )
            pdf.savefig(page)
            plt.close(page)
    plt.close(fig)
    write(
        "SHA256SUMS",
        "".join(
            s.sha(f) + "  " + str(f.relative_to(folder)) + "\n"
            for f in sorted(folder.rglob("*"))
            if f.name != "SHA256SUMS" and f.is_file()
        ),
    )
    return str(folder)
