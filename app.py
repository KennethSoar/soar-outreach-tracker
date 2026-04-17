"""SOAR Outreach Tracker — S-25

Nora's pipeline view. Paste email/note → Claude extracts status update →
pipeline.csv committed back to GitHub. No database. The CSV is the record.

Run locally:  streamlit run tools/outreach_tracker_app.py
Deploy:       Streamlit Cloud — set ANTHROPIC_API_KEY + GITHUB_TOKEN + OUTREACH_TRACKER_PASSWORD
              GITHUB_TOKEN needs repo write access (same PAT used elsewhere works).
"""

import base64
import csv
import io
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, date, timedelta
from pathlib import Path

# ── Load secrets from .env if not in environment ─────────────────────────────
REPO_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = REPO_ROOT / "ClaudeFiles" / "Magistrate" / ".env"
if ENV_FILE.exists():
    for line in ENV_FILE.read_text().splitlines():
        line = line.strip()
        if "=" in line and not line.startswith("#"):
            key, _, val = line.partition("=")
            if key and val and not os.environ.get(key):
                os.environ[key] = val.strip()

import streamlit as st
from anthropic import Anthropic

# ── State file config ─────────────────────────────────────────────────────────
TRACKER_REPO = "KennethSoar/soar-outreach-tracker"
PIPELINE_FILE = "pipeline.csv"

CSV_FIELDS = [
    "investor_name", "firm", "category",
    "contacted_date", "status", "last_touchpoint_date",
    "notes", "next_action", "next_action_date",
]

STATUSES = [
    "not_contacted",
    "contacted",
    "no_reply",
    "responded_positive",
    "responded_negative",
    "meeting_scheduled",
    "meeting_done",
    "in_diligence",
    "committed",
    "closed",
]

COLD_DAYS = 30  # days without response before flagging as cold


# ── GitHub helpers ────────────────────────────────────────────────────────────

def _gh_headers() -> dict:
    token = os.environ.get("GITHUB_TOKEN", "")
    return {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3+json",
        "Content-Type": "application/json",
    }


def _gh_get(path: str) -> dict | list | None:
    url = f"https://api.github.com{path}"
    req = urllib.request.Request(url, headers=_gh_headers())
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read())
    except Exception:
        return None


def _gh_put(path: str, payload: dict) -> bool:
    url = f"https://api.github.com{path}"
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="PUT", headers=_gh_headers())
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status in (200, 201)
    except Exception:
        return False


def load_pipeline() -> tuple[list[dict], str]:
    """Load pipeline.csv from GitHub. Returns (rows, sha)."""
    encoded = urllib.parse.quote(PIPELINE_FILE, safe="")
    data = _gh_get(f"/repos/{TRACKER_REPO}/contents/{encoded}")
    if not data or not isinstance(data, dict):
        return [], ""

    sha = data.get("sha", "")
    content_b64 = data.get("content", "")
    if not content_b64:
        return [], sha

    raw = base64.b64decode(content_b64).decode("utf-8", errors="replace")
    reader = csv.DictReader(io.StringIO(raw))
    rows = [dict(r) for r in reader]
    return rows, sha


def save_pipeline(rows: list[dict], sha: str, commit_msg: str) -> bool:
    """Write rows back to pipeline.csv in GitHub."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    content_b64 = base64.b64encode(buf.getvalue().encode()).decode()

    payload: dict = {"message": commit_msg, "content": content_b64}
    if sha:
        payload["sha"] = sha

    encoded = urllib.parse.quote(PIPELINE_FILE, safe="")
    return _gh_put(f"/repos/{TRACKER_REPO}/contents/{encoded}", payload)


# ── Pipeline helpers ──────────────────────────────────────────────────────────

def _is_cold(row: dict) -> bool:
    """True if contacted 30+ days ago with no positive response."""
    if row.get("status") not in ("contacted", "no_reply"):
        return False
    contacted = row.get("contacted_date", "")
    if not contacted:
        return False
    try:
        d = date.fromisoformat(contacted)
        return (date.today() - d).days >= COLD_DAYS
    except ValueError:
        return False


def _due_today(row: dict) -> bool:
    """True if next_action_date is today or overdue."""
    nxt = row.get("next_action_date", "")
    if not nxt:
        return False
    try:
        return date.fromisoformat(nxt) <= date.today()
    except ValueError:
        return False


# ── Claude parser ─────────────────────────────────────────────────────────────
PARSE_PROMPT = """You extract outreach status updates from notes or email snippets and return structured JSON.

Given text about an investor interaction, extract:
- investor_name: the investor's name (last name or full name)
- firm: their firm/family office (if mentioned, else "")
- status: one of: not_contacted | contacted | no_reply | responded_positive | responded_negative | meeting_scheduled | meeting_done | in_diligence | committed | closed
- note: one sentence summarizing the interaction
- next_action: what should happen next (brief phrase)
- next_action_date: ISO date (YYYY-MM-DD) for the next action, or "" if unclear
- confidence: high | medium | low

Return ONLY valid JSON, no other text:
{
  "investor_name": "",
  "firm": "",
  "status": "",
  "note": "",
  "next_action": "",
  "next_action_date": "",
  "confidence": ""
}"""


def parse_update(text: str) -> dict:
    client = get_client()
    response = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=512,
        system=PARSE_PROMPT,
        messages=[{"role": "user", "content": f"Today: {date.today().isoformat()}\n\n{text}"}],
    )
    raw = response.content[0].text.strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    return json.loads(raw.strip())


# ── Streamlit app ─────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="SOAR Outreach Tracker",
    page_icon="📊",
    layout="wide",
)

st.markdown("""
<style>
    .stApp { max-width: 1200px; margin: 0 auto; }
    .cold-row { color: #888; }
</style>
""", unsafe_allow_html=True)


# ── Auth gate ─────────────────────────────────────────────────────────────────
if "authenticated" not in st.session_state:
    st.session_state.authenticated = False

if not st.session_state.authenticated:
    st.markdown("### SOAR Outreach Tracker")
    password = st.text_input("Password", type="password", key="auth_pw")
    if st.button("Enter"):
        if password == os.environ.get("OUTREACH_TRACKER_PASSWORD", "soar90day"):
            st.session_state.authenticated = True
            st.rerun()
        else:
            st.error("Incorrect password")
    st.stop()


# ── API client ────────────────────────────────────────────────────────────────
@st.cache_resource
def get_client():
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        st.error("ANTHROPIC_API_KEY not set.")
        st.stop()
    return Anthropic(api_key=api_key)


# ── Load pipeline (cached per session) ───────────────────────────────────────
if "pipeline" not in st.session_state:
    st.session_state.pipeline = []
    st.session_state.pipeline_sha = ""

if st.button("🔄 Refresh from GitHub", key="refresh"):
    rows, sha = load_pipeline()
    st.session_state.pipeline = rows
    st.session_state.pipeline_sha = sha
    st.success(f"Loaded {len(rows)} investors from pipeline.csv")

if not st.session_state.pipeline:
    rows, sha = load_pipeline()
    st.session_state.pipeline = rows
    st.session_state.pipeline_sha = sha


# ── Main UI ───────────────────────────────────────────────────────────────────
st.title("📊 SOAR Outreach Tracker")
st.caption(f"Pipeline: `{TRACKER_REPO}/{PIPELINE_FILE}` · {len(st.session_state.pipeline)} investors")

tab_pipeline, tab_log, tab_add, tab_export = st.tabs(
    ["📋 Pipeline", "✏️ Log Update", "➕ Add Investor", "📥 Export"]
)


# ── Tab 1: Pipeline View ──────────────────────────────────────────────────────
with tab_pipeline:
    rows = st.session_state.pipeline
    if not rows:
        st.info("No investors in pipeline yet. Use 'Add Investor' or 'Log Update' to get started.")
    else:
        # Alerts
        due = [r for r in rows if _due_today(r)]
        cold = [r for r in rows if _is_cold(r)]

        if due:
            st.warning(f"**⏰ {len(due)} follow-up(s) due today or overdue:**  " +
                       " · ".join(r["investor_name"] for r in due))
        if cold:
            st.error(f"**🧊 {len(cold)} gone cold (30+ days no response):**  " +
                     " · ".join(r["investor_name"] for r in cold))

        # Group display
        groups = {
            "🔥 Hot": [r for r in rows if r.get("status") in
                       ("responded_positive", "meeting_scheduled", "meeting_done", "in_diligence")],
            "📨 Waiting": [r for r in rows if r.get("status") in ("contacted", "no_reply")
                           and not _is_cold(r)],
            "🧊 Gone Cold": cold,
            "✅ Won": [r for r in rows if r.get("status") in ("committed", "closed")],
            "❌ Passed": [r for r in rows if r.get("status") == "responded_negative"],
            "📋 On Deck": [r for r in rows if r.get("status") == "not_contacted"],
        }

        for label, group in groups.items():
            if not group:
                continue
            with st.expander(f"{label} ({len(group)})", expanded=(label in ("🔥 Hot", "📨 Waiting"))):
                for r in group:
                    col1, col2, col3, col4 = st.columns([2, 2, 2, 3])
                    col1.markdown(f"**{r.get('investor_name', '—')}**")
                    col2.caption(r.get("firm", ""))
                    col3.caption(r.get("status", "").replace("_", " "))
                    col4.caption(r.get("next_action", "") or r.get("notes", ""))

        # Summary stats
        st.markdown("---")
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Total", len(rows))
        c2.metric("Hot", len(groups["🔥 Hot"]))
        c3.metric("Won", len(groups["✅ Won"]))
        c4.metric("Cold", len(cold))


# ── Tab 2: Log Update ─────────────────────────────────────────────────────────
with tab_log:
    st.markdown("Paste an email snippet, reply, or meeting note. Claude will extract the status update.")

    update_text = st.text_area(
        "Email / note / reply",
        placeholder=(
            "e.g. 'Got a reply from James Rose at Rose Family Office — he said he'd love to "
            "connect next week and learn more about SOAR. Asked for a deck first.'"
        ),
        height=120,
        key="log_text",
    )

    parse_btn = st.button("🔍 Parse Update", type="primary", key="parse_btn")

    if parse_btn and update_text.strip():
        with st.spinner("Parsing..."):
            try:
                parsed = parse_update(update_text)
                st.session_state.parsed_update = parsed
            except Exception as e:
                st.error(f"Parse failed: {e}")

    if "parsed_update" in st.session_state:
        parsed = st.session_state.parsed_update
        st.markdown("**Claude extracted:**")

        col1, col2 = st.columns(2)
        with col1:
            p_name = st.text_input("Investor name", value=parsed.get("investor_name", ""), key="p_name")
            p_firm = st.text_input("Firm", value=parsed.get("firm", ""), key="p_firm")
            p_status = st.selectbox("Status", STATUSES,
                                    index=STATUSES.index(parsed.get("status", "contacted"))
                                    if parsed.get("status") in STATUSES else 1,
                                    key="p_status")
        with col2:
            p_note = st.text_input("Note", value=parsed.get("note", ""), key="p_note")
            p_next = st.text_input("Next action", value=parsed.get("next_action", ""), key="p_next")
            p_next_date = st.text_input("Next action date (YYYY-MM-DD)",
                                        value=parsed.get("next_action_date", ""), key="p_next_date")

        st.caption(f"Confidence: {parsed.get('confidence', '?')}")

        if st.button("✅ Save Update", type="primary", key="save_update"):
            rows = st.session_state.pipeline
            sha = st.session_state.pipeline_sha
            today = date.today().isoformat()

            # Find existing row or create new one
            found = False
            for r in rows:
                if p_name.lower() in r.get("investor_name", "").lower() or \
                   r.get("investor_name", "").lower() in p_name.lower():
                    r["status"] = p_status
                    r["last_touchpoint_date"] = today
                    r["notes"] = p_note
                    r["next_action"] = p_next
                    r["next_action_date"] = p_next_date
                    if p_status == "contacted" and not r.get("contacted_date"):
                        r["contacted_date"] = today
                    found = True
                    break

            if not found:
                rows.append({
                    "investor_name": p_name,
                    "firm": p_firm,
                    "category": "",
                    "contacted_date": today if p_status == "contacted" else "",
                    "status": p_status,
                    "last_touchpoint_date": today,
                    "notes": p_note,
                    "next_action": p_next,
                    "next_action_date": p_next_date,
                })

            if save_pipeline(rows, sha, f"Update: {p_name} → {p_status}"):
                # Reload sha after save
                _, new_sha = load_pipeline()
                st.session_state.pipeline = rows
                st.session_state.pipeline_sha = new_sha
                del st.session_state.parsed_update
                st.success(f"Saved: {p_name} → {p_status}")
                st.rerun()
            else:
                st.error("GitHub write failed. Check GITHUB_TOKEN has write access.")


# ── Tab 3: Add Investor ───────────────────────────────────────────────────────
with tab_add:
    st.markdown("Manually add an investor to the pipeline.")

    with st.form("add_form"):
        col1, col2 = st.columns(2)
        with col1:
            a_name = st.text_input("Investor name *", placeholder="James Rose")
            a_firm = st.text_input("Firm", placeholder="Rose Family Office")
            a_category = st.selectbox("Category", [
                "01 Family Offices", "02 Connectors", "03 Investors",
                "04 Political Donors", "05 Angel Investors", "Other"
            ])
        with col2:
            a_status = st.selectbox("Initial status", STATUSES)
            a_contacted = st.text_input("Contacted date (YYYY-MM-DD)", placeholder=date.today().isoformat())
            a_next_action = st.text_input("Next action", placeholder="Send intro email")
            a_next_date = st.text_input("Next action date (YYYY-MM-DD)", placeholder="")
        a_notes = st.text_area("Notes", height=60, placeholder="Warm intro through Mona. Interested in AI workforce tools.")

        add_btn = st.form_submit_button("➕ Add to Pipeline", type="primary")

    if add_btn:
        if not a_name.strip():
            st.warning("Investor name is required.")
        else:
            rows = st.session_state.pipeline
            sha = st.session_state.pipeline_sha
            rows.append({
                "investor_name": a_name.strip(),
                "firm": a_firm.strip(),
                "category": a_category,
                "contacted_date": a_contacted.strip(),
                "status": a_status,
                "last_touchpoint_date": date.today().isoformat(),
                "notes": a_notes.strip(),
                "next_action": a_next_action.strip(),
                "next_action_date": a_next_date.strip(),
            })
            if save_pipeline(rows, sha, f"Add: {a_name.strip()}"):
                _, new_sha = load_pipeline()
                st.session_state.pipeline = rows
                st.session_state.pipeline_sha = new_sha
                st.success(f"Added {a_name.strip()} to pipeline.")
                st.rerun()
            else:
                st.error("GitHub write failed. Check GITHUB_TOKEN has write access.")


# ── Tab 4: Export ─────────────────────────────────────────────────────────────
with tab_export:
    rows = st.session_state.pipeline
    if not rows:
        st.info("Pipeline is empty.")
    else:
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        csv_str = buf.getvalue()

        st.download_button(
            "📥 Download pipeline.csv",
            data=csv_str,
            file_name=f"soar_outreach_{date.today().isoformat()}.csv",
            mime="text/csv",
        )

        st.markdown("**Current pipeline:**")
        st.dataframe(rows, use_container_width=True)


# ── Footer ────────────────────────────────────────────────────────────────────
st.markdown("---")
st.caption("SOAR AI · Outreach Tracker v0.1 · S-25 · State: GitHub CSV · Powered by Claude")
