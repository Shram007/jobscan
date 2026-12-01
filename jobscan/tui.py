#!/usr/bin/env python3
"""`jobs tui`: the job dashboard as an interactive terminal app.

Textual is an optional extra (`pip install textual`, or `pip install jobscan[tui]`).
Everything the pipeline needs stays stdlib-only: this module imports Textual only
inside run(), and the data helpers below are plain Python with their own selftest.

Tabs        1 Next (ranked apply queue)   2 All jobs (pending, filterable)   3 Pipeline (funnel, follow-ups)
Navigation  j/k or arrows, g/G top/bottom, 1/2/3 or Tab to switch tabs
Actions     m mark a role (status picker)   o open the posting   r refresh   s sort (All jobs)
            / filter (All jobs)   q quit
Apply flow  t tailor a resume (picker: cloud/local, with or without cover letter)
            a apply: build the apply pack and open the posting      l ask the named referrer (draft to clipboard)
            v view the tailored resume PDF                          then m -> Applied once you have submitted
Inbox       4 Inbox tab: status changes suggested from application emails (jobscan/inbox.py)
            i read mail now   y accept the highlighted suggestion   n dismiss it   o open the email

Reads the same files as the page and the other CLI commands, so it works with the server
down. Marking a role goes through the server (/api/job-action), so it needs it running.

  python tui.py              launch
  python tui.py --selftest   data helpers + a headless run when Textual is installed
"""
import argparse
import datetime as dt
import os
import sys
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import applications  # noqa: E402
import apply_queue  # noqa: E402
import candidate  # noqa: E402
from filters import normalize_url  # noqa: E402

# Catppuccin Mocha, the same palette career-ops uses. Textual ships the theme; these
# hex values colour the cells we render ourselves (scores, statuses, funnel bars).
MOCHA = {"text": "#cdd6f4", "subtext": "#a6adc8", "overlay": "#6c7086", "green": "#a6e3a1",
         "yellow": "#f9e2af", "peach": "#fab387", "red": "#f38ba8", "blue": "#89b4fa",
         "sky": "#89dceb", "mauve": "#cba6f7", "pink": "#f5c2e7"}

STATUS_COLOR = {"pending": MOCHA["subtext"], "applied": MOCHA["sky"], "oa": MOCHA["mauve"],
                "interview": MOCHA["yellow"], "offer": MOCHA["green"], "rejected": MOCHA["red"]}
STATUS_ORDER = ("pending", "applied", "oa", "interview", "offer", "rejected")
# (label, word `jobs.mark_action` understands)
PICKER = [("Pending", "pending"), ("Applied", "applied"), ("OA", "oa"), ("Interview", "interview"),
          ("Offer", "offer"), ("Rejected", "rejected"), ("Closed (posting is gone)", "closed"),
          ("Not a fit", "notfit")]
SORTS = ("score", "newest", "company")
GRADE_RANK = {"strong": 0, "good": 1, "partial": 2}
# (label, mode, cover letter) for the tailoring picker; the option id is its index
TAILOR_CHOICES = [("Cloud (uses credit, runs in the background)", "cloud", False),
                  ("Cloud + cover letter", "cloud", True),
                  ("Local (your plan usage, this machine)", "local", False),
                  ("Local + cover letter", "local", True)]


# ── pure helpers (stdlib only, selftested) ────────────────────────────────────

def score_color(score, est=False):
    """Colour for a 0-100 match score. Title-only estimates stay muted."""
    if score is None or est:
        return MOCHA["overlay"]
    if score >= 90:
        return MOCHA["green"]
    if score >= 80:
        return MOCHA["sky"]
    if score >= 70:
        return MOCHA["yellow"]
    return MOCHA["peach"]


def score_text(score, est=False):
    if score is None:
        return "--"
    return ("~%d" if est else "%d") % score


def bar(n, biggest, width=24):
    """Block bar scaled to the biggest count; at least one block for any non-zero count."""
    if biggest <= 0 or n <= 0:
        return ""
    return "█" * max(1, round(width * n / float(biggest)))


def grade_of(job):
    g = "".join(c for c in str(job.get("match") or "") if c.isalpha()).lower()
    return g if g in GRADE_RANK else "partial"


def resume_state(url, resumes, runs):
    """'ready' (a tailored resume is on disk), 'tailoring' (a run is in flight) or 'none'."""
    if resumes:
        return "ready"
    n = normalize_url(url)
    for r in runs or []:
        if normalize_url(r.get("url") or "") == n and r.get("status") in ("running", "in-cloud"):
            return "tailoring"
    return "none"


RESUME_CELL = {"ready": ("✔ ready", MOCHA["green"]), "tailoring": ("⏳ tailoring", MOCHA["yellow"]), "none": ("· none", MOCHA["overlay"])}


def funnel(jobs):
    """{status: count} over every job on the board, in STATUS_ORDER."""
    out = {s: 0 for s in STATUS_ORDER}
    for j in jobs.values():
        s = j.get("status") or "pending"
        if s in out:
            out[s] += 1
    return out


def all_rows(jobs, scores, blocked, text="", sort="score", status="pending"):
    """Rows for the All jobs tab: dicts with the job, its match record and a sortable key.
    Blocked (Not a fit / Closed) URLs never show. `text` filters company, title and location."""
    blocked = {normalize_url(u) for u in blocked}
    words = [w for w in (text or "").lower().split() if w]
    rows = []
    for url, j in jobs.items():
        if normalize_url(url) in blocked or not j.get("title"):
            continue
        if status and (j.get("status") or "pending") != status:
            continue
        hay = " ".join((j.get("company") or "", j.get("title") or "", j.get("location") or "")).lower()
        if not all(w in hay for w in words):
            continue
        rec = scores.get(url) or {}
        sc = rec.get("score") if isinstance(rec.get("score"), (int, float)) else None
        rows.append({"url": url, "job": j, "score": sc, "est": bool(rec.get("est")), "rec": rec})
    if sort == "company":
        rows.sort(key=lambda r: ((r["job"].get("company") or "").lower(), -(r["score"] or -1)))
    elif sort == "newest":
        rows.sort(key=lambda r: (r["job"].get("postedDate") or "")[:10], reverse=True)
    else:
        rows.sort(key=lambda r: (-(r["score"] if r["score"] is not None else -1), grade_of(r["job"]) != "strong",
                                 (r["job"].get("postedDate") or "")[:10] == "", r["job"].get("company") or ""))
    return rows


def e(text):
    """Escape Rich markup brackets so titles like "SWE [Remote]" print literally. Plain
    stdlib on purpose: the helpers must run where Rich is not installed (CI)."""
    return str(text).replace("[", "\\[")


def preview_for(item, kind):
    """Rich-markup text for the preview pane. kind: 'queue' (an apply_queue item), 'job'
    or 'inbox' (an inbox.py suggestion)."""
    if kind == "inbox":
        col = STATUS_COLOR.get(item.get("suggested"), MOCHA["text"])
        return "\n".join([
            "[b %s]%s?[/]  [b]%s[/] · %s  [%s](now %s, %s)[/]" % (col, e(item.get("suggested", "").upper()), e(item.get("company", "")),
                                                               e(item.get("title", "")), MOCHA["subtext"], e(item.get("current", "")),
                                                               e(item.get("confidence", ""))),
            "[%s]%s · %s · %s[/]" % (MOCHA["subtext"], e(item.get("date", "")), e(item.get("from", "")), e(item.get("account", ""))),
            "[b]%s[/]" % e(item.get("subject", "")),
            "[%s]%s[/]" % (MOCHA["overlay"], e(item.get("snippet", ""))),
            "[%s]why: %s[/]" % (MOCHA["overlay"], e(item.get("why", ""))),
            "[%s]y accept · n dismiss · o open the email[/]" % MOCHA["mauve"]])
    if kind == "queue":
        j, rec = item, item
        sc, est = item.get("score"), bool(item.get("scoreEst"))
        reasons = item.get("reasons") or []
        matched, missing = item.get("matched") or [], item.get("missing") or []
        h1b, resumes = item.get("h1b"), item.get("resumes") or []
        extra = ["%s ~%dm to apply" % (item.get("ats", ""), item.get("estMinutes", 0))]
        if item.get("action") == "ask":
            extra.insert(0, "[b]%s[/] first: ask %s for a referral" % ("ASK", e(item.get("referrer") or "your referrer")))
    else:
        j, rec = item["job"], item["rec"]
        sc, est = item["score"], item["est"]
        reasons = []
        matched, missing = rec.get("matched") or [], rec.get("missing") or []
        h1b, resumes = j.get("h1b"), []
        extra = []
    head = "[b %s]%s[/]  [b]%s[/] · %s" % (MOCHA["blue"], e(score_text(sc, est)), e(j.get("company") or ""), e(j.get("title") or ""))
    meta = " · ".join(x for x in [e(str(j.get("location") or "")), "posted " + e((j.get("postedDate") or "undated")[:10]),
                                  "status " + e(str(j.get("status") or "pending"))] if x)
    lines = [head, "[%s]%s[/]" % (MOCHA["subtext"], meta)]
    for x in extra:
        lines.append(x)
    if matched:
        lines.append("[%s]has:[/] %s" % (MOCHA["green"], e(", ".join(matched[:8]))))
    if missing:
        lines.append("[%s]missing:[/] %s" % (MOCHA["red"], e(", ".join(missing[:5]))))
    if isinstance(h1b, int) and not isinstance(h1b, bool):
        lines.append("[%s]H-1B:[/] %s" % (MOCHA["mauve"], "%d engineering filings" % h1b if h1b else "no filings on record"))
    if reasons:
        lines.append("[%s]why: %s[/]" % (MOCHA["overlay"], e(" · ".join(reasons[:6]))))
    if resumes:
        lines.append("[%s]resume ready[/]" % MOCHA["green"])
    lines.append("[%s]%s[/]" % (MOCHA["overlay"], e(j.get("url") or "")))
    return "\n".join(lines)


def pipeline_text(jobs, queue_len, followups):
    counts = funnel(jobs)
    biggest = max(counts.values() or [0])
    lines = ["[b %s]Pipeline funnel[/]  [%s](%d roles on the board)[/]" % (MOCHA["sky"], MOCHA["subtext"], sum(counts.values())), ""]
    for s in STATUS_ORDER:
        lines.append("  [%s]%-10s[/] [%s]%s[/] %d" % (STATUS_COLOR[s], s, STATUS_COLOR[s], bar(counts[s], biggest), counts[s]))
    lines += ["", "[b %s]Apply next[/]  %d roles ready (score floor from queue-config.json)" % (MOCHA["mauve"], queue_len), ""]
    lines.append("[b %s]Follow-ups due[/]  [%s](applied 10+ days ago, no change): %d[/]" % (MOCHA["yellow"], MOCHA["subtext"], len(followups)))
    for f in followups[:12]:
        lines.append("  %s | %s | [%s]%s days[/]" % (e(f.get("company", "")), e((f.get("title") or "")[:60]), MOCHA["peach"], f.get("ageDays")))
    return "\n".join(lines)


def load_data(use_sheet=False, limit=40):
    """Everything the app shows, from disk. Pure reads; safe with the server down."""
    ctx = apply_queue.load_context(use_sheet=use_sheet)
    cfg = apply_queue.load_config()
    today = candidate.local_today()
    queue = apply_queue.build_queue(ctx["jobs"], ctx["resumes"], cfg, today, ctx["blocked"], ctx["verdicts"],
                                    ctx["excluded"], limit, None, scores=ctx["scores"],
                                    referral_companies=ctx["referralCompanies"], referrals=ctx["referrals"], asks=ctx["asks"])
    rep = applications.build_report(ctx["jobs"], ctx["resumes"], today, 10)
    import inbox
    import tailor
    return {"jobs": ctx["jobs"], "scores": ctx["scores"], "blocked": ctx["blocked"], "queue": queue,
            "followups": rep.get("followup", []), "today": today, "runs": tailor.load_jobs(),
            "inbox": inbox.load_suggestions()}


# ── the app (Textual imported lazily) ─────────────────────────────────────────

def build_app():
    from rich.text import Text
    from textual.app import App, ComposeResult
    from textual.binding import Binding
    from textual.containers import Vertical
    from textual.screen import ModalScreen
    from textual.widgets import DataTable, Footer, Input, OptionList, Static, TabbedContent, TabPane
    from textual.widgets.option_list import Option

    import jobs as jobs_cli

    class FocusStatic(Static):
        """A pane with no table still needs something focusable, or focus stays on the hidden
        table of the tab we left and TabbedContent switches straight back to that tab."""
        can_focus = True

    class StatusPicker(ModalScreen):
        BINDINGS = [Binding("escape", "dismiss(None)", "Cancel")]
        DEFAULT_CSS = """
        StatusPicker { align: center middle; }
        StatusPicker > Vertical { width: 40; height: auto; max-height: 20; border: round $primary;
                                  background: $surface; padding: 1 2; }
        StatusPicker .title { text-style: bold; padding-bottom: 1; }
        """

        def __init__(self, label):
            super().__init__()
            self.label = label

        def compose(self):
            with Vertical():
                yield Static("Mark: %s" % self.label, classes="title", markup=False)
                yield OptionList(*[Option(lbl, id=word) for lbl, word in PICKER])

        def on_option_list_option_selected(self, event):
            self.dismiss(event.option.id)

    class TailorPicker(ModalScreen):
        BINDINGS = [Binding("escape", "dismiss(None)", "Cancel")]
        DEFAULT_CSS = """
        TailorPicker { align: center middle; }
        TailorPicker > Vertical { width: 56; height: auto; border: round $primary; background: $surface; padding: 1 2; }
        TailorPicker .title { text-style: bold; padding-bottom: 1; }
        """

        def __init__(self, label):
            super().__init__()
            self.label = label

        def compose(self):
            with Vertical():
                yield Static("Tailor resume: %s" % self.label, classes="title", markup=False)
                yield OptionList(*[Option(lbl, id=str(i)) for i, (lbl, _m, _c) in enumerate(TAILOR_CHOICES)])

        def on_option_list_option_selected(self, event):
            self.dismiss(int(event.option.id))

    class JobsApp(App):
        TITLE = "Job dashboard"
        CSS = """
        #topbar { height: 1; padding: 0 2; background: $panel; color: $text; }
        #filter { margin: 0 1; }
        DataTable { height: 1fr; }
        #preview { height: 9; padding: 0 2; border-top: tall $primary; background: $surface; }
        TabbedContent { height: 1fr; }
        TabPane { padding: 0; }
        #pipeline { padding: 1 2; height: 1fr; overflow-y: auto; }
        """
        BINDINGS = [
            Binding("q", "quit", "Quit"),
            Binding("r", "refresh", "Refresh"),
            Binding("m", "mark", "Mark"),
            Binding("o", "open_url", "Open"),
            Binding("t", "tailor", "Tailor"),
            Binding("a", "apply", "Apply"),
            Binding("l", "ask", "Ask referrer"),
            Binding("v", "view_resume", "View PDF"),
            Binding("s", "cycle_sort", "Sort"),
            Binding("slash", "focus_filter", "Filter", key_display="/"),
            Binding("1", "tab('next')", "Next"),
            Binding("2", "tab('all')", "All"),
            Binding("3", "tab('pipe')", "Pipeline", priority=True),
            Binding("4", "tab('inbox')", "Inbox"),
            Binding("i", "fetch_inbox", "Read mail"),
            Binding("y", "accept", "Accept", show=False),
            Binding("n", "dismiss", "Dismiss", show=False),
            Binding("j", "cursor_down", show=False),
            Binding("k", "cursor_up", show=False),
            Binding("g", "top", show=False),
            Binding("G", "bottom", show=False),
        ]

        def __init__(self, data_loader=load_data):
            super().__init__()
            self.loader = data_loader
            self.data = None
            self.sort = "score"
            self.filter_text = ""
            self.rows_by_key = {}
            self.filtering = False

        # layout
        def compose(self) -> ComposeResult:
            yield Static("", id="topbar")
            with TabbedContent(initial="next"):
                with TabPane("Next", id="next"):
                    yield DataTable(id="t-next", cursor_type="row", zebra_stripes=True)
                with TabPane("All jobs", id="all"):
                    yield Input(placeholder="filter by company, title or location", id="filter")
                    yield DataTable(id="t-all", cursor_type="row", zebra_stripes=True)
                with TabPane("Pipeline", id="pipe"):
                    yield FocusStatic("", id="pipeline")
                with TabPane("Inbox", id="inbox"):
                    yield DataTable(id="t-inbox", cursor_type="row", zebra_stripes=True)
            yield Static("", id="preview")
            yield Footer()

        def on_mount(self):
            try:
                self.theme = "catppuccin-mocha"
            except Exception:  # noqa: BLE001 -- older Textual without the theme
                pass
            nxt = self.query_one("#t-next", DataTable)
            nxt.add_columns("#", "Score", "Company", "Title", "Resume", "Min", "Form")
            al = self.query_one("#t-all", DataTable)
            al.add_columns("Score", "Company", "Title", "Posted", "H-1B")
            self.query_one("#t-inbox", DataTable).add_columns("Suggest", "Company", "Role", "Now", "Email", "Subject")
            self.action_refresh()
            self.call_after_refresh(nxt.focus)

        # data
        def action_refresh(self):
            try:
                self.data = self.loader()
            except Exception as ex:  # noqa: BLE001 -- show it instead of crashing the screen
                self.notify("could not load data: %s" % ex, severity="error")
                return
            self.fill_next()
            self.fill_all()
            self.fill_inbox()
            self.query_one("#pipeline", FocusStatic).update(
                pipeline_text(self.data["jobs"], len(self.data["queue"]), self.data["followups"]))
            self.update_topbar()
            self.show_preview()

        def update_topbar(self):
            f = funnel(self.data["jobs"])
            up = "[green]●[/] server" if self.server_up() else "[red]○[/] server down (marking disabled)"
            self.query_one("#topbar", Static).update(
                "[b]JOB DASHBOARD[/]   %d pending · %d applied · %d interviewing   %s   [dim]sort: %s[/]" % (
                    f["pending"], f["applied"], f["interview"], up, self.sort))

        @staticmethod
        def server_up():
            try:
                jobs_cli.api("GET", "/healthz", timeout=2)
                return True
            except jobs_cli.ServerDown:
                return False

        def fill_next(self):
            t = self.query_one("#t-next", DataTable)
            t.clear()
            for n, i in enumerate(self.data["queue"], 1):
                key = "q:%s" % i["url"]
                self.rows_by_key[key] = ("queue", i)
                ask = "ASK " if i.get("action") == "ask" else ""
                rs = resume_state(i["url"], i.get("resumes"), self.data.get("runs"))
                t.add_row(Text(str(n), style=MOCHA["overlay"]),
                          Text(score_text(i.get("score"), i.get("scoreEst")), style="bold " + score_color(i.get("score"), i.get("scoreEst"))),
                          Text(ask + i["company"], style=MOCHA["peach"] if ask else MOCHA["text"], no_wrap=True),
                          Text(i["title"], style=MOCHA["subtext"], no_wrap=True),
                          Text(RESUME_CELL[rs][0], style=RESUME_CELL[rs][1]),
                          Text("%dm" % i.get("estMinutes", 0), style=MOCHA["overlay"]),
                          Text(i.get("ats", ""), style=MOCHA["overlay"]), key=key)

        def fill_all(self):
            t = self.query_one("#t-all", DataTable)
            t.clear()
            for r in all_rows(self.data["jobs"], self.data["scores"], self.data["blocked"], self.filter_text, self.sort)[:1500]:
                j = r["job"]
                key = "a:%s" % r["url"]
                self.rows_by_key[key] = ("job", r)
                h = j.get("h1b")
                t.add_row(Text(score_text(r["score"], r["est"]), style="bold " + score_color(r["score"], r["est"])),
                          Text(j.get("company") or "", style=MOCHA["text"], no_wrap=True),
                          Text(j.get("title") or "", style=MOCHA["subtext"], no_wrap=True),
                          Text((j.get("postedDate") or "—")[:10], style=MOCHA["overlay"]),
                          Text("" if h is None else (str(h) if h else "none"), style=MOCHA["mauve"]), key=key)

        def fill_inbox(self):
            t = self.query_one("#t-inbox", DataTable)
            t.clear()
            for s in self.data.get("inbox") or []:
                key = "i:%s" % s["id"]
                self.rows_by_key[key] = ("inbox", s)
                t.add_row(Text(s["suggested"].upper(), style="bold " + STATUS_COLOR.get(s["suggested"], MOCHA["text"])),
                          Text(s["company"], style=MOCHA["text"], no_wrap=True),
                          Text(s["title"], style=MOCHA["subtext"], no_wrap=True),
                          Text(s["current"], style=STATUS_COLOR.get(s["current"], MOCHA["overlay"])),
                          Text(s["date"], style=MOCHA["overlay"]),
                          Text(s["subject"], style=MOCHA["overlay"], no_wrap=True), key=key)

        # preview + selection
        def current(self):
            """(kind, item) for the highlighted row of the visible table, or None."""
            tab = self.query_one(TabbedContent).active
            tid = {"next": "#t-next", "all": "#t-all", "inbox": "#t-inbox"}.get(tab)
            if not tid:
                return None
            t = self.query_one(tid, DataTable)
            if t.row_count == 0:
                return None
            try:
                key = t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value
            except Exception:  # noqa: BLE001
                return None
            return self.rows_by_key.get(key)

        def show_preview(self):
            cur = self.current()
            pv = self.query_one("#preview", Static)
            pv.update(preview_for(cur[1], cur[0]) if cur else "[dim]nothing selected[/]")

        def on_data_table_row_highlighted(self, event):
            self.show_preview()

        def on_tabbed_content_tab_activated(self, event):
            # Switching to All jobs would otherwise leave focus on the filter box, which then
            # swallows the digit and letter shortcuts. Focus the table unless / asked for the box.
            if not self.filtering:
                tid = {"next": "#t-next", "all": "#t-all", "pipe": "#pipeline", "inbox": "#t-inbox"}.get(self.query_one(TabbedContent).active)
                if tid:
                    self.call_after_refresh(self.query_one(tid).focus)
            self.show_preview()

        def on_input_changed(self, event):
            if event.input.id == "filter":
                self.filter_text = event.value
                self.fill_all()

        def on_input_submitted(self, event):
            self.filtering = False
            self.query_one("#t-all", DataTable).focus()

        # actions
        def action_tab(self, name):
            if name != "all":
                self.filtering = False
            self.query_one(TabbedContent).active = name

        def action_cursor_down(self):
            t = self.focused
            if isinstance(t, DataTable):
                t.action_cursor_down()

        def action_cursor_up(self):
            t = self.focused
            if isinstance(t, DataTable):
                t.action_cursor_up()

        def action_top(self):
            t = self.focused
            if isinstance(t, DataTable):
                t.action_scroll_top()
                t.move_cursor(row=0)

        def action_bottom(self):
            t = self.focused
            if isinstance(t, DataTable) and t.row_count:
                t.move_cursor(row=t.row_count - 1)

        def action_focus_filter(self):
            self.filtering = True
            self.action_tab("all")
            self.call_after_refresh(self.query_one("#filter", Input).focus)

        def on_key(self, event):
            if event.key == "escape" and self.filtering:
                self.filtering = False
                self.query_one("#t-all", DataTable).focus()

        def action_cycle_sort(self):
            self.sort = SORTS[(SORTS.index(self.sort) + 1) % len(SORTS)]
            if self.data:
                self.fill_all()
                self.update_topbar()
                self.notify("All jobs sorted by %s" % self.sort)

        def action_open_url(self):
            cur = self.current()
            if cur:
                url = (cur[1].get("mailUrl") or cur[1]["url"]) if cur[0] == "inbox" else cur[1]["url"]
                webbrowser.open(url)
                self.notify("opened in your browser")

        # apply flow: each key does one step; m marks Applied when you have submitted
        def selected_job(self):
            cur = self.current()
            if not cur:
                return None
            item = cur[1]
            j = item if cur[0] in ("queue", "inbox") else dict(item["job"], url=item["url"])
            return {"url": j["url"], "company": j.get("company", ""), "title": j.get("title", "")}

        def run_bg(self, label, fn, after=None):
            """Run a blocking call off the UI thread; fn returns (ok, message). `after` runs on the
            UI thread once it is done (default: reload tailoring runs)."""
            self.notify(label + "…")

            def work():
                try:
                    ok, msg = fn()
                except jobs_cli.ServerDown:
                    ok, msg = False, "server not running: start it (restart-dashboard.bat)"
                except Exception as ex:  # noqa: BLE001 -- surface it, never crash the screen
                    ok, msg = False, "%s" % ex
                self.call_from_thread(self.notify, msg, severity="information" if ok else "error", timeout=10)
                self.call_from_thread(after or self.reload_runs)
            self.run_worker(work, thread=True)

        # inbox: suggestions from application emails, applied only when you accept them
        def reload_inbox(self):
            import inbox
            if self.data is not None:
                self.data["inbox"] = inbox.load_suggestions()
                self.fill_inbox()
                self.show_preview()

        def action_fetch_inbox(self):
            import inbox

            def go():
                sugg, stats, errors = inbox.fetch()
                if errors and not stats.get("emails"):
                    return False, "; ".join(errors)
                msg = "%d emails read, %d suggestion(s)" % (stats.get("emails", 0), len(sugg))
                return True, msg + ("; errors: " + "; ".join(errors) if errors else "")
            self.action_tab("inbox")
            self.run_bg("reading mail", go, after=self.reload_inbox)

        def _inbox_item(self):
            cur = self.current()
            return cur[1] if cur and cur[0] == "inbox" else None

        def action_accept(self):
            import inbox
            s = self._inbox_item()
            if not s:
                return

            res = {}

            def go():
                ok, msg = inbox.accept(s)
                res["ok"] = ok
                return ok, msg

            def done():
                j = self.data["jobs"].get(s["url"])
                if res.get("ok") and j is not None:
                    j["status"] = s["suggested"]
                    self.data["queue"] = [i for i in self.data["queue"] if i["url"] != s["url"]]
                    self.fill_next()
                    self.fill_all()
                self.reload_inbox()
                self.update_topbar()
            self.run_bg("accepting", go, after=done)

        def action_dismiss(self):
            import inbox
            s = self._inbox_item()
            if s:
                self.run_bg("dismissing", lambda: inbox.dismiss(s), after=self.reload_inbox)

        def reload_runs(self):
            import tailor
            if self.data is not None:
                self.data["runs"] = tailor.load_jobs()
                self.fill_next()

        def action_tailor(self):
            job = self.selected_job()
            if not job:
                return

            def done(idx):
                if idx is not None:
                    _lbl, mode, cover = TAILOR_CHOICES[idx]
                    self.run_bg("tailoring %s (%s%s)" % (job["company"], mode, " + cover letter" if cover else ""),
                                lambda: jobs_cli.start_tailor(job, mode, cover))
            self.push_screen(TailorPicker("%s | %s" % (job["company"], job["title"])), done)

        def action_apply(self):
            job = self.selected_job()
            if job:
                self.run_bg("building apply pack for %s" % job["company"], lambda: jobs_cli.build_pack(job))

        def action_ask(self):
            job = self.selected_job()
            if job:
                def go():
                    code, _text, msg = jobs_cli.ask_referral(job)
                    return code == 0, msg
                self.run_bg("asking referrer at %s" % job["company"], go)

        def action_view_resume(self):
            job = self.selected_job()
            if job:
                def go():
                    code, msg = jobs_cli.open_resume(job)
                    return code == 0, msg
                self.run_bg("opening resume for %s" % job["company"], go)

        def action_mark(self):
            cur = self.current()
            if not cur:
                return
            item = cur[1]
            job = item if cur[0] in ("queue", "inbox") else item["job"]
            label = "%s | %s" % (job.get("company", ""), job.get("title", ""))

            def done(word):
                if word:
                    self.apply_mark(item["url"], word, label)
            self.push_screen(StatusPicker(label), done)

        def apply_mark(self, url, word, label):
            act = jobs_cli.mark_action(word)
            if not act:
                return
            try:
                r = jobs_cli.api("POST", "/api/job-action", dict(url=url, **act), timeout=8)
            except jobs_cli.ServerDown:
                self.notify("server not running: start it (restart-dashboard.bat) to mark roles", severity="error")
                return
            if not r.get("ok"):
                self.notify("not changed: %s" % r.get("error"), severity="error")
                return
            self.notify("%s -> %s" % (label, word))
            j = self.data["jobs"].get(url)
            if j is not None and act["kind"] == "status":
                j["status"] = act["status"]
            elif act["kind"] == "remove":
                self.data["blocked"].add(url)
            self.data["queue"] = [i for i in self.data["queue"] if i["url"] != url]
            self.fill_next()
            self.fill_all()
            self.update_topbar()
            self.show_preview()

    return JobsApp


def run():
    try:
        import textual  # noqa: F401
    except ImportError:
        print("The terminal UI needs Textual:  pip install textual   (or: pip install \"jobscan[tui]\")")
        print("Everything else (jobs next, jobs show, ...) works without it.")
        return 3
    build_app()().run()
    return 0


# ── selftest ──────────────────────────────────────────────────────────────────

def _selftest():
    fails = []
    n = [0]

    def check(name, got, want):
        n[0] += 1
        if got != want:
            fails.append("  %s: got %r want %r" % (name, got, want))

    check("score 95 green", score_color(95), MOCHA["green"])
    check("score 85 sky", score_color(85), MOCHA["sky"])
    check("score 72 yellow", score_color(72), MOCHA["yellow"])
    check("score 50 peach", score_color(50), MOCHA["peach"])
    check("estimate muted", score_color(95, est=True), MOCHA["overlay"])
    check("no score muted", score_color(None), MOCHA["overlay"])
    check("score text", (score_text(88), score_text(61, True), score_text(None)), ("88", "~61", "--"))
    check("bar scales", (bar(5, 10, 10), bar(10, 10, 10), bar(0, 10), bar(1, 1000, 10)), ("█" * 5, "█" * 10, "", "█"))
    runs = [{"url": "https://a/9", "status": "running"}, {"url": "https://a/8", "status": "done"}]
    check("resume ready wins", resume_state("https://a/9", ["x.pdf"], runs), "ready")
    check("resume tailoring while a run is in flight", resume_state("https://a/9/", [], runs), "tailoring")
    check("finished run without a file is none", resume_state("https://a/8", [], runs), "none")
    check("no runs", resume_state("https://a/1", None, None), "none")
    check("tailor choices", [(m, c) for _l, m, c in TAILOR_CHOICES], [("cloud", False), ("cloud", True), ("local", False), ("local", True)])
    check("grade parse", (grade_of({"match": "🔥 Strong"}), grade_of({"match": "✅ Good"}), grade_of({})), ("strong", "good", "partial"))

    jobs = {"https://a/1": {"company": "Acme", "title": "Backend Engineer", "status": "pending", "postedDate": "2026-10-10", "match": "Good"},
            "https://a/2": {"company": "Beta", "title": "ML Engineer", "status": "pending", "postedDate": "2026-10-12", "match": "Strong"},
            "https://a/3": {"company": "Gamma", "title": "SWE", "status": "applied", "postedDate": "2026-10-01"},
            "https://a/4": {"company": "Blocked", "title": "SWE", "status": "pending"},
            "https://a/5": {"company": "Delta", "title": "Data Engineer", "status": "pending", "location": "Remote"}}
    scores = {"https://a/1": {"score": 80}, "https://a/2": {"score": 91}, "https://a/5": {"score": 70, "est": True}}
    rows = all_rows(jobs, scores, {"https://a/4"})
    check("pending only, blocked hidden", [r["url"] for r in rows], ["https://a/2", "https://a/1", "https://a/5"])
    check("text filter on company", [r["url"] for r in all_rows(jobs, scores, set(), "beta")], ["https://a/2"])
    check("text filter needs every word", [r["url"] for r in all_rows(jobs, scores, set(), "engineer remote")], ["https://a/5"])
    check("status filter", [r["url"] for r in all_rows(jobs, scores, set(), status="applied")], ["https://a/3"])
    check("sort newest", [r["url"] for r in all_rows(jobs, scores, {"https://a/4"}, sort="newest")][0], "https://a/2")
    check("sort company", [r["job"]["company"] for r in all_rows(jobs, scores, {"https://a/4"}, sort="company")], ["Acme", "Beta", "Delta"])
    check("funnel", funnel(jobs), {"pending": 4, "applied": 1, "oa": 0, "interview": 0, "offer": 0, "rejected": 0})
    q = {"url": "https://a/2", "company": "Beta", "title": "ML [engineer]", "score": 91, "scoreEst": False, "action": "ask",
         "referrer": "Pat", "estMinutes": 3, "ats": "ashby", "reasons": ["match 91"], "matched": ["python"], "missing": ["nlp"],
         "h1b": 12, "resumes": ["x.pdf"]}
    pv = preview_for(q, "queue")
    check("queue preview content", all(s in pv for s in ("91", "Beta", "ASK", "Pat", "python", "nlp", "12 engineering", "resume ready")), True)
    check("markup in titles is escaped", "\\[engineer]" in pv, True)
    check("job preview", "Acme" in preview_for(rows[1], "job"), True)
    check("pipeline text", all(s in pipeline_text(jobs, 3, [{"company": "Gamma", "title": "SWE", "ageDays": 15}]) for s in ("pending", "Gamma", "15 days")), True)

    try:
        import asyncio
        import textual  # noqa: F401
        sug = {"id": "me:<1@x>", "account": "redacted@example.com", "date": "2026-10-20", "from": "Acme Recruiting", "subject": "Your application",
               "snippet": "Unfortunately", "mailUrl": "https://mail.google.com/x", "url": "https://a/1", "company": "Acme",
               "title": "Backend Engineer", "current": "pending", "suggested": "rejected", "cue": "unfortunately",
               "confidence": "high", "why": "x"}
        data = {"jobs": jobs, "scores": scores, "blocked": {"https://a/4"}, "queue": [q], "followups": [], "today": dt.date(2026, 10, 17),
                "inbox": [sug]}

        async def drive():
            app = build_app()(data_loader=lambda: {**data, "blocked": set(data["blocked"]), "queue": list(data["queue"])})
            async with app.run_test(size=(120, 40)) as pilot:
                await pilot.pause(0.5)
                from textual.widgets import DataTable
                check("next table filled", app.query_one("#t-next", DataTable).row_count, 1)
                check("all table filled", app.query_one("#t-all", DataTable).row_count, 3)
                await pilot.press("2")
                await pilot.pause(0.3)
                check("tab 2 active", app.query_one("TabbedContent").active, "all")
                await pilot.press("3")
                await pilot.pause(0.3)
                check("tab 3 active", app.query_one("TabbedContent").active, "pipe")
                await pilot.press("1")
                await pilot.pause(0.3)
                await pilot.press("m")
                await pilot.pause(0.3)
                check("picker opens", app.screen.__class__.__name__, "StatusPicker")
                await pilot.press("escape")
                await pilot.pause()
                check("picker closes", app.screen.__class__.__name__ != "StatusPicker", True)
                await pilot.press("1")
                await pilot.pause(0.3)
                import jobs as jobs_cli
                calls = []
                real = (jobs_cli.start_tailor, jobs_cli.build_pack, jobs_cli.ask_referral, jobs_cli.open_resume)
                jobs_cli.start_tailor = lambda job, mode="cloud", cover_letter=False: (calls.append(("tailor", job["url"], mode, cover_letter)) or (True, "ok"))
                jobs_cli.build_pack = lambda job: (calls.append(("pack", job["url"])) or (True, "ok"))
                jobs_cli.ask_referral = lambda job: (calls.append(("ask", job["company"])) or (0, "", "ok"))
                jobs_cli.open_resume = lambda job: (calls.append(("view", job["company"])) or (0, "ok"))
                try:
                    await pilot.press("t")
                    await pilot.pause(0.3)
                    check("tailor picker opens", app.screen.__class__.__name__, "TailorPicker")
                    await pilot.press("down", "down", "enter")
                    await pilot.pause(0.6)
                    check("tailor local run requested", calls[:1], [("tailor", "https://a/2", "local", False)])
                    await pilot.press("a")
                    await pilot.pause(0.6)
                    await pilot.press("l")
                    await pilot.pause(0.6)
                    await pilot.press("v")
                    await pilot.pause(0.6)
                    check("apply, ask, view each fired once", calls[1:], [("pack", "https://a/2"), ("ask", "Beta"), ("view", "Beta")])
                finally:
                    jobs_cli.start_tailor, jobs_cli.build_pack, jobs_cli.ask_referral, jobs_cli.open_resume = real
                await pilot.press("2")
                await pilot.pause(0.3)
                await pilot.press("s")
                await pilot.pause(0.3)
                check("sort cycles", app.sort, "newest")
                import inbox
                seen = []
                real_inbox = (inbox.accept, inbox.dismiss, inbox.load_suggestions)
                inbox.accept = lambda s: (seen.append(("accept", s["url"], s["suggested"])) or (True, "ok"))
                inbox.dismiss = lambda s: (seen.append(("dismiss", s["id"])) or (True, "ok"))
                inbox.load_suggestions = lambda: [sug]
                try:
                    await pilot.press("4")
                    await pilot.pause(0.3)
                    check("inbox tab", (app.query_one("TabbedContent").active, app.query_one("#t-inbox", DataTable).row_count), ("inbox", 1))
                    check("inbox preview", "REJECTED?" in str(app.query_one("#preview").render()), True)
                    await pilot.press("y")
                    await pilot.pause(0.6)
                    check("accept applies the suggestion", seen[:1], [("accept", "https://a/1", "rejected")])
                    check("accepted status shows locally", app.data["jobs"]["https://a/1"]["status"], "rejected")
                    await pilot.press("n")
                    await pilot.pause(0.6)
                    check("dismiss", seen[1:], [("dismiss", "me:<1@x>")])
                finally:
                    inbox.accept, inbox.dismiss, inbox.load_suggestions = real_inbox
        asyncio.run(drive())
    except ImportError:
        print("(Textual not installed: skipped the headless app run)")
    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        print("\n".join(fails))
        return 1
    print("SELFTEST PASSED (all %d checks)" % n[0])
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return _selftest()
    return run()


if __name__ == "__main__":
    sys.exit(main())
