"""Portable photo predictions, preserving the distinction between appearance and geology."""

from html import escape

from mining_pipeline.core.datasets.atomic import atomic_bytes


def write_review(output, report):
    def esc(value):
        return escape(str(value), quote=True)

    labels = "".join(
        f"<dt>{esc(label)}</dt><dd>{esc(basis)}</dd>"
        for label, basis in report["reference_basis"].items()
    )
    intervals = "".join(
        f"<tr><td>{r['from_m']:g}–{r['to_m']:g}</td><td>{esc(r['interpretation'])}</td><td>{esc(r['depth_record'])}<br>{esc(r['basis'])}</td></tr>"
        for r in report["intervals"]
    )
    cards = []
    for row in report["records"]:
        cards.append(f'''<article data-label="{esc(row["prediction"])}">
<a href="{esc(row["tile"])}"><img loading="lazy" src="{esc(row["tile"])}" alt="Core crop"></a>
<b>{esc(row["prediction"])}</b><small>{esc(row["region"])}</small>
<small>Similarity {row["similarity"]:.3f} · margin {row["margin"]:.3f}</small>
<small>Orange-brown pixels {row["orange_brown_fraction"]:.0%} · pale pixels {row["pale_neutral_fraction"]:.0%}</small>
{"<small>Reference region: not an independent validation example</small>" if row["reference_region"] else ""}</article>''')
    options = "".join(f"<option>{esc(label)}</option>" for label in sorted(report["predictions"]))
    html = f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{esc(report["hole_id"])} core photo predictions</title><style>
body{{font:15px/1.55 system-ui,sans-serif;background:#101820;color:#e6edf3;margin:28px auto;max-width:1300px;padding:0 20px}}h1,h2{{font-weight:600}}a{{color:#7dc5ed}}small{{display:block;color:#b8c6cf}}article{{background:#1d2a35;border:1px solid #3b4b59;border-radius:5px;padding:10px}}img{{width:100%;aspect-ratio:1;object-fit:contain;background:#101820}}.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:12px}}table{{border-collapse:collapse;width:100%}}td,th{{text-align:left;vertical-align:top;border-bottom:1px solid #4a5762;padding:10px}}dt{{font-weight:600}}dd{{margin-bottom:12px}}select{{padding:8px;margin:10px;background:#1d2a35;color:inherit}}
</style><h1>{esc(report["hole_id"])} · first core photo predictions</h1>
<p>{report["source_photos"]} photographs · {report["regions"]} selected regions · {report["tiles"]} overlapping image tiles.</p>
<p>{esc(report["method"])}. Model: {esc(report["model_source"])}, revision {esc(report["model_revision"])}.</p>
<p>{esc(report["score_meaning"])}. {esc(report["validation_status"])}. Photographs overlap the same core; tile counts are not independent samples or interval lengths.</p>
<h2>Reference interpretations</h2><dl>{labels}</dl>
<h2>Initial interval interpretation</h2><p>{esc(report["interval_basis"])}. The tray alias and reading order remain provisional until reconciled with the crew's run records.</p>
<table><tr><th>Downhole depth (m)</th><th>Interpretation</th><th>Depth evidence</th></tr>{intervals}</table>
<p><a href="Core_Tile_Predictions.csv">Tile register</a> · <a href="Core_Predictions.json">Processing and interpretation record</a></p>
<h2>Photo tiles</h2><label>Show <select id="filter"><option value="">All predictions</option>{options}</select></label>
<p>{esc(report["threshold_basis"])}. Unknown retains both candidate similarities in the register. Pixel-colour fractions describe image appearance, not mineral abundance.</p>
<div class="grid">{"".join(cards)}</div><script>document.getElementById('filter').onchange=function(){{document.querySelectorAll('article').forEach(x=>x.hidden=!!this.value&&x.dataset.label!==this.value)}};</script></html>"""
    atomic_bytes(output / "Core_Prediction_Review.html", html.encode("utf8"))
