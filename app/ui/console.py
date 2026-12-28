"""The NiceGUI test console (PRD F7, ADR-0002) — pure Python, no hand-written HTML/JS/CSS files.

Layout follows `fde_w01_api_nicegui_console_mockup.png`: six panels on the left, one RESPONSES log
on the right. Every button is a real HTTP call to this same API through `ApiClient`, so the log
shows the true status code and headers (x-cache, ratelimit-*, idempotent-replayed, ...).

State rules: the JWT lives in `app.storage.user` (server-side, per browser session) and never in
page JavaScript. All decisions (source pills, summaries, failure hints) live in `model.py`.
"""

import asyncio
import hashlib
import uuid
from datetime import datetime
from typing import Any

import httpx
from fastapi import FastAPI
from nicegui import app as ng_app
from nicegui import ui

from app.config import Settings
from app.samples import SAMPLE_INVOICE_TEXT
from app.ui.api_client import ApiClient, ApiResult
from app.ui.model import (
    ChatStats,
    LogEntry,
    burst_summary,
    conversation_label,
    describe_source,
    explain_failure,
    group_entries,
    short_path,
    summarize_admin,
    summarize_extract,
)

USERS = ["alice", "viewer", "admin"]
METHODS = ["json_schema", "json_mode", "tool_call"]
MAX_BURST = 200

# Colours (dark theme, from the mockup)
BG, PANEL, BORDER = "#181818", "#1f1f1f", "#3a3a3a"
MUTED, TEXT = "#9a9a9a", "#e6e6e6"
STATUS_COLOR = {2: "#4ade80", 4: "#f87171", 5: "#f87171"}
PILL = {  # kind -> (text colour, background)
    "no_llm": ("#a3a3a3", "#333333"),
    "rejected": ("#f87171", "#4a2323"),
    "cache_hit": ("#60a5fa", "#1e3350"),
    "miss": ("#fbbf24", "#43331a"),
    "no_cache": ("#fbbf24", "#43331a"),
    "stream": ("#fbbf24", "#43331a"),
    "replay": ("#4ade80", "#1f3a26"),
    "error": ("#f87171", "#4a2323"),
}
INPUT_PROPS = "dense outlined dark rounded"
BUTTON_PROPS = "outline no-caps rounded color=grey-7 text-color=white"


def mount_console(app: FastAPI, settings: Settings) -> None:
    """Register the page and attach NiceGUI to `app`. Call AFTER the API routers are included:
    NiceGUI is mounted at `/`, so API routes must win the match first."""
    secret = hashlib.sha256(f"console:{settings.jwt_secret}".encode()).hexdigest()
    base_url = settings.api_base_url

    @ui.page("/")
    async def index() -> None:  # pragma: no cover - exercised by the NiceGUI user test
        async with httpx.AsyncClient(base_url=base_url, timeout=60) as http:
            console = Console(ApiClient(http), ng_app.storage.user)
            console.build()
            await ui.context.client.disconnected()

    ui.run_with(app, storage_secret=secret, title="LLM API Gateway — console", dark=True)


class Console:
    """One instance per browser tab: owns the widgets and the in-memory response log."""

    def __init__(self, api: ApiClient, storage: Any) -> None:
        self.api = api
        self.storage = storage  # app.storage.user: token, username, scope
        self.entries: list[LogEntry] = []
        self.expanded: set[int] = set()
        self.stats = ChatStats()
        self.conversations: dict[str, str] = {}  # id -> label
        self.stream_task: asyncio.Task[None] | None = None
        self.history = ""  # saved transcript of the selected conversation
        self.base = ""  # transcript + the turn being sent (live text is appended to it)

    # ------------------------------------------------------------------ plumbing

    @property
    def token(self) -> str | None:
        return self.storage.get("token")

    @property
    def username(self) -> str | None:
        return self.storage.get("username")

    async def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        log: bool = True,
    ) -> ApiResult:
        """Call the API and append the outcome to the log."""
        result = await self.api.call(
            method, path, token=self.token, json_body=json_body, headers=headers
        )
        if log:
            self.add_entry(result)
        return result

    def add_entry(self, result: ApiResult, *, source_headers: dict[str, str] | None = None) -> None:
        headers = source_headers or result.headers
        self.entries.append(
            LogEntry(
                time=datetime.now(),
                request=f"{result.method} {short_path(result.path)}",
                status=result.status,
                source=describe_source(result.status, headers),
                ms=result.elapsed_ms,
                headers=result.headers,
                body=result.body,
            )
        )
        self.log_view.refresh()

    def hint(self, label: ui.label, result: ApiResult, ok_text: str = "") -> bool:
        """Show a failure explanation (or `ok_text`) under a panel. True when it worked."""
        message = explain_failure(result.status, result.body, result.headers, self.username)
        label.set_text(message or ok_text)
        label.style(f"color: {'#f87171' if message else MUTED}")
        return message is None

    # ------------------------------------------------------------------ page

    def build(self) -> None:
        ui.query("body").style(f"background:{BG}; color:{TEXT}")
        with ui.row().classes("w-full no-wrap items-start gap-4 p-4"):
            with ui.column().classes("gap-3").style("width: 500px; flex: 0 0 500px"):
                self.login_panel()
                self.chat_panel()
                self.conversation_panel()
                self.extract_panel()
                self.burst_panel()
                self.admin_panel()
            self.responses_panel()

    @staticmethod
    def card(title: str, subtitle: str = "") -> ui.column:
        box = (
            ui.column()
            .classes("w-full gap-2 p-4")
            .style(f"background:{PANEL}; border:1px solid {BORDER}; border-radius:16px")
        )
        with box, ui.row().classes("items-baseline gap-2"):
            ui.label(title).style(f"color:{MUTED}; letter-spacing:.06em; font-size:14px")
            if subtitle:
                ui.label(subtitle).style(f"color:{MUTED}; font-size:14px")
        return box

    # ------------------------------------------------------------------ 1 · login

    def login_panel(self) -> None:
        with self.card("1 · LOGIN"):
            with ui.row().classes("items-center gap-2"):
                self.user_select = ui.select(USERS, value="admin").props(INPUT_PROPS)
                self.password = (
                    ui.input(password=True, password_toggle_button=False, value="change-me")
                    .props(INPUT_PROPS)
                    .classes("w-32")
                )
                ui.button("Login", on_click=self.do_login).props(BUTTON_PROPS)
            self.login_status = ui.label("not logged in").style(f"color:{MUTED}")

    async def do_login(self) -> None:
        result = await self.request(
            "POST",
            "/auth/token",
            json_body={"username": self.user_select.value, "password": self.password.value},
            log=False,
        )
        self.add_entry(result)
        if result.status == 200 and isinstance(result.body, dict):
            self.storage["token"] = result.body["access_token"]
            self.storage["username"] = self.user_select.value
            self.login_status.set_text(f"✓ {self.user_select.value}: {result.body['scope']}")
            self.login_status.style("color:#4ade80")
            # A conversation belongs to ONE user: never carry the previous user's selection over
            # (the API would answer 404, by design, to avoid confirming it exists).
            self.conversation_select.set_value(None)
            self.reply_area.set_text("")
            await self.refresh_conversations()
        else:
            self.storage.pop("token", None)
            self.storage.pop("username", None)
            self.login_status.set_text("✗ login failed — check the password")
            self.login_status.style("color:#f87171")

    # ------------------------------------------------------------------ 2 · chat

    def chat_panel(self) -> None:
        with self.card("2 · CHAT", "stateless, cacheable"):
            self.prompt = (
                ui.textarea(value="What is a token bucket? One sentence.")
                .props(INPUT_PROPS)
                .classes("w-full")
            )
            with ui.row().classes("items-center gap-2"):
                ui.label("temp")
                self.temperature = (
                    ui.number(value=0, min=0, max=2, step=0.1).props(INPUT_PROPS).classes("w-20")
                )
                ui.button("Send", on_click=lambda: self.send_chat(1)).props(BUTTON_PROPS)
                ui.button("Send ×3", on_click=lambda: self.send_chat(3)).props(BUTTON_PROPS)
                ui.button("clear", on_click=self.clear_chat).props(BUTTON_PROPS)
            self.chat_stats = ui.label(self.stats.summary()).style(f"color:{MUTED}")
            self.chat_hint = ui.label("").style("font-size:13px")

    async def send_chat(self, times: int) -> None:
        body = {"prompt": self.prompt.value, "temperature": float(self.temperature.value or 0)}
        for _ in range(times):
            result = await self.request("POST", "/chat", json_body=body)
            self.stats.record(result.status, describe_source(result.status, result.headers))
            self.chat_stats.set_text(self.stats.summary())
            if not self.hint(self.chat_hint, result):
                break
        if result.status == 200 and isinstance(result.body, dict):
            self.chat_hint.set_text(f"→ {result.body['text']}")
            self.chat_hint.style(f"color:{MUTED}")

    def clear_chat(self) -> None:
        self.stats = ChatStats()
        self.chat_stats.set_text(self.stats.summary())
        self.chat_hint.set_text("")

    # ------------------------------------------------------------------ 3 · conversation

    def conversation_panel(self) -> None:
        with self.card("3 · CONVERSATION"):
            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                self.conversation_select = (
                    ui.select({}, label="select a conversation", with_input=False)
                    .props(INPUT_PROPS)
                    .classes("grow")
                    .on_value_change(self.load_history)
                )
                ui.button("Reload", on_click=self.load_history).props(BUTTON_PROPS)
            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                self.new_title = (
                    ui.input(placeholder="title for a new conversation (optional)")
                    .props(INPUT_PROPS)
                    .classes("grow")
                )
                ui.button("New conversation", on_click=self.new_conversation).props(BUTTON_PROPS)
            self.message_input = (
                ui.textarea(value="Explain BLDC motors in two sentences.")
                .props(INPUT_PROPS)
                .classes("w-full")
            )
            self.reply_area = (
                ui.label("")
                .classes("w-full")
                .style(
                    f"min-height:60px; white-space:pre-wrap; border:1px solid {BORDER};"
                    "border-radius:8px; padding:8px"
                )
            )
            with ui.row().classes("items-center gap-2"):
                self.stream_box = ui.checkbox("stream", value=True)
                ui.button("Send", on_click=self.send_message).props(BUTTON_PROPS)
                ui.button("Stop", on_click=self.stop_stream).props(
                    "outline no-caps rounded color=red-5 text-color=red-4"
                )
            self.conversation_hint = ui.label("").style("font-size:13px")

    async def refresh_conversations(self) -> None:
        result = await self.request("GET", "/conversations", log=False)
        if result.status == 200 and isinstance(result.body, dict):
            self.conversations = {c["id"]: conversation_label(c) for c in result.body["items"]}
            self.conversation_select.set_options(self.conversations)

    async def new_conversation(self) -> None:
        """Create an empty conversation for the logged-in user and select it."""
        title = (self.new_title.value or "").strip() or None
        result = await self.request("POST", "/conversations", json_body={"title": title})
        if not self.hint(self.conversation_hint, result) or not isinstance(result.body, dict):
            return
        await self.refresh_conversations()
        self.new_title.set_value("")
        self.conversation_select.set_value(result.body["id"])  # -> load_history (empty)

    async def load_history(self) -> None:
        """Show the saved transcript of the selected conversation (oldest first)."""
        self.history = ""
        if not self.conversation_select.value:
            self.reply_area.set_text("")
            return
        result = await self.request(
            "GET", f"/conversations/{self.conversation_select.value}/messages", log=False
        )
        if self.hint(self.conversation_hint, result) and isinstance(result.body, dict):
            lines = []
            for m in result.body["items"]:
                suffix = " [stopped]" if m["status"] == "cancelled" else ""
                lines.append(f"{m['role']}: {m['content']}{suffix}")
            self.history = "\n".join(lines)
            self.reply_area.set_text(self.history or "(empty conversation — say something)")

    async def send_message(self) -> None:
        conversation_id = self.conversation_select.value
        if not conversation_id:
            self.conversation_hint.set_text("Create or select a conversation first.")
            self.conversation_hint.style("color:#f87171")
            return
        content = self.message_input.value
        path = f"/conversations/{conversation_id}/messages"
        temperature = float(self.temperature.value or 0)
        self.conversation_hint.set_text("")
        # Show the conversation so far, then this turn as it happens.
        self.base = f"{self.history}\nuser: {content}\nassistant: ".lstrip("\n")
        self.reply_area.set_text(self.base)
        if self.stream_box.value:
            await self.stop_stream()
            self.stream_task = asyncio.create_task(self.run_stream(path, content, temperature))
            return
        body = {"content": content, "temperature": temperature}
        result = await self.request("POST", path, json_body=body)
        if self.hint(self.conversation_hint, result) and isinstance(result.body, dict):
            self.reply_area.set_text(self.base + result.body["text"])
            await self.load_history()
        else:
            self.reply_area.set_text(self.history)

    async def run_stream(self, path: str, content: str, temperature: float) -> None:
        """Show tokens as they arrive. Cancelling this task closes the connection, and that IS
        the Stop button: the server notices the disconnect and keeps the partial reply."""
        body = {"content": content, "temperature": temperature, "stream": True}
        text, status, headers, started = "", 0, {}, asyncio.get_running_loop().time()
        stopped = False
        try:
            async with self.api.stream("POST", path, token=self.token, json_body=body) as handle:
                status, headers = handle.status, handle.headers
                if not handle.is_event_stream:  # rejected before streaming began (401/403/404/429)
                    error_body = await handle.json_body()
                    self.hint(
                        self.conversation_hint,
                        ApiResult("POST", path, status, headers, error_body, handle.elapsed_ms),
                    )
                    self.entries.append(
                        self._stream_entry(path, status, headers, handle.elapsed_ms)
                    )
                    return
                async for event, data in handle.events():
                    if event == "delta":
                        text += data["text"]
                        self.reply_area.set_text(self.base + text)
                    elif event == "error":
                        self.conversation_hint.set_text(f"stream error: {data.get('error')}")
                        self.conversation_hint.style("color:#f87171")
        except asyncio.CancelledError:
            stopped = True
        except httpx.HTTPError as exc:
            self.conversation_hint.set_text(f"connection lost: {exc}")
        finally:
            elapsed = int((asyncio.get_running_loop().time() - started) * 1000)
            if status:
                self.entries.append(self._stream_entry(path, status, headers, elapsed))
                self.log_view.refresh()
        if status == 200:  # the server saved the turn (complete or "[stopped]"): show the truth
            await self.load_history()
        elif stopped:
            self.reply_area.set_text(self.history)

    def _stream_entry(self, path: str, status: int, headers: dict[str, str], ms: int) -> LogEntry:
        return LogEntry(
            time=datetime.now(),
            request=f"POST {short_path(path)}",
            status=status,
            source=describe_source(status, headers),
            ms=ms,
            headers=headers,
        )

    async def stop_stream(self) -> None:
        task = self.stream_task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    # ------------------------------------------------------------------ 4 · extract

    def extract_panel(self) -> None:
        with self.card("4 · EXTRACT"):
            self.extract_text = (
                ui.textarea(value=SAMPLE_INVOICE_TEXT)
                .props(INPUT_PROPS)
                .classes("w-full")
                .style("font-family: monospace; font-size: 12px")
            )
            with ui.row().classes("items-center gap-2"):
                self.method_select = ui.select(METHODS, value="json_schema").props(INPUT_PROPS)
                self.idem_key = (
                    ui.input(value=uuid.uuid4().hex[:8]).props(INPUT_PROPS).classes("w-32")
                )
                ui.button("new key", on_click=self.new_key).props(BUTTON_PROPS)
                ui.button("Send", on_click=self.send_extract).props(BUTTON_PROPS)
            with ui.row().classes("items-center gap-2"):
                self.extract_chip = ui.label("").style(
                    "padding:0 8px; border-radius:6px; display:none"
                )
                self.extract_summary = ui.label("").style(f"color:{MUTED}")

    def new_key(self) -> None:
        self.idem_key.set_value(uuid.uuid4().hex[:8])

    async def send_extract(self) -> None:
        headers = {"Idempotency-Key": self.idem_key.value} if self.idem_key.value else None
        result = await self.request(
            "POST",
            "/extract",
            json_body={"text": self.extract_text.value, "method": self.method_select.value},
            headers=headers,
        )
        self.extract_chip.style("display:none")
        if not self.hint(self.extract_summary, result) or not isinstance(result.body, dict):
            return
        valid, summary = summarize_extract(
            result.body, result.headers.get("idempotent-replayed") == "true"
        )
        self.extract_chip.set_text("valid" if valid else "invalid")
        colour, background = ("#4ade80", "#1f3a26") if valid else ("#f87171", "#4a2323")
        self.extract_chip.style(f"display:inline-block; color:{colour}; background:{background}")
        self.extract_summary.set_text(summary)

    # ------------------------------------------------------------------ 5 · burst

    def burst_panel(self) -> None:
        with self.card("5 · RATE LIMIT BURST"):
            with ui.row().classes("items-center gap-2"):
                self.burst_count = (
                    ui.number(value=25, min=1, max=MAX_BURST, precision=0)
                    .props(INPUT_PROPS)
                    .classes("w-20")
                )
                ui.label("requests")
                ui.button("Fire", on_click=self.fire_burst).props(BUTTON_PROPS)
            self.burst_text = ui.label("").style(f"color:{MUTED}")

    async def fire_burst(self) -> None:
        """N identical temperature-0 chats: one LLM call, the rest cache hits, then 429s."""
        count = max(1, min(int(self.burst_count.value or 1), MAX_BURST))
        body = {"prompt": self.prompt.value, "temperature": 0}
        start = len(self.entries)
        self.burst_text.set_text(f"firing {count}…")
        for _ in range(count):
            await self.request("POST", "/chat", json_body=body)
        self.burst_text.set_text(burst_summary(self.entries[start:]))

    # ------------------------------------------------------------------ 6 · admin

    def admin_panel(self) -> None:
        with self.card("6 · ADMIN"):
            ui.button("GET /admin/usage", on_click=self.get_usage).props(BUTTON_PROPS)
            self.admin_text = ui.label("").style(f"color:{MUTED}")

    async def get_usage(self) -> None:
        result = await self.request("GET", "/admin/usage")
        if self.hint(self.admin_text, result) and isinstance(result.body, dict):
            self.admin_text.set_text(summarize_admin(result.body))

    # ------------------------------------------------------------------ responses log

    def responses_panel(self) -> None:
        box = (
            ui.column()
            .classes("grow gap-2 p-4")
            .style(
                f"background:{PANEL}; border:1px solid {BORDER};border-radius:16px; min-height:90vh"
            )
        )
        with box:
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("RESPONSES").style(f"color:{MUTED}; letter-spacing:.06em")
                ui.button("clear", on_click=self.clear_log).props(BUTTON_PROPS)
            self.log_view()
            ui.label(
                "Click a row to see all headers: x-cache, ratelimit-limit / remaining, "
                "idempotent-replayed, retry-after, x-request-id"
            ).style(f"color:{MUTED}; font-size:14px")

    def clear_log(self) -> None:
        self.entries.clear()
        self.expanded.clear()
        self.log_view.refresh()

    def toggle(self, index: int) -> None:
        self.expanded ^= {index}
        self.log_view.refresh()

    @ui.refreshable_method
    def log_view(self) -> None:
        columns = "grid-template-columns: 90px 1fr 56px 130px 64px"
        with ui.column().classes("w-full gap-0"):
            with (
                ui.element("div")
                .classes("w-full")
                .style(
                    f"display:grid; {columns}; color:{MUTED}; padding:6px 4px;"
                    f"border-bottom:1px solid {BORDER}"
                )
            ):
                for heading in ("time", "request", "st", "source", "ms"):
                    ui.label(heading)
            rows = group_entries(self.entries)
            for index, entry in enumerate(reversed(rows)):  # newest first, like the mockup
                self.render_row(index, entry, columns)

    def render_row(self, index: int, entry: LogEntry, columns: str) -> None:
        text_colour, background = PILL[entry.source.kind]
        status_colour = STATUS_COLOR.get(entry.status // 100, TEXT)
        row = (
            ui.element("div")
            .classes("w-full cursor-pointer")
            .style(
                f"display:grid; {columns}; align-items:center; padding:7px 4px;"
                f"border-bottom:1px solid {BORDER}"
            )
        )
        row.on("click", lambda _=None, i=index: self.toggle(i))
        with row:
            ui.label(entry.time.strftime("%H:%M:%S")).style("font-family:monospace")
            ui.label(entry.label).style("font-family:monospace; font-weight:600")
            ui.label(str(entry.status)).style(f"color:{status_colour}")
            ui.label(entry.source.label).style(
                f"color:{text_colour}; background:{background}; border-radius:8px;"
                "padding:0 10px; justify-self:start"
            )
            ui.label(str(entry.ms))
        if index in self.expanded:
            with ui.element("div").classes("w-full").style("padding:6px 12px; font-size:13px"):
                for name, value in sorted(entry.headers.items()):
                    ui.label(f"{name}: {value}").style(f"color:{MUTED}; font-family:monospace")
