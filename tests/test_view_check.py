"""site check: a sealed view opened in a headless browser, as the site would serve it."""

from __future__ import annotations

from pathlib import Path

from mining_pipeline.engine.publication.view_check import check_view
from mining_pipeline.engine.publication.web_site import SealedView, ViewFile
from tests.helpers.browser import require_browser

DRAWS = """<!doctype html><html><head><title>view</title>
<script src="assets/app.js"></script></head><body>
<button aria-label="Plan view, north up"><svg></svg></button><button>Documents</button><canvas width="320" height="200"></canvas>
<script>
const gl = document.querySelector("canvas").getContext("webgl2");
if (!gl) { const notice = document.createElement("div"); notice.dataset.missing = "webgl2";
  notice.textContent = "Энэ харагдацад WebGL 2 шаардлагатай"; document.body.append(notice); }
else { gl.clearColor(0.2, 0.4, 0.6, 1); gl.clear(gl.COLOR_BUFFER_BIT); }
</script></body></html>"""


def _view(tmp_path: Path, page: str, *, asset: str = "window.loaded = true;") -> SealedView:
    folder = tmp_path / "run"
    (folder / "assets").mkdir(parents=True)
    (folder / "index.html").write_text(page, encoding="utf-8")
    (folder / "assets" / "app.js").write_text(asset, encoding="utf-8")
    files = tuple(
        ViewFile(name, folder / name, "0" * 64, (folder / name).stat().st_size)
        for name in ("index.html", "assets/app.js")
    )
    return SealedView(
        run_id="scene-r1",
        runs_root=tmp_path,
        phase_id="11",
        workflow="interpretation.scene",
        manifest_sha256="0" * 64,
        page="phases/11/scientific/View.html",
        qaqc_pending=False,
        files=files,
        names={"en": "Test Area"},
    )


def test_a_view_that_draws_passes_and_reports_its_toolbar(tmp_path):
    browser = require_browser("site check opens a view")
    shot = tmp_path / "shot.png"

    report = check_view(
        _view(tmp_path, DRAWS), "test-area", browser=browser, screenshot=shot, budget_ms=5000,
        settle_ms=500,
    )  # fmt: skip

    assert report["checked"] and report["ok"], report
    assert report["errors"] == [] and report["webgl"] and report["canvas"] == [320, 200]
    # An icon button is named by its label, a button with words by them.
    assert report["controls"] == ["Plan view, north up", "Documents"]
    assert report["screenshot"] == str(shot.resolve()) and shot.stat().st_size > 0


def test_errors_from_the_pages_first_moments_and_later_fail_the_check(tmp_path):
    browser = require_browser("site check catches a view's errors")
    # The asset fails as the page loads, before any script of the page itself runs.
    view = _view(tmp_path, DRAWS, asset="undefinedFunction();")

    report = check_view(view, "test-area", browser=browser, budget_ms=5000, settle_ms=500)

    assert report["checked"] and report["ok"] is False
    assert any("undefinedFunction" in error for error in report["errors"]), report["errors"]


def test_a_view_without_webgl_or_a_canvas_fails_the_check(tmp_path):
    browser = require_browser("site check needs WebGL and a canvas")
    no_webgl = DRAWS.replace('getContext("webgl2")', "null")
    report = check_view(
        _view(tmp_path / "a", no_webgl), "test-area", browser=browser, budget_ms=5000,
        settle_ms=500,
    )  # fmt: skip
    assert report["ok"] is False and report["webgl"] is False

    # A view sealed before its notice was marked opens in English and is known by its words.
    sealed_before = DRAWS.replace('getContext("webgl2")', "null").replace(
        '{ const notice = document.createElement("div"); notice.dataset.missing = "webgl2";\n'
        '  notice.textContent = "Энэ харагдацад WebGL 2 шаардлагатай"; document.body.append(notice); }',
        'document.body.append("This view needs WebGL 2, which this browser does not offer.");',
    )
    assert "data-missing" not in sealed_before and "dataset.missing" not in sealed_before
    report = check_view(
        _view(tmp_path / "c", sealed_before), "test-area", browser=browser, budget_ms=5000,
        settle_ms=500,
    )  # fmt: skip
    assert report["ok"] is False and report["webgl"] is False

    blank = "<!doctype html><html><head></head><body><button>Plan</button></body></html>"
    report = check_view(
        _view(tmp_path / "b", blank), "test-area", browser=browser, budget_ms=5000,
        settle_ms=500,
    )  # fmt: skip
    assert report["ok"] is False and report["canvas"] is None and report["errors"] == []


def test_without_a_browser_the_view_is_reported_unchecked(tmp_path, monkeypatch):
    from mining_pipeline.engine.publication import view_check

    monkeypatch.setattr(view_check, "find_browser", lambda: None)
    report = check_view(_view(tmp_path, DRAWS), "test-area")
    assert report == {"checked": False, "ok": None, "reason": "no Chrome or Edge on this machine"}


PAGE = """<!doctype html><html><head><title>ranking</title></head><body>
<h1>Licence and area ranking</h1><table><tr><td>1</td><td>Altan Jim</td></tr></table>
</body></html>"""


def test_a_static_page_is_checked_for_errors_and_for_showing_text_not_for_webgl(tmp_path):
    browser = require_browser("site check opens a ranking page")

    report = check_view(
        _view(tmp_path / "a", PAGE), "ranking/test-ranking", scene=False, browser=browser,
        budget_ms=5000, settle_ms=500,
    )  # fmt: skip

    assert report["checked"] and report["ok"], report
    assert report["canvas"] is None and report["text"] > 0

    broken = PAGE.replace("</body>", "<script>undefinedFunction();</script></body>")
    report = check_view(
        _view(tmp_path / "b", broken), "ranking/test-ranking", scene=False, browser=browser,
        budget_ms=5000, settle_ms=500,
    )  # fmt: skip
    assert report["ok"] is False
    assert any("undefinedFunction" in error for error in report["errors"]), report["errors"]
