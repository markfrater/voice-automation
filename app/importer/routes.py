import html
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse

from app.config import settings
from app.database.database import SessionLocal
from app.database.models import ImportProfile
from app.importer.engine import (
    find_profile, import_rows, move_to_processed, read_csv, resolve_mapping,
    sample_values, save_profile,
)
from app.importer.fields import REQUIRED_KEYS, TARGET_BY_KEY, TARGETS
from app.importer.suggest import suggest_mapping

router = APIRouter(prefix="/import", tags=["import"])
_e = html.escape
MAX_UPLOAD_BYTES = 10 * 1024 * 1024

SKIP_LABELS = {
    "no_email": "No email in the row",
    "invalid_email": "Not a valid email address",
    "bad_email_status": "Email status says invalid or bounced",
    "not_verified": "Email status is not verified",
    "no_company_domain": "No company domain (free-mail address and no website)",
    "suppressed": "On the suppression list",
}

_STYLE = """<style>
body { font-family: system-ui, sans-serif; max-width: 1050px; margin: 1.5rem auto; padding: 0 1rem; }
.card { border: 1px solid #ccc; border-radius: 8px; padding: 1rem; margin-bottom: 1rem; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; padding: .35rem .5rem; border-bottom: 1px solid #eee; vertical-align: top; }
tr.bad { background: #fde8e8; }
.req { background: #b42318; color: #fff; padding: .1rem .4rem; border-radius: 4px; font-size: .8rem; }
.err { border-color: #b42318; background: #fff5f5; }
.ok { border-color: #1a7f37; background: #f3fbf5; }
.scroll { overflow-x: auto; }
small, .why, .sample { color: #555; }
</style>"""

_SCRIPT = """<script>
const SAMPLES = __SAMPLES__;
document.querySelectorAll('select[data-field]').forEach(function (sel) {
  sel.addEventListener('change', function () {
    const row = sel.closest('tr');
    row.querySelector('.sample').textContent = (SAMPLES[sel.value] || []).slice(0, 3).join(', ');
    row.querySelector('.why').textContent = sel.value ? 'your choice' : '';
    if (row.dataset.required) row.classList.toggle('bad', !sel.value);
  });
});
</script>"""


def _page(title: str, body: str) -> str:
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>{_e(title)}</title>'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">{_STYLE}</head>'
            f'<body><h1>{_e(title)}</h1>'
            f'<p><a href="/import">Import</a> &middot; <a href="/control">Controls</a> &middot; '
            f'<a href="/monitor">Monitor</a></p>{body}</body></html>')


def _inbox() -> Path:
    path = Path(settings.leads_inbox_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _inbox_file(name: str) -> Path:
    path = _inbox() / Path(name).name
    if path.suffix.lower() != ".csv" or not path.is_file():
        raise HTTPException(status_code=404, detail="File not found in the inbox")
    return path


def _guess_source(filename: str) -> str:
    stem = re.sub(r"^\d{8}-\d{6}_", "", Path(filename).stem).lower()
    for known in ("apollo", "topa"):
        if known in stem:
            return known
    return re.sub(r"[^a-z0-9]+", "-", stem).strip("-")[:40] or "import"


def _fmt(dt: datetime | None) -> str:
    if dt is None:
        return "never"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().strftime("%d %b %Y %H:%M")


def _result_html(result: dict, dry: bool) -> str:
    lines = [("Rows read", "rows"), ("New companies", "new_companies"),
             ("New contacts", "new_contacts"), ("Already in the database", "duplicate_contacts")]
    table = "".join(f"<tr><td>{_e(label)}</td><td>{result[key]}</td></tr>" for label, key in lines)
    skipped = ""
    if result["skipped"]:
        skipped = "<h3>Skipped</h3><table>" + "".join(
            f"<tr><td>{_e(SKIP_LABELS.get(reason, reason))}</td><td>{n}</td>"
            f"<td><small>{_e(', '.join(result['examples'].get(reason, [])))}</small></td></tr>"
            for reason, n in result["skipped"].items()) + "</table>"
    title = "Check only: nothing was written" if dry else "Import complete"
    return f'<div class="card ok"><h2>{title}</h2><table>{table}</table>{skipped}</div>'


@router.get("", response_class=HTMLResponse)
def landing():
    db = SessionLocal()
    try:
        waiting = []
        for path in sorted(_inbox().glob("*.csv")):
            try:
                headers, _ = read_csv(path, max_rows=1)
                profile = find_profile(db, headers)
                status = (f"will import automatically using '{_e(profile.name)}'"
                          if profile else "needs a mapping")
            except Exception as exc:
                status = f"unreadable: {_e(str(exc))}"
            waiting.append(
                f'<tr><td>{_e(path.name)}</td><td>{status}</td>'
                f'<td><a href="/import/map?file={quote(path.name)}">Review mapping</a></td></tr>')
        waiting_html = ("<table><tr><th>File</th><th>Status</th><th></th></tr>" + "".join(waiting) + "</table>"
                        if waiting else "<p>No files waiting.</p>")

        profiles = db.query(ImportProfile).order_by(ImportProfile.name).all()
        prof_rows = "".join(
            f"<tr><td><strong>{_e(p.name)}</strong></td>"
            f"<td><small>{_e(', '.join(f'{k} \u2190 {v}' for k, v in json.loads(p.mapping_json).items()))}</small></td>"
            f"<td>{_fmt(p.last_used_at)}</td></tr>" for p in profiles)
        prof_html = ("<table><tr><th>Source</th><th>Saved mapping</th><th>Last used</th></tr>" + prof_rows + "</table>"
                     if profiles else "<p>No saved mappings yet.</p>")

        body = f"""<div class="card"><h2>Upload a CSV</h2>
<form method="post" action="/import/upload" enctype="multipart/form-data">
<input type="file" name="file" accept=".csv" required> <button type="submit">Upload and map</button>
</form></div>
<div class="card"><h2>Files in the inbox</h2>{waiting_html}
<p><small>The daily WF1 run imports recognised files and leaves the rest here until you map them.</small></p></div>
<div class="card"><h2>Saved mappings</h2>{prof_html}</div>"""
        return _page("Import leads", body)
    finally:
        db.close()


@router.post("/upload")
async def upload(file: UploadFile = File(...)):
    name = Path(file.filename or "").name
    if not name.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Please upload a .csv file")
    data = await file.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File too large (10 MB max)")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    saved = f"{stamp}_{re.sub(r'[^A-Za-z0-9_.-]+', '_', name)}"
    (_inbox() / saved).write_bytes(data)
    return RedirectResponse(f"/import/map?file={quote(saved)}", status_code=303)


def _map_page(db, path: Path, selection=None, source=None, require_verified=None, message="") -> str:
    headers, rows = read_csv(path)
    samples = sample_values(rows, headers)
    suggestions = suggest_mapping(headers, samples)
    profile = find_profile(db, headers)
    saved = resolve_mapping(json.loads(profile.mapping_json), headers) if profile else {}

    if selection is None:
        selection = saved or {k: s.header for k, s in suggestions.items()}
    if source is None:
        source = profile.name if profile else _guess_source(path.name)
    if require_verified is None:
        require_verified = bool(json.loads(profile.options_json or "{}").get("require_verified")) if profile else False

    banner = (f'<div class="card ok">Recognised as <strong>{_e(profile.name)}</strong>. '
              f'Its saved mapping is pre-selected.</div>' if profile else
              '<div class="card">New source. Columns were matched by name and by looking at the values. '
              'Fix anything wrong, especially the red rows, then run a check.</div>')

    table_rows = []
    for t in TARGETS:
        chosen = selection.get(t.key, "")
        if not chosen:
            reason = ""
        elif saved.get(t.key) == chosen:
            reason = "saved mapping"
        elif t.key in suggestions and suggestions[t.key].header == chosen:
            s = suggestions[t.key]
            reason = f"{s.reason} ({s.confidence})"
        else:
            reason = "your choice"
        options = '<option value="">(not mapped)</option>' + "".join(
            f'<option value="{_e(h)}"{" selected" if h == chosen else ""}>{_e(h)}</option>' for h in headers)
        required = t.need == "required"
        badge = '<span class="req">REQUIRED</span>' if required else t.need
        bad = ' class="bad"' if required and not chosen else ""
        data_req = ' data-required="1"' if required else ""
        sample = ", ".join(samples.get(chosen, [])[:3]) if chosen else ""
        table_rows.append(
            f'<tr{bad}{data_req}><td><strong>{_e(t.label)}</strong><br><small>{_e(t.help)}</small></td>'
            f'<td>{badge}</td><td><select name="map_{t.key}" data-field="{t.key}">{options}</select></td>'
            f'<td class="why">{_e(reason)}</td><td class="sample">{_e(sample)}</td></tr>')

    head = "".join(f"<th>{_e(h)}</th>" for h in headers)
    preview = "".join("<tr>" + "".join(f"<td>{_e(r.get(h, '')[:40])}</td>" for h in headers) + "</tr>"
                      for r in rows[:5])
    script = _SCRIPT.replace("__SAMPLES__", json.dumps(samples).replace("</", "<\\/"))

    body = f"""{message}{banner}
<form method="post" action="/import/run">
<input type="hidden" name="file" value="{_e(path.name)}">
<div class="card">
<p><strong>File:</strong> {_e(path.name)} &middot; {len(rows)} rows &middot; {len(headers)} columns</p>
<p>Source name: <input name="profile_name" value="{_e(source)}" required size="24">
<small>Mappings are saved under this name; re-using a name replaces it.</small></p>
<table><tr><th>Database field</th><th>Need</th><th>CSV column</th><th>Why</th><th>Example values</th></tr>
{''.join(table_rows)}</table>
<p><label><input type="checkbox" name="require_verified"{" checked" if require_verified else ""}>
Only import rows whose email status is "verified" (needs Email status mapped)</label></p>
<p><label><input type="checkbox" name="save_profile" checked>
Remember this mapping for future files with these columns</label></p>
<p><button name="action" value="check">Check (writes nothing)</button>
<button name="action" value="import">Import</button></p>
</div></form>
<div class="card"><h3>First rows of the file</h3>
<div class="scroll"><table><tr>{head}</tr>{preview}</table></div></div>{script}"""
    return _page("Map columns", body)


@router.get("/map", response_class=HTMLResponse)
def map_file(file: str):
    path = _inbox_file(file)
    db = SessionLocal()
    try:
        return _map_page(db, path)
    finally:
        db.close()


@router.post("/run", response_class=HTMLResponse)
async def run(request: Request):
    form = await request.form()
    path = _inbox_file(str(form.get("file", "")))
    action = str(form.get("action", "check"))
    source = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(form.get("profile_name", "")).strip()).strip("-")[:60]
    require_verified = form.get("require_verified") is not None
    save = form.get("save_profile") is not None

    headers, rows = read_csv(path)
    selection = {}
    for t in TARGETS:
        value = str(form.get(f"map_{t.key}", "") or "")
        if value and value in headers:
            selection[t.key] = value

    problems = [f"Map the required field: {TARGET_BY_KEY[k].label}" for k in REQUIRED_KEYS if k not in selection]
    if not source:
        problems.append("Give this source a name.")
    if len(set(selection.values())) != len(selection):
        problems.append("A CSV column is mapped to more than one field. Each column can be used once.")

    db = SessionLocal()
    try:
        if problems:
            msg = ('<div class="card err"><strong>Fix these first:</strong><ul>'
                   + "".join(f"<li>{_e(p)}</li>" for p in problems) + "</ul></div>")
            return _map_page(db, path, selection, source, require_verified, msg)

        dry = action != "import"
        result = import_rows(db, rows, selection, source, path.name,
                             require_verified=require_verified, dry_run=dry)
        if dry:
            return _map_page(db, path, selection, source, require_verified, _result_html(result, True))

        if save:
            save_profile(db, source, selection, {"require_verified": require_verified})
            db.commit()
        move_to_processed(path)
        extra = ('<div class="card"><form method="post" action="/control/score">'
                 '<button>Score the new companies now</button></form>'
                 '<p><small>Scoring crawls each site, about a minute per company.</small></p></div>')
        note = (f'<p>Mapping saved as <strong>{_e(source)}</strong>.</p>' if save else "")
        return _page("Import complete", _result_html(result, False) + note + extra)
    finally:
        db.close()
        