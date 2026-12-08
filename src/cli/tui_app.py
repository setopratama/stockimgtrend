"""btop-style fullscreen TUI for stockimgtrend (Textual).

The screen answers two questions first: will this theme sell (¹ vonis tema)
and where is the market heading (² tren pasar). Everything else is secondary.

Keys:
  a  Auto Discovery          k  Ketik keyword        g  Generate Nanobanana
  h  Riwayat SQLite          y  Salin 50 tag         p  Salin master prompt
  l  Tampilkan/sembunyikan log                       c  Clear log      q  Keluar
"""

import json
import os
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from rich.markup import escape
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import DataTable, Footer, Input, Label, RichLog, Sparkline, Static

from src.agents.synthesis_agent import TranslationError
from src.pipelines.trend_pipeline import TrendPipeline
from src.utils.db import list_recent_researches, update_buyer_panel
from src.utils.scoring import theme_verdict

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
VERDICT_STYLE = {
    "LAYAK": ("#22c55e", "✔"),
    "PERTIMBANGKAN": ("#eab308", "◆"),
    "HINDARI": ("#ef4444", "✖"),
}
STAGE_LABEL = {
    "GTRENDS": "Google Trends", "TAVILY": "Tavily market intel", "ADOBESTOCK": "Adobe Stock supply",
    "PLATFORM_TRENDS": "Shutterstock/Pinterest", "SYNTHESIS": "Creative brief",
    "REASONING_AUDIT": "Audit DeepSeek", "BUYER_PANEL": "Buyer panel 10 persona",
    "EXPORT": "Export laporan", "DATABASE": "Simpan SQLite", "GTRENDS_SCAN": "Scan tren live",
    "ART_DIRECTOR_CONCEPT": "Art Director memilih tema", "DISCOVERY_EVAL": "Evaluasi kandidat",
    "NANOBANANA_START": "Nanobanana prompt", "ART_DIRECTOR_AUDIT": "Audit Art Director",
}


def meter(value: Optional[float], width: int = 20) -> str:
    """btop-style meter: filled cells coloured by threshold, empty cells dim."""
    if value is None:
        return f"[#334155]{'■' * width}[/] [dim]n/a[/]"
    v = max(0.0, min(100.0, float(value)))
    filled = round(v / 100 * width)
    color = "#22c55e" if v >= 65 else "#eab308" if v >= 45 else "#ef4444"
    return f"[{color}]{'■' * filled}[/][#1e293b]{'■' * (width - filled)}[/] [bold]{v:.0f}[/]"


def short_growth(gt: Dict[str, Any]) -> str:
    growth = str(gt.get("growth_percentage", ""))
    if gt.get("data_quality") != "normalized_index" or growth.startswith("UNVERIFIED") or not growth:
        return "n/a"
    return growth.split()[0]


def compact_count(n: int) -> str:
    return f"{n / 1_000_000:.1f}M" if n >= 1_000_000 else f"{n / 1000:.0f}k" if n >= 1000 else str(n)


def result_from_record(record: Dict[str, Any]) -> Dict[str, Any]:
    """Rebuild a pipeline result from a SQLite history row."""
    try:
        result = json.loads(record.get("raw_json") or "{}")
    except json.JSONDecodeError:
        result = {}
    result.setdefault("topic", record.get("keyword", "—"))
    result.setdefault("scoring", {"total_score": record.get("total_score", 0)})
    result["db_id"] = record.get("id")
    if not result.get("nanobanana_master") and record.get("nanobanana_prompt"):
        try:
            result["nanobanana_master"] = json.loads(record["nanobanana_prompt"])
        except json.JSONDecodeError:
            pass
    return result


# --- MODAL: KEYWORD INPUT ---
class KeywordModal(ModalScreen[Optional[str]]):
    BINDINGS = [Binding("escape", "dismiss_modal", "Batal", priority=True)]

    DEFAULT_CSS = """
    KeywordModal { align: center middle; background: rgba(0, 0, 0, 0.7); }
    #modal-container {
        width: 70; height: auto; padding: 1 2;
        border: round #38bdf8; border-title-color: #38bdf8; border-title-style: bold;
        background: #0b1118;
    }
    #keyword-input { background: #111a24; border: tall #1e293b; margin-bottom: 1; }
    #modal-footer { text-align: center; color: #64748b; }
    """

    def compose(self) -> ComposeResult:
        with Container(id="modal-container") as box:
            box.border_title = "keyword target"
            yield Input(placeholder="misal: cozy christmas dinner table, solar farm drone", id="keyword-input")
            yield Static("[bold #38bdf8]enter[/] mulai riset   [bold #ef4444]esc[/] batal", id="modal-footer")

    def on_mount(self) -> None:
        self.query_one("#keyword-input", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip() or None)

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)


# --- MODAL: SQLITE HISTORY ---
class HistoryModal(ModalScreen[Optional[Dict[str, Any]]]):
    BINDINGS = [
        Binding("escape", "dismiss_modal", "Tutup", priority=True),
        Binding("q", "dismiss_modal", "Tutup", priority=True),
        Binding("enter", "select_record", "Buyer review", priority=True),
    ]

    DEFAULT_CSS = """
    HistoryModal { align: center middle; background: rgba(0, 0, 0, 0.75); }
    #history-box {
        width: 90%; height: 82%; padding: 0 1;
        border: round #a78bfa; border-title-color: #a78bfa; border-title-style: bold;
        border-subtitle-color: #64748b; background: #0b1118;
    }
    #history-table { height: 1fr; }
    """

    def compose(self) -> ComposeResult:
        with Container(id="history-box") as box:
            box.border_title = "riwayat riset · data/stockimgtrend.db"
            box.border_subtitle = "↑↓ pilih · enter buyer review ulang · esc tutup"
            yield DataTable(id="history-table")

    def on_mount(self) -> None:
        table = self.query_one("#history-table", DataTable)
        table.cursor_type = "row"
        table.add_columns("ID", "Keyword", "Skor", "Vonis", "Aset", "Prompt", "Waktu")
        self.records = list_recent_researches(limit=50)
        for r in self.records:
            label = theme_verdict(result_from_record(r))["label"]
            color = VERDICT_STYLE[label][0]
            table.add_row(
                str(r.get("id", "")),
                escape(str(r.get("keyword", ""))),
                f"{r.get('total_score', 0) or 0:.1f}",
                f"[{color}]{label}[/]",
                f"{r.get('indexed_assets', 0) or 0:,}",
                "✔" if r.get("nanobanana_prompt") else "—",
                str(r.get("created_at", ""))[:16],
            )
        table.focus()

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)

    def action_select_record(self) -> None:
        table = self.query_one("#history-table", DataTable)
        if 0 <= table.cursor_row < len(self.records):
            self.dismiss(self.records[table.cursor_row])


# --- MAIN APP ---
class StockImgTrendApp(App):
    TITLE = "stockimgtrend"

    BINDINGS = [
        Binding("a", "auto_discovery", "Auto", priority=True),
        Binding("k", "input_keyword", "Keyword", priority=True),
        Binding("g", "generate_nanobanana", "Nanobanana", priority=True),
        Binding("h", "show_history", "Riwayat", priority=True),
        Binding("y", "copy_tags", "Salin tag"),
        Binding("p", "copy_prompt", "Salin prompt"),
        Binding("l", "toggle_log", "Log"),
        Binding("c", "clear_log", "Clear log", show=False),
        Binding("q", "quit", "Keluar", priority=True),
        Binding("ctrl+c", "quit", "Quit", show=False, priority=True),
    ]

    CSS = """
    Screen { background: #07090d; color: #cbd5e1; }
    .box {
        border: round #334155; background: #07090d; padding: 0 1;
        border-title-style: bold; border-subtitle-color: #475569;
    }
    #topbar { height: 1; background: #0f172a; padding: 0 1; }
    #topbar-left { width: 1fr; }
    #topbar-right { width: auto; color: #64748b; }
    #row-top { height: 14; }
    #verdict-box { width: 1fr; border: round #22c55e; border-title-color: #22c55e; }
    #trend-box { width: 1fr; border: round #38bdf8; border-title-color: #38bdf8; }
    #trend-spark { height: 3; margin: 0 0 1 0; }
    #trend-spark > .sparkline--min-color { color: #1e3a5f; }
    #trend-spark > .sparkline--max-color { color: #38bdf8; }
    #row-bottom { height: 1fr; }
    #rank-box { width: 60; border: round #eab308; border-title-color: #eab308; }
    #ranking { height: 1fr; background: #07090d; }
    #prompt-box { width: 1fr; border: round #a78bfa; border-title-color: #a78bfa; }
    #log-box { height: 10; border: round #64748b; border-title-color: #94a3b8; display: none; }
    #log-box.visible { display: block; }
    #activity-log { background: #07090d; }
    DataTable > .datatable--header { background: #0f172a; color: #eab308; text-style: bold; }
    DataTable > .datatable--cursor { background: #1e293b; }
    Footer { background: #0f172a; }
    """

    def __init__(self, pipeline: TrendPipeline, initial_keyword: Optional[str] = None):
        super().__init__()
        self.pipeline = pipeline
        self.initial_keyword = initial_keyword
        self.results: List[Dict[str, Any]] = []
        self.active_result: Optional[Dict[str, Any]] = None
        self.is_busy = False
        self.current_stage = "IDLE"
        self.current_keyword = initial_keyword or "—"
        self.busy_since = 0.0
        self.tick = 0

    def compose(self) -> ComposeResult:
        with Horizontal(id="topbar"):
            yield Static(id="topbar-left")
            yield Static(id="topbar-right")
        with Horizontal(id="row-top"):
            with VerticalScroll(id="verdict-box", classes="box") as box:
                box.border_title = "¹ vonis tema"
                box.border_subtitle = "estimasi, bukan data penjualan"
                yield Static(id="verdict")
            with Container(id="trend-box", classes="box") as box:
                box.border_title = "² tren pasar"
                box.border_subtitle = "google trends 12 bulan"
                yield Static(id="trend-head")
                yield Sparkline([], id="trend-spark")
                yield Static(id="trend-body")
        with Horizontal(id="row-bottom"):
            with Container(id="rank-box", classes="box") as box:
                box.border_title = "³ ranking tema"
                box.border_subtitle = "↑↓ pilih tema"
                yield DataTable(id="ranking")
            with VerticalScroll(id="prompt-box", classes="box") as box:
                box.border_title = "⁴ nanobanana prompt & tag"
                box.border_subtitle = "y salin tag · p salin prompt"
                yield Static(id="prompt")
        with Container(id="log-box", classes="box") as box:
            box.border_title = "⁵ log"
            yield RichLog(id="activity-log", markup=True, wrap=True)
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#ranking", DataTable)
        table.cursor_type = "row"
        table.add_columns("TEMA", "SKOR", "VONIS", "TREN", "SUPPLY")
        self.results = [result_from_record(r) for r in list_recent_researches(limit=20)]
        self._render_ranking()
        if not self.results:
            self._show_result(None)
        self.set_interval(0.15, self._tick)
        self._tick()
        if self.initial_keyword:
            self._start_analysis(self.initial_keyword)

    # --- rendering ---
    def _tick(self) -> None:
        self.tick += 1
        if self.is_busy:
            spin = SPINNER[self.tick % len(SPINNER)]
            elapsed = int(time.time() - self.busy_since)
            stage = STAGE_LABEL.get(self.current_stage, self.current_stage.replace("_", " ").lower())
            left = (
                f"[bold #38bdf8]stockimgtrend[/]  [#eab308]{spin} RISET[/] "
                f"[bold]{escape(self.current_keyword)}[/]  [#64748b]▸[/] {escape(stage)}  "
                f"[#64748b]{elapsed // 60:02d}:{elapsed % 60:02d}[/]"
            )
        else:
            left = (
                f"[bold #38bdf8]stockimgtrend[/]  [#22c55e]● siap[/]  "
                f"[#64748b]{len(self.results)} tema tersimpan[/]"
            )
        self.query_one("#topbar-left", Static).update(left)
        self.query_one("#topbar-right", Static).update(datetime.now().strftime("%H:%M:%S"))

    def _render_ranking(self, select: Optional[Dict[str, Any]] = None) -> None:
        self.results.sort(key=lambda r: float(r.get("scoring", {}).get("total_score", 0) or 0), reverse=True)
        table = self.query_one("#ranking", DataTable)
        table.clear()
        if not self.results:
            table.add_row("[dim]belum ada riset[/]", "—", "—", "—", "—")
            return
        for r in self.results:
            v = theme_verdict(r)
            color = VERDICT_STYLE[v["label"]][0]
            gt = r.get("sources", {}).get("google_trends", {})
            assets = int(r.get("sources", {}).get("adobe_stock_tracker", {}).get("total_results", 0) or 0)
            table.add_row(
                escape(str(r.get("topic", "—"))[:20]),
                f"[{color}]{v['score']:.0f}[/]",
                f"[{color}]{v['label'][:7]}[/]",
                short_growth(gt),
                compact_count(assets),
            )
        rows = [i for i, r in enumerate(self.results) if r is select]
        if rows:
            table.move_cursor(row=rows[0])

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id == "ranking" and 0 <= event.cursor_row < len(self.results):
            self._show_result(self.results[event.cursor_row])

    def _show_result(self, result: Optional[Dict[str, Any]]) -> None:
        self.active_result = result
        verdict = self.query_one("#verdict", Static)
        head = self.query_one("#trend-head", Static)
        spark = self.query_one("#trend-spark", Sparkline)
        body = self.query_one("#trend-body", Static)
        if not result:
            verdict.update("[dim]Belum ada tema.\n\nTekan [/][bold]a[/][dim] untuk Auto Discovery atau [/][bold]k[/][dim] untuk riset keyword.[/]")
            head.update("[dim]Grafik minat 12 bulan muncul setelah riset.[/]")
            spark.data = []
            spark.display = False
            body.update("")
            self._show_prompt(None)
            return

        v = theme_verdict(result)
        color, icon = VERDICT_STYLE[v["label"]]
        panel = (
            f"[#22c55e]BUY {v['buy_now']}[/] · [#eab308]CONSIDER {v['consider']}[/] · [#ef4444]PASS {v['pass']}[/]"
            if v["panel_available"] else "[dim]buyer panel belum tersedia[/]"
        )
        lines = [
            f"[bold {color}]{icon} {v['label']}[/]  [bold]{escape(str(result.get('topic', '')))}[/]",
            f"[#64748b]Skor     [/] {meter(v['score'])}",
            f"[#64748b]Demand   [/] {meter(v['demand'])}",
            f"[#64748b]Niat beli[/] {meter(v['intent'])}",
            f"[#64748b]Panel    [/] {panel}",
        ]
        if v["strongest_segments"]:
            lines.append(f"[#22c55e]✔[/] {escape(', '.join(v['strongest_segments'][:3]))}")
        if v["risks"]:
            lines.append(f"[#ef4444]✖[/] {escape('; '.join(v['risks'][:2]))}")
        if v["make"]:
            lines.append(f"[#38bdf8]→[/] {escape(v['make'])}")
        verdict.update("\n".join(lines))

        gt = result.get("sources", {}).get("google_trends", {})
        stock = result.get("sources", {}).get("adobe_stock_tracker", {})
        growth = short_growth(gt)
        g_color = "#22c55e" if growth.startswith("+") else "#ef4444" if growth.startswith("-") else "#64748b"
        series = gt.get("series") or []
        head.update(
            f"[#64748b]Indeks[/] [bold]{gt.get('trend_score', 0):.0f}[/]/100   "
            f"[#64748b]Momentum 4 mgg[/] [bold {g_color}]{growth}[/]"
            + ("" if series else "\n[dim]grafik 12 bulan tidak ada (riset lama / Google Trends diblokir)[/]")
        )
        spark.data = series
        spark.display = bool(series)
        platform = result.get("sources", {}).get("platform_trends", {}).get("sources", {})
        plat = "  ".join(
            f"{'[#22c55e]●[/]' if p.get('indexed_result_count') else '[#475569]○[/]'} {name}"
            for name, p in (("Shutterstock", platform.get("shutterstock_trends", {})),
                            ("Pinterest", platform.get("pinterest_trends", {})))
        )
        body.update("\n".join([
            f"[#64748b]Puncak   [/] [bold]{gt.get('peak_month') or 'n/a'}[/]   "
            f"[#64748b]upload paling lambat[/] [bold #eab308]{gt.get('upload_by_month') or 'n/a'}[/]",
            f"[#64748b]Naik     [/] {escape(' · '.join(gt.get('rising_queries', [])[:3]) or '—')}",
            f"[#64748b]Supply   [/] ~{int(stock.get('total_results', 0) or 0):,} aset · "
            f"{escape(str(stock.get('competition_level', 'n/a')))}",
            f"[#64748b]Platform [/] {plat}",
        ]))
        self._show_prompt(result.get("nanobanana_master"))

    def _show_prompt(self, nano: Optional[Dict[str, Any]]) -> None:
        widget = self.query_one("#prompt", Static)
        if not nano:
            hint = "Tekan [bold]g[/] untuk meracik master prompt tema ini." if self.active_result else ""
            widget.update(f"[dim]Belum ada prompt.[/] {hint}")
            return
        audit = nano.get("art_director_audit", {}) or {}
        audit_line = (
            f"[#a78bfa]Audit AD[/] [bold]{escape(str(audit.get('verdict_status', '—')))}[/] "
            f"({audit.get('art_director_score', '—')}/10) · {escape(str(audit.get('commercial_sales_advice', '')))}\n\n"
            if audit else ""
        )
        widget.update(
            f"[bold #eab308]{escape(str(nano.get('theme_title', '')))}[/]\n"
            f"[dim]{escape(str(nano.get('concept_narrative', '')))}[/]\n\n"
            f"[#a78bfa]Prompt[/]\n{escape(str(nano.get('nanobanana_master_prompt', '')))}\n\n"
            f"[#ef4444]Negative[/] [dim]{escape(str(nano.get('negative_prompt', '')))}[/]\n\n"
            f"[#38bdf8]Judul[/] {escape(str(nano.get('commercial_title', '')))}\n\n"
            f"{audit_line}"
            f"[#22c55e]Tag[/] [dim]{escape(str(nano.get('tags_string', '')))}[/]"
        )

    def log_msg(self, msg: str) -> None:
        self.query_one("#activity-log", RichLog).write(f"[#475569]{datetime.now():%H:%M:%S}[/] {msg}")

    # --- busy state (always changed on the UI thread) ---
    def _begin(self, keyword: str, stage: str) -> bool:
        if self.is_busy:
            self.notify("Tunggu proses aktif selesai.", severity="warning")
            return False
        self.is_busy = True
        self.busy_since = time.time()
        self.current_keyword = keyword
        self.current_stage = stage
        return True

    def _end(self) -> None:
        self.is_busy = False
        self.current_stage = "IDLE"

    def _on_progress(self, stage: str, msg: str, data: Optional[Dict[str, Any]]) -> None:
        if not stage.endswith(("_DONE", "_SAVED", "_EXPORTED")):
            self.current_stage = stage
        if stage == "DISCOVERY_EVAL" and data:
            self.current_keyword = str(data.get("current", self.current_keyword))
        self.log_msg(f"[#38bdf8]{stage}[/] {escape(msg)}")

    def _progress_cb(self):
        return lambda stage, msg, data=None: self.call_from_thread(self._on_progress, stage, msg, data)

    def _add_result(self, result: Dict[str, Any]) -> None:
        db_id = result.get("db_id")
        self.results = [r for r in self.results if r is not result and not (db_id and r.get("db_id") == db_id)]
        self.results.append(result)
        self._render_ranking(select=result)
        self._show_result(result)

    # --- actions ---
    def action_input_keyword(self) -> None:
        if self.is_busy:
            self.notify("Tunggu proses aktif selesai.", severity="warning")
            return
        self.push_screen(KeywordModal(), lambda kw: kw and self._start_analysis(kw))

    def action_auto_discovery(self) -> None:
        if self._begin("auto discovery", "GTRENDS_SCAN"):
            self.log_msg("[bold #eab308]Auto Discovery dimulai[/]")
            self._discovery_worker()

    def action_generate_nanobanana(self) -> None:
        if not self.active_result:
            self.notify("Pilih atau riset tema dulu (a / k).", severity="warning")
            return
        if self._begin(str(self.active_result.get("topic", "")), "NANOBANANA_START"):
            self._nanobanana_worker(self.active_result)

    def action_show_history(self) -> None:
        def handle(record: Optional[Dict[str, Any]]) -> None:
            if record and self._begin(str(record.get("keyword", "")), "BUYER_PANEL"):
                self._buyer_review_worker(record)

        self.push_screen(HistoryModal(), handle)

    def action_copy_tags(self) -> None:
        tags = ((self.active_result or {}).get("nanobanana_master") or {}).get("tags_string", "")
        if not tags:
            tags = ", ".join((self.active_result or {}).get("actionable_brief", {}).get("keywords", []))
        if tags:
            self.copy_to_clipboard(tags)
            self.notify(f"{len(tags.split(','))} tag disalin ke clipboard.")
        else:
            self.notify("Belum ada tag untuk tema ini.", severity="warning")

    def action_copy_prompt(self) -> None:
        prompt = ((self.active_result or {}).get("nanobanana_master") or {}).get("nanobanana_master_prompt", "")
        if prompt:
            self.copy_to_clipboard(prompt)
            self.notify("Master prompt disalin ke clipboard.")
        else:
            self.notify("Belum ada prompt. Tekan g dulu.", severity="warning")

    def action_toggle_log(self) -> None:
        self.query_one("#log-box").toggle_class("visible")

    def action_clear_log(self) -> None:
        self.query_one("#activity-log", RichLog).clear()

    # --- workers: every UI change goes through call_from_thread ---
    def _start_analysis(self, keyword: str) -> None:
        if self._begin(keyword, "GTRENDS"):
            self.log_msg(f"[bold #38bdf8]Riset dimulai:[/] {escape(keyword)}")
            self._analysis_worker(keyword)

    @work(thread=True)
    def _analysis_worker(self, keyword: str) -> None:
        try:
            result = self.pipeline.run(keyword=keyword, on_progress=self._progress_cb(), auto_export=True)
            self.call_from_thread(self._add_result, result)
            self.call_from_thread(self.notify, f"{keyword}: {result.get('theme_verdict', {}).get('label', '—')}")
            # Prompt generation stays in this worker so the busy state covers it.
            result["nanobanana_master"] = self.pipeline.generate_nanobanana_master(result, on_progress=self._progress_cb())
            self.call_from_thread(self._show_result, result)
        except TranslationError as exc:
            self.call_from_thread(self.log_msg, f"[bold #eab308]Terjemahan gagal:[/] {escape(str(exc))}")
            self.call_from_thread(self.notify, "Terjemahan keyword gagal. Submit ulang keyword.", severity="warning")
        except Exception as exc:
            self.call_from_thread(self.log_msg, f"[bold #ef4444]Pipeline error:[/] {escape(str(exc))}")
            self.call_from_thread(self.notify, f"Riset gagal: {exc}", severity="error")
        finally:
            self.call_from_thread(self._end)

    @work(thread=True)
    def _discovery_worker(self) -> None:
        try:
            results = self.pipeline.autonomous_discovery(count=5, on_progress=self._progress_cb())
            for result in reversed(results):
                self.call_from_thread(self._add_result, result)
            if results:
                best = results[0]
                best["nanobanana_master"] = self.pipeline.generate_nanobanana_master(best, on_progress=self._progress_cb())
                self.call_from_thread(self._add_result, best)
        except Exception as exc:
            self.call_from_thread(self.log_msg, f"[bold #ef4444]Discovery error:[/] {escape(str(exc))}")
            self.call_from_thread(self.notify, f"Discovery gagal: {exc}", severity="error")
        finally:
            self.call_from_thread(self._end)

    @work(thread=True)
    def _nanobanana_worker(self, result: Dict[str, Any]) -> None:
        try:
            result["nanobanana_master"] = self.pipeline.generate_nanobanana_master(result, on_progress=self._progress_cb())
            self.call_from_thread(self._show_result, result)
        except Exception as exc:
            self.call_from_thread(self.log_msg, f"[bold #ef4444]Nanobanana error:[/] {escape(str(exc))}")
        finally:
            self.call_from_thread(self._end)

    @work(thread=True)
    def _buyer_review_worker(self, record: Dict[str, Any]) -> None:
        try:
            result = result_from_record(record)
            result["buyer_panel"] = self.pipeline.buyer_panel_agent.evaluate(result)
            result["theme_verdict"] = theme_verdict(result)
            update_buyer_panel(record.get("id"), result["buyer_panel"])
            self.call_from_thread(self._add_result, result)
        except Exception as exc:
            self.call_from_thread(self.log_msg, f"[bold #ef4444]Buyer review error:[/] {escape(str(exc))}")
        finally:
            self.call_from_thread(self._end)


def launch_tui(keyword: Optional[str] = None):
    """Launch the interactive Textual TUI dashboard."""
    pipeline = TrendPipeline(
        tavily_api_key=os.getenv("TAVILY_API_KEY"),
        openrouter_api_key=os.getenv("OPENROUTER_API_KEY"),
        openrouter_model=os.getenv("OPENROUTER_MODEL"),
        reasoning_model=os.getenv("OPENROUTER_REASONING_MODEL"),
        output_dir="docs/reports",
    )
    StockImgTrendApp(pipeline=pipeline, initial_keyword=keyword).run()


if __name__ == "__main__":
    launch_tui()
