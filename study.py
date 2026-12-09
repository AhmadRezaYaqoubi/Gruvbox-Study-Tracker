import sqlite3
from pathlib import Path
from datetime import datetime, date, timedelta
from contextlib import closing

import jdatetime
from textual.containers import Center
from textual.app import App, ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Header, Footer, Static, Input, Button
from rich.text import Text
from rich.table import Table
from rich.console import Group

DB_PATH = Path(__file__).with_name("study_planner.db")

# ---------------- SETTINGS ----------------

DEFAULT_GOAL_MINUTES = 180
POMO_FOCUS_MINUTES = 25
POMO_BREAK_MINUTES = 5


# ---------------- DATABASE ----------------

def connect_db():
    return sqlite3.connect(DB_PATH)


def initialize_database():
    with closing(connect_db()) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS study_sessions_v2 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subject TEXT NOT NULL,
                start_at TEXT NOT NULL,
                end_at TEXT NOT NULL,
                duration_seconds INTEGER NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS active_session_v2 (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                subject TEXT NOT NULL,
                start_at TEXT NOT NULL,
                elapsed_seconds INTEGER DEFAULT 0,
                paused INTEGER DEFAULT 0
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        db.execute("""
            INSERT OR IGNORE INTO app_settings (key, value)
            VALUES ('daily_goal_minutes', ?)
        """, (str(DEFAULT_GOAL_MINUTES),))

        # Exam dates are stored as Gregorian ISO dates.
        db.execute("""
            CREATE TABLE IF NOT EXISTS exams (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subject TEXT NOT NULL,
                exam_date TEXT NOT NULL
            )
        """)
        db.commit()


# ---------------- HELPERS ----------------

def format_duration(seconds):
    seconds = max(0, int(seconds))
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def make_bar(percent, width=24):
    filled = max(0, min(width, int(width * percent / 100)))
    return "[" + "█" * filled + "░" * (width - filled) + f"] {percent:.0f}%"


def convert_exam_date(value):
    """
    Accept YYYY-MM-DD in either calendar:
      - Solar Hijri years 1300-1499
      - Gregorian years 1600-2500
    Return a Gregorian date, or None when invalid.
    """
    try:
        parts = value.strip().split("-")
        if len(parts) != 3:
            return None

        year, month, day = map(int, parts)

        if 1300 <= year <= 1499:
            return jdatetime.date(year, month, day).togregorian()

        if 1600 <= year <= 2500:
            return date(year, month, day)

        return None
    except (ValueError, TypeError):
        return None


def format_solar_hijri(gregorian_date):
    return jdatetime.date.fromgregorian(
        date=gregorian_date
    ).strftime("%Y-%m-%d")


BIG_DIGITS = {
    "0": [" ███ ", "█   █", "█   █", "█   █", " ███ "],
    "1": ["  █  ", " ██  ", "  █  ", "  █  ", " ███ "],
    "2": [" ███ ", "█   █", "   █ ", "  █  ", "█████"],
    "3": ["████ ", "    █", " ███ ", "    █", "████ "],
    "4": ["█  █ ", "█  █ ", "█████", "   █ ", "   █ "],
    "5": ["█████", "█    ", "████ ", "    █", "████ "],
    "6": [" ███ ", "█    ", "████ ", "█   █", " ███ "],
    "7": ["█████", "    █", "   █ ", "  █  ", "  █  "],
    "8": [" ███ ", "█   █", " ███ ", "█   █", " ███ "],
    "9": [" ███ ", "█   █", " ████", "    █", " ███ "],
    ":": ["     ", "  █  ", "     ", "  █  ", "     "],
}


def make_big_timer(value):
    lines = ["", "", "", "", ""]
    for char in value:
        digit = BIG_DIGITS.get(char, BIG_DIGITS["0"])
        for i in range(5):
            lines[i] += digit[i] + "  "
    return "\n".join(lines)


# ---------------- DELETE CONFIRMATION ----------------

class ConfirmDeleteScreen(ModalScreen[bool]):
    CSS = """
    ConfirmDeleteScreen {
        align: center middle;
        background: $background 70%;
    }
    #confirm-box {
        width: 90%;
        max-width: 48;
        height: auto;
        padding: 2;
        border: round #d79921;
        background: #3c3836;
    }
    #confirm-message {
        color: #ebdbb2;
        text-align: center;
        padding: 1;
        height: auto;
    }
    #confirm-box Button {
        width: 100%;
        margin-top: 1;
    }
    """

    def __init__(self, session_id):
        super().__init__()
        self.session_id = session_id

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Static(
                f"Delete study session #{self.session_id}?\nThis action cannot be undone.",
                id="confirm-message"
            )
            yield Button("YES, DELETE", id="yes-delete", variant="error")
            yield Button("CANCEL", id="cancel-delete")

    def on_button_pressed(self, event):
        self.dismiss(event.button.id == "yes-delete")


# ---------------- EXAM DELETE CONFIRMATION ----------------

class ConfirmDeleteExamScreen(ModalScreen[bool]):
    CSS = ConfirmDeleteScreen.CSS

    def __init__(self, exam_id):
        super().__init__()
        self.exam_id = exam_id

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Static(
                f"Delete exam #{self.exam_id}?\nThis action cannot be undone.",
                id="confirm-message"
            )
            yield Button("YES, DELETE", id="yes-delete-exam", variant="error")
            yield Button("CANCEL", id="cancel-delete-exam")

    def on_button_pressed(self, event):
        self.dismiss(event.button.id == "yes-delete-exam")


# ---------------- APPLICATION ----------------

class StudyTracker(App):

    CSS = """
    Screen {
        background: #282828;
        color: #ebdbb2;
    }

    #main {
        padding: 1 2;
        height: 1fr;
        overflow-y: auto;
    }

    #title {
        color: #fabd2f;
        text-style: bold;
        text-align: center;
        padding: 1;
    }

    .section-title {
        color: #d79921;
        text-style: bold;
        margin-top: 2;
        margin-bottom: 1;
    }

    Input {
        background: #3c3836;
        color: #ebdbb2;
        border: round #d79921;
        margin-bottom: 1;
        width: 100%;
    }

    Input:focus {
        border: round #fabd2f;
    }

    Button {
        width: 100%;
        height: 3;
        margin: 0 0 1 0;
        background: #504945;
        color: #ebdbb2;
        border: round #665c54;
    }

    Button:hover {
        background: #665c54;
    }

    #start, #add-exam {
        background: #689d6a;
        color: #282828;
        text-style: bold;
    }

    #pause, #save-goal {
        background: #d79921;
        color: #282828;
        text-style: bold;
    }

    #finish, #delete, #delete-exam {
        background: #cc241d;
        color: #fbf1c7;
        text-style: bold;
    }

    #pomo-start {
        background: #458588;
        color: #fbf1c7;
        border: round #83a598;
        text-style: bold;
    }

    #pomo-stop {
        background: #cc241d;
        color: #fbf1c7;
        border: round #fb4934;
        text-style: bold;
    }

    /* Keep the study controls in normal document flow on narrow/mobile screens. */
    #action-buttons {
        layout: vertical;
        width: 100%;
        height: auto;
        min-height: 11;
        margin: 0 0 1 0;
        padding: 0;
    }

    #action-buttons > Button {
        width: 100%;
        height: 3;
        min-height: 3;
        margin: 0 0 1 0;
    }

    #timer-panel {
        background: #3c3836;
        border: round #d79921;
        padding: 1;
        margin: 1 0 2 0;
        height: auto;
        min-height: 12;
        width: 100%;
    }

    #timer-display {
        color: #fabd2f;
        text-style: bold;
        text-align: center;
        content-align: center middle;
        height: 7;
        width: 100%;
    }

    #timer-status {
        color: #b8bb26;
        text-style: bold;
        text-align: center;
        content-align: center middle;
        height: 3;
        width: 100%;
    }

    #statistics, #weekly, #goal-panel, #exam-list, .history-card {
        color: #ebdbb2;
        border: round #665c54;
        background: #3c3836;
        padding: 1 2;
        height: auto;
        width: 100%;
    }


    #statistics {
        background: #32302f;
        border: round #d79921;
        padding: 2;
        margin: 1 0 2 0;
        height: auto;
        min-height: 18;
        width: 100%;
        color: #ebdbb2;
    }

    #statistics:focus {
        border: round #fabd2f;
    }

    #statistics {
        background: #32302f;
        border: round #d79921;
        padding: 1 2;
        margin: 1 0 2 0;
        height: auto;
        width: 100%;
        color: #ebdbb2;
    }


    #streak-panel {
        width: 100%;
        text-align: center;
        color: #fabd2f;
        text-style: bold;
    }

    #goal-panel {
        background: #32302f;
        border: round #d79921;
        padding: 2;
        margin: 1 0 2 0;
        min-height: 9;
        text-style: bold;
    }

    #weekly {
        background: #32302f;
        border: round #d79921;
        padding: 2;
        margin: 1 0 2 0;
        min-height: 15;
    }

    #exam-list {
        background: #1d2021;
        border: round #d79921;
        padding: 1 2;
        margin: 1 0 2 0;
        min-height: 10;
        color: #ebdbb2;
        width: 100%;
    }

    #exam-help {
        color: #a89984;
        padding: 0 1 1 1;
        height: auto;
    }

    #exam-name, #exam-date, #delete_exam_id {
        border: round #b57614;
    }

    #add-exam {
        background: #8ec07c;
        color: #1d2021;
        border: round #b8bb26;
        text-style: bold;
        height: 3;
        margin-top: 1;
        margin-bottom: 2;
    }

    #delete-exam {
        margin-top: 0;
        height: 3;
        border: round #fb4934;
    }

    #history {
        height: auto;
        width: 100%;
        margin-bottom: 2;
    }

    .history-card {
        margin-bottom: 1;
    }

    .card-subject {
        color: #fabd2f;
        text-style: bold;
        padding-bottom: 1;
    }

    .card-duration {
        color: #b8bb26;
        text-style: bold;
        padding-bottom: 1;
    }

    .card-details {
        color: #d5c4a1;
    }

    .card-id {
        color: #928374;
        text-align: right;
    }

    #status {
        color: #b8bb26;
        padding: 1;
        height: auto;
        width: 100%;
    }

    #goal-input {
        color: #fabd2f;
        padding: 0 1;
    }
    """

    def compose(self) -> ComposeResult:
        yield Header()

        with Vertical(id="main"):
            # yield Static("✦ GRUVBOX STUDY TRACKER ✦", id="title")
            yield Static("Loading streak...", id="streak-panel")

            yield Static("START A STUDY SESSION", classes="section-title")
            yield Input(
                placeholder="What are you studying? (e.g. Mathematics)",
                id="subject"
            )

            with Vertical(id="action-buttons"):
                yield Button("START STUDY", id="start", variant="success")
                yield Button("PAUSE / RESUME", id="pause")
                yield Button("FINISH STUDY", id="finish", variant="warning")

            yield Static("✦ FOCUS TIMER ✦", classes="section-title")
            with Vertical(id="timer-panel"):
                yield Static(make_big_timer("00:00:00"), id="timer-display")
                yield Static("✦ READY TO FOCUS ✦", id="timer-status")

            yield Static("✦ DAILY GOAL ✦", classes="section-title")
            yield Static("Loading goal...", id="goal-panel")
            yield Input(
                placeholder="Daily goal in minutes (e.g. 180)",
                id="goal-input"
            )
            yield Button("SAVE DAILY GOAL", id="save-goal")

            yield Static("✦ POMODORO TIMER ✦", classes="section-title")
            yield Static("25 min focus / 5 min break", id="pomo-status")
            yield Button("START POMODORO", id="pomo-start")
            yield Button("STOP POMODORO", id="pomo-stop")

            yield Static("✦ STUDY STATISTICS ✦", classes="section-title")
            yield Static("Loading statistics...", id="statistics")

            yield Static("✦ WEEKLY STUDY PROGRESS ✦", classes="section-title")
            yield Static("Loading chart...", id="weekly")

            # ---------------- EXAM COUNTDOWN UI ----------------
            yield Static("✦ EXAM COUNTDOWN ✦", classes="section-title")
            yield Input(
                placeholder="Exam name (e.g. Mathematics)",
                id="exam-name"
            )
            yield Input(
                placeholder="Exam date (YYYY-MM-DD, Gregorian or Solar Hijri)",
                id="exam-date"
            )
            yield Static(
                "Enter a future date: 2027-01-15 (Gregorian) or 1405-10-25 (Solar Hijri). Past dates are not accepted.",
                id="exam-help"
            )
            yield Button("ADD EXAM", id="add-exam")
            yield Static("Loading exams...", id="exam-list")
            yield Input(
                placeholder="Enter exam ID to delete",
                id="delete_exam_id"
            )
            yield Button("DELETE SELECTED EXAM", id="delete-exam")

            yield Static("✦ MY STUDY HISTORY ✦", classes="section-title")
            yield Input(
                placeholder="Search by subject or date (YYYY-MM-DD)",
                id="search"
            )
            yield Vertical(id="history")

            yield Input(
                placeholder="Enter session ID to delete",
                id="delete_id"
            )
            yield Button("DELETE SELECTED SESSION", id="delete", variant="error")

            # Status feedback is shown through Textual's native notification system.

        yield Footer()

    def on_mount(self):
        self.history_rows = []
        self.exam_rows = []
        self.pomo_running = False
        self.pomo_phase = "focus"
        self.pomo_end = None
        self.last_exam_update = date.today()

        self.refresh_history()
        self.refresh_exams()
        self.update_all()
        self.set_interval(1, self.timer_tick)

    # ---------------- GENERAL HELPERS ----------------

    def set_status(self, message):
        """Show feedback using Textual's built-in notification/toast system."""
        self.notify(
            message,
            title="Gruvbox Study Tracker",
            severity="information",
            timeout=4
        )

    def get_goal_minutes(self):
        with closing(connect_db()) as db:
            row = db.execute(
                "SELECT value FROM app_settings WHERE key = 'daily_goal_minutes'"
            ).fetchone()
        return max(1, int(row[0])) if row else DEFAULT_GOAL_MINUTES

    def get_active_session(self):
        with closing(connect_db()) as db:
            return db.execute(
                "SELECT * FROM active_session_v2 WHERE id = 1"
            ).fetchone()

    def get_elapsed(self, session):
        if not session:
            return 0
        start_at = session[2]
        elapsed_seconds = int(session[3])
        paused = int(session[4])
        if paused:
            return elapsed_seconds
        start = datetime.fromisoformat(start_at)
        extra = int((datetime.now() - start).total_seconds())
        return max(0, elapsed_seconds + extra)

    def get_today_seconds(self):
        today = date.today().isoformat()
        with closing(connect_db()) as db:
            rows = db.execute("""
                SELECT duration_seconds FROM study_sessions_v2
                WHERE substr(start_at, 1, 10) = ?
            """, (today,)).fetchall()

        total = sum(row[0] for row in rows)
        active = self.get_active_session()
        if active and active[2][:10] == today:
            total += self.get_elapsed(active)
        return total

    def get_study_streak(self):
        with closing(connect_db()) as db:
            rows = db.execute("""
                SELECT DISTINCT substr(start_at, 1, 10)
                FROM study_sessions_v2
            """).fetchall()

        study_days = set()

        for (day_text,) in rows:
            try:
                study_days.add(date.fromisoformat(day_text))
            except (ValueError, TypeError):
                continue

        active = self.get_active_session()

        if active:
            try:
                study_days.add(
                    datetime.fromisoformat(active[2]).date()
                )
            except (ValueError, TypeError):
                pass

        today = date.today()

        current_day = (
            today if today in study_days
            else today - timedelta(days=1)
        )

        streak = 0

        while current_day in study_days:
            streak += 1
            current_day -= timedelta(days=1)

        return streak


    def update_streak(self):
        streak = self.get_study_streak()

        self.query_one("#streak-panel", Static).update(
            f"🔥  CURRENT STREAK: {streak} DAYS  🔥"
        )
    def update_all(self):
        self.update_timer_display()
        self.update_goal()
        self.update_statistics()
        self.update_weekly()
        self.update_streak()

    # ---------------- STUDY TIMER ----------------

    def update_timer_display(self):
        session = self.get_active_session()
        if not session:
            self.query_one("#timer-display", Static).update(
                make_big_timer("00:00:00")
            )
            self.query_one("#timer-status", Static).update("✦ READY TO FOCUS ✦")
            return

        subject = session[1]
        paused = int(session[4])
        elapsed = self.get_elapsed(session)

        self.query_one("#timer-display", Static).update(
            make_big_timer(format_duration(elapsed))
        )
        message = f"Ⅱ PAUSED | {subject}" if paused else f"● FOCUSING ON: {subject}"
        self.query_one("#timer-status", Static).update(message)

    def start_study(self):
        subject = self.query_one("#subject", Input).value.strip()
        if not subject:
            self.set_status("Please enter the subject first.")
            return
        if self.get_active_session():
            self.set_status("A session is already active. Finish it first.")
            return

        now = datetime.now().isoformat(timespec="seconds")
        with closing(connect_db()) as db:
            db.execute("""
                INSERT INTO active_session_v2
                (id, subject, start_at, elapsed_seconds, paused)
                VALUES (1, ?, ?, 0, 0)
            """, (subject, now))
            db.commit()

        self.query_one("#subject", Input).value = ""
        self.update_all()
        self.set_status(f"Started studying {subject}!")

    def pause_resume_study(self):
        session = self.get_active_session()
        if not session:
            self.set_status("There is no active study session.")
            return

        subject = session[1]
        elapsed = self.get_elapsed(session)
        paused = int(session[4])

        with closing(connect_db()) as db:
            if not paused:
                db.execute("""
                    UPDATE active_session_v2
                    SET elapsed_seconds = ?, paused = 1
                    WHERE id = 1
                """, (elapsed,))
                self.set_status("Study timer paused.")
            else:
                new_start = datetime.now().isoformat(timespec="seconds")

                db.execute("""
                    UPDATE active_session_v2
                    SET start_at = ?, paused = 0
                    WHERE id = 1
                """, (new_start,))
                self.set_status(f"Resumed studying {subject}.")
            db.commit()

        self.update_all()

    def finish_study(self):
        session = self.get_active_session()
        if not session:
            self.set_status("There is no active session.")
            return

        subject = session[1]
        start_at = session[2]
        duration = self.get_elapsed(session)
        end_at = datetime.now().isoformat(timespec="seconds")

        with closing(connect_db()) as db:
            db.execute("""
                INSERT INTO study_sessions_v2
                (subject, start_at, end_at, duration_seconds)
                VALUES (?, ?, ?, ?)
            """, (subject, start_at, end_at, duration))
            db.execute("DELETE FROM active_session_v2 WHERE id = 1")
            db.commit()

        self.refresh_history()
        self.update_all()
        self.set_status(
            f"Finished {subject}! Total time: {format_duration(duration)}"
        )

    # ---------------- DAILY GOAL ----------------

    def update_goal(self):
        goal_minutes = self.get_goal_minutes()
        studied = self.get_today_seconds()
        goal_seconds = goal_minutes * 60
        percent = min(100, studied / goal_seconds * 100)
        remaining = max(0, goal_seconds - studied)

        filled = int(32 * percent / 100)

        panel = Text()
        panel.append("✦ DAILY PROGRESS ✦\n\n", style="bold #fabd2f")
        panel.append("Studied: ", style="#ebdbb2")
        panel.append(format_duration(studied), style="bold #fabd2f")
        panel.append(f" / {goal_minutes} minutes\n\n", style="#ebdbb2")
        panel.append("▰" * filled, style="bold #fabd2f")
        panel.append("▱" * (32 - filled), style="#665c54")
        panel.append(f"  {percent:.0f}%\n\n", style="bold #fabd2f")
        panel.append("Remaining: ", style="#ebdbb2")
        panel.append(format_duration(remaining), style="bold #d79921")

        if studied >= goal_seconds:
            panel.append("\n\n✦ DAILY GOAL COMPLETED! ✦", style="bold #b8bb26")
        elif percent >= 50:
            panel.append("\n\n✦ GREAT WORK! KEEP GOING! ✦", style="bold #b8bb26")
        else:
            panel.append("\n\n✦ KEEP GOING! YOU'RE ON TRACK! ✦", style="bold #fabd2f")

        self.query_one("#goal-panel", Static).update(panel)

    def save_goal(self):
        value = self.query_one("#goal-input", Input).value.strip()

        try:
            minutes = int(value)
            if minutes < 1 or minutes > 1440:
                raise ValueError
        except ValueError:
            self.set_status("Enter a goal between 1 and 1440 minutes.")
            return

        with closing(connect_db()) as db:
            db.execute("""
                INSERT INTO app_settings (key, value)
                VALUES ('daily_goal_minutes', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """, (str(minutes),))
            db.commit()

        self.query_one("#goal-input", Input).value = ""
        self.update_goal()
        self.set_status(f"Daily goal saved: {minutes} minutes.")

    # ---------------- POMODORO ----------------

    def start_pomodoro(self):
        if self.pomo_running:
            self.set_status("Pomodoro is already running.")
            return
        self.pomo_phase = "focus"
        self.pomo_end = datetime.now() + timedelta(minutes=POMO_FOCUS_MINUTES)
        self.pomo_running = True
        self.update_pomodoro()
        self.set_status("Pomodoro focus period started.")

    def stop_pomodoro(self):
        self.pomo_running = False
        self.pomo_end = None
        self.query_one("#pomo-status", Static).update(
            "Pomodoro stopped. 25 min focus / 5 min break"
        )
        self.set_status("Pomodoro stopped.")

    def update_pomodoro(self):
        if not self.pomo_running or not self.pomo_end:
            return

        remaining = int((self.pomo_end - datetime.now()).total_seconds())
        if remaining <= 0:
            if self.pomo_phase == "focus":
                self.pomo_phase = "break"
                self.pomo_end = datetime.now() + timedelta(minutes=POMO_BREAK_MINUTES)
                self.query_one("#pomo-status", Static).update(
                    "✦ BREAK TIME ✦ 05:00 remaining"
                )
                self.set_status("Focus period complete. Time for a break!")
            else:
                self.pomo_phase = "focus"
                self.pomo_end = datetime.now() + timedelta(minutes=POMO_FOCUS_MINUTES)
                self.query_one("#pomo-status", Static).update(
                    "✦ FOCUS TIME ✦ 25:00 remaining"
                )
                self.set_status("Break complete. New focus period started!")
            return

        mins, secs = divmod(remaining, 60)
        phase_name = "FOCUS" if self.pomo_phase == "focus" else "BREAK"
        self.query_one("#pomo-status", Static).update(
            f"✦ {phase_name} TIME ✦ {mins:02d}:{secs:02d} remaining"
        )


    # ---------------- STATISTICS ----------------


    # ---------------- STATISTICS ----------------

    def update_statistics(self):
        with closing(connect_db()) as db:
            rows = db.execute("""
                SELECT subject, duration_seconds
                FROM study_sessions_v2
            """).fetchall()

        # Normalize subject names
        aliases = {
            "physicse": "Physics",
        }

        subjects = {}

        for subject, duration in rows:
            name = subject.strip()
            name = aliases.get(name.casefold(), name)
            key = name.casefold()

            if key not in subjects:
                subjects[key] = {
                    "name": name,
                    "seconds": 0
                }

            subjects[key]["seconds"] += duration or 0

        # Include active session
        active = self.get_active_session()
        active_seconds = 0

        if active:
            active_seconds = self.get_elapsed(active)

            name = active[1].strip()
            name = aliases.get(name.casefold(), name)
            key = name.casefold()

            if key not in subjects:
                subjects[key] = {
                    "name": name,
                    "seconds": 0
                }

            subjects[key]["seconds"] += active_seconds

        # Sort subjects by study time
        sorted_subjects = sorted(
            subjects.values(),
            key=lambda x: x["seconds"],
            reverse=True
        )

        total = sum(
            item["seconds"] for item in sorted_subjects
        )

        today = self.get_today_seconds()
        sessions = len(rows)

        def short_time(seconds):
            hours, remainder = divmod(int(seconds), 3600)
            minutes = remainder // 60

            if hours:
                return f"{hours}h {minutes:02d}m"

            return f"{minutes}m"

        # ---------------- SUMMARY CARDS ----------------

        summary = Table.grid(
            expand=True,
            padding=(1, 2)
        )

        summary.add_column(ratio=1)
        summary.add_column(ratio=1)

        top = (
            sorted_subjects[0]["name"]
            if sorted_subjects else "N/A"
        )

        top_percent = (
            sorted_subjects[0]["seconds"] / total * 100
            if total else 0
        )

        def stat_cell(label, value, color):
            cell = Text()
            cell.append(label + "\n", style="#a89984")
            cell.append(value, style=f"bold {color}")
            return cell

        summary.add_row(
            stat_cell(
                "TOTAL STUDY TIME",
                short_time(total),
                "#fabd2f"
            ),
            stat_cell(
                "TODAY'S STUDY TIME",
                short_time(today),
                "#b8bb26"
            )
        )

        summary.add_row(
            stat_cell(
                "COMPLETED SESSIONS",
                str(sessions),
                "#83a598"
            ),
            stat_cell(
                "TOP SUBJECT",
                f"{top} ({top_percent:.1f}%)",
                "#fe8019"
            )
        )

        # ---------------- SUBJECT TABLE ----------------

        table = Table(
            expand=True,
            show_header=True,
            box=None,
            padding=(0, 1),
            header_style="bold #fabd2f",
            show_edge=False
        )

        table.add_column("SUBJECT", ratio=2)
        table.add_column("TIME", justify="right")
        table.add_column("SHARE", justify="right")
        table.add_column("PROGRESS", ratio=2)

        colors = [
            "#fabd2f",
            "#83a598",
            "#d79921",
            "#b8bb26"
        ]

        max_seconds = max(
            (item["seconds"] for item in sorted_subjects),
            default=1
        )

        for index, item in enumerate(sorted_subjects):
            name = item["name"]
            seconds = item["seconds"]

            percent = (
                seconds / total * 100
                if total else 0
            )

            # Scale bars relative to the top subject.
            bar_width = 16
            filled = round(
                bar_width * seconds / max_seconds
            ) if max_seconds > 0 else 0

            bar = Text()
            bar.append(
                "━" * filled,
                style=f"bold {colors[index % len(colors)]}"
            )
            bar.append(
                "─" * (bar_width - filled),
                style="#665c54"
            )

            table.add_row(
                Text(
                    f"{index + 1:02d}  {name}",
                    style="bold #ebdbb2"
                ),
                Text(
                    short_time(seconds),
                    style="bold #fabd2f"
                ),
                Text(
                    f"{percent:.1f}%",
                    style="#a89984"
                ),
                bar
            )

        if not sorted_subjects:
            table.add_row(
                "No study sessions yet",
                "-",
                "-",
                "-"
            )

        # ---------------- FINAL DASHBOARD ----------------

        header = Text(
            "◈ STUDY ANALYTICS",
            style="bold #fabd2f"
        )

        subject_title = Text(
            "◈ SUBJECT BREAKDOWN",
            style="bold #fabd2f"
        )

        footer = Text(
            f"{len(sorted_subjects)} SUBJECTS  •  "
            f"{'SESSION ACTIVE' if active else 'READY'}",
            style="#928374"
        )

        content = [
            header,
            Text(""),
            summary,
            Text(""),
            subject_title,
            table,
            Text("")
        ]

        if active:
            status = Text()
            status.append("● ", style="bold #b8bb26")
            status.append(
                "CURRENTLY STUDYING  ",
                style="#a89984"
            )
            status.append(
                active[1],
                style="bold #ebdbb2"
            )
            status.append(
                f"  {short_time(active_seconds)}",
                style="bold #fabd2f"
            )

            content.append(status)

        content.append(footer)

        self.query_one("#statistics", Static).update(
            Group(*content)
        )


    # ---------------- WEEKLY CHART ----------------

    def update_weekly(self):
        today = date.today()
        start_day = today - timedelta(days=6)

        with closing(connect_db()) as db:
            rows = db.execute("""
                SELECT start_at, duration_seconds
                FROM study_sessions_v2
                WHERE substr(start_at, 1, 10) >= ?
            """, (start_day.isoformat(),)).fetchall()

        days = [start_day + timedelta(days=i) for i in range(7)]
        daily = {day: 0 for day in days}

        for start_at, seconds in rows:
            try:
                studied_day = datetime.fromisoformat(start_at).date()
                if studied_day in daily:
                    daily[studied_day] += seconds or 0
            except (ValueError, TypeError):
                continue

        active = self.get_active_session()
        if active:
            try:
                active_day = datetime.fromisoformat(active[2]).date()
                if active_day in daily:
                    daily[active_day] += self.get_elapsed(active)
            except (ValueError, TypeError):
                pass

        values = [daily[day] for day in days]
        average = round(sum(values) / 7)

        def get_bar_color(seconds):
            if seconds < average:
                return "#fb4934"
            if seconds == average:
                return "#fabd2f"
            return "#b8bb26"

        chart_height = 8
        bar_width = 3
        gap = 2
        slot_width = bar_width + gap
        peak = max(values, default=0)
        scale_max = max(3600, peak * 1.15)

        bar_heights = [
            0 if seconds <= 0 else max(
                1, round((seconds / scale_max) * chart_height)
            )
            for seconds in values
        ]

        chart = Text()
        chart.append("✦ WEEKLY STUDY BAR CHART ✦\n", style="bold #fabd2f")
        chart.append("   YOUR LAST 7 DAYS\n\n", style="#928374")
        chart.append("     ", style="default")

        for seconds in values:
            label = f"{seconds // 3600}h"
            if seconds < 3600:
                label = f"{seconds // 60}m"
            chart.append(
                label.center(slot_width),
                style=f"bold {get_bar_color(seconds)}"
            )

        chart.append("\n")

        for row in range(chart_height, 0, -1):
            chart.append(
                f"{scale_max * row / chart_height / 3600:4.1f} ",
                style="#928374"
            )
            chart.append("│", style="#665c54")

            for i, height in enumerate(bar_heights):
                if height >= row:
                    chart.append(
                        "█" * bar_width,
                        style=f"bold {get_bar_color(values[i])}"
                    )
                else:
                    chart.append(" " * bar_width)
                if i < 6:
                    chart.append(" " * gap)
            chart.append("\n")

        chart.append("     └", style="#665c54")
        chart.append("─" * (7 * bar_width + 6 * gap), style="#665c54")
        chart.append("\n     ", style="default")

        for day in days:
            chart.append(day.strftime("%a").center(slot_width), style="bold #ebdbb2")

        chart.append("\n")
        weekly_total = sum(daily.values())
        today_seconds = daily.get(today, 0)
        yesterday_seconds = daily.get(today - timedelta(days=1), 0)
        difference = today_seconds - yesterday_seconds

        chart.append("\n✦ WEEK SUMMARY ✦\n\n", style="bold #fabd2f")
        chart.append("WEEK TOTAL   ", style="bold #ebdbb2")
        chart.append(format_duration(weekly_total) + "\n", style="bold #fabd2f")
        chart.append("TODAY        ", style="bold #ebdbb2")
        chart.append(format_duration(today_seconds) + "\n", style="bold #b8bb26")
        chart.append("YESTERDAY    ", style="bold #ebdbb2")
        chart.append(format_duration(yesterday_seconds) + "\n", style="#d5c4a1")
        chart.append("DAILY CHANGE ", style="bold #ebdbb2")

        if difference > 0:
            chart.append("▲ " + format_duration(difference), style="bold #b8bb26")
        elif difference < 0:
            chart.append("▼ " + format_duration(abs(difference)), style="bold #fb4934")
        else:
            chart.append("● NO CHANGE", style="bold #fabd2f")

        self.query_one("#weekly", Static).update(chart)

    # ---------------- EXAM COUNTDOWN ----------------

    def add_exam(self):
        name = self.query_one("#exam-name", Input).value.strip()
        raw_date = self.query_one("#exam-date", Input).value.strip()

        if not name:
            self.set_status("Please enter an exam name.")
            return

        exam_day = convert_exam_date(raw_date)
        if exam_day is None:
            self.set_status(
                "Invalid date. Use YYYY-MM-DD in Gregorian or Solar Hijri format."
            )
            return

        # Reject dates before today in either calendar (conversion is Gregorian).
        if exam_day < date.today():
            self.set_status("Past exam dates are not allowed. Please choose today or a future date.")
            return

        with closing(connect_db()) as db:
            db.execute(
                "INSERT INTO exams (subject, exam_date) VALUES (?, ?)",
                (name, exam_day.isoformat())
            )
            db.commit()

        self.query_one("#exam-name", Input).value = ""
        self.query_one("#exam-date", Input).value = ""
        self.refresh_exams()
        self.set_status(f"Exam added successfully: {name}")

    def refresh_exams(self):
        # Automatically remove exams whose calendar date has fully passed.
        today = date.today()
        with closing(connect_db()) as db:
            db.execute("DELETE FROM exams WHERE exam_date < ?", (today.isoformat(),))
            exams = db.execute("""
                SELECT id, subject, exam_date
                FROM exams
                ORDER BY exam_date ASC, id ASC
            """).fetchall()
            db.commit()

        self.exam_rows = [row[0] for row in exams]

        panel = Text()
        panel.append("✦  UPCOMING EXAMS  ✦\n", style="bold #fabd2f")
        panel.append("Your next milestones\n\n", style="italic #a89984")

        if not exams:
            panel.append("✧  No upcoming exams. Add one above!  ✧", style="#a89984")
        else:
            now = datetime.now()
            for index, (exam_id, subject, stored_date) in enumerate(exams):
                exam_day = date.fromisoformat(stored_date)
                days_left = (exam_day - today).days

                panel.append(f"✦  {subject}  ", style="bold #fabd2f")
                panel.append(f"[ID: {exam_id}]\n", style="#a89984")
                panel.append("    Gregorian   ", style="#a89984")
                panel.append(f"{exam_day:%Y-%m-%d}\n", style="bold #ebdbb2")
                panel.append("    Solar Hijri ", style="#a89984")
                panel.append(f"{format_solar_hijri(exam_day)}\n", style="bold #ebdbb2")

                exam_midnight = datetime.combine(exam_day, datetime.min.time())
                countdown_start = datetime.combine(
                    exam_day - timedelta(days=2),
                    datetime.min.time()
                )

                if days_left == 0:
                    panel.append("    ✦  EXAM DAY — GOOD LUCK!  ✦\n", style="bold #b8bb26")
                elif now >= countdown_start:
                    remaining = max(0, int((exam_midnight - now).total_seconds()))
                    hours, remainder = divmod(remaining, 3600)
                    minutes, seconds = divmod(remainder, 60)
                    panel.append("    ✦  48-HOUR COUNTDOWN  ✦\n", style="bold #fe8019")
                    panel.append("    ", style="#a89984")
                    panel.append(
                        f"{hours:02d}:{minutes:02d}:{seconds:02d}\n",
                        style="bold #fabd2f"
                    )
                    panel.append("    Hours : Minutes : Seconds\n", style="italic #a89984")
                else:
                    panel.append("    ", style="#a89984")
                    panel.append(f"{days_left} DAYS LEFT\n", style="bold #b8bb26")
                    panel.append(
                        "    48-hour countdown starts at 00:00, two days before the exam.\n",
                        style="italic #a89984"
                    )

                if index < len(exams) - 1:
                    panel.append("    " + "─" * 38 + "\n", style="#665c54")

        self.query_one("#exam-list", Static).update(panel)

    def delete_selected_exam(self):
        value = self.query_one("#delete_exam_id", Input).value.strip()
        try:
            exam_id = int(value)
        except ValueError:
            self.set_status("Enter a valid exam ID.")
            return

        if exam_id not in self.exam_rows:
            self.set_status("Exam ID not found in the upcoming exams list.")
            return

        self.push_screen(
            ConfirmDeleteExamScreen(exam_id),
            lambda confirmed: self.complete_delete_exam(exam_id, confirmed)
        )

    def complete_delete_exam(self, exam_id, confirmed):
        if not confirmed:
            self.set_status("Exam deletion cancelled.")
            return

        with closing(connect_db()) as db:
            db.execute("DELETE FROM exams WHERE id = ?", (exam_id,))
            db.commit()

        self.query_one("#delete_exam_id", Input).value = ""
        self.refresh_exams()
        self.set_status(f"Exam #{exam_id} deleted.")

    # ---------------- HISTORY SEARCH ----------------

    def refresh_history(self):
        history = self.query_one("#history", Vertical)
        history.remove_children()

        search = self.query_one("#search", Input).value.strip().lower()

        with closing(connect_db()) as db:
            rows = db.execute("""
                SELECT * FROM study_sessions_v2
                ORDER BY id DESC
            """).fetchall()

        filtered = []
        for row in rows:
            session_id, subject, start_at, end_at, duration = row
            searchable = f"{subject} {start_at} {end_at} {session_id}".lower()
            if not search or search in searchable:
                filtered.append(row)

        self.history_rows = [row[0] for row in filtered]

        if not filtered:
            message = (
                "No matching sessions."
                if search else
                "✦ No study sessions yet. Start focusing! ✦"
            )
            history.mount(Static(message))
            return

        for row in filtered:
            session_id, subject, start_at, end_at, duration = row
            start = datetime.fromisoformat(start_at)
            end = datetime.fromisoformat(end_at)

            card = Vertical(
                Static(f"✦  {subject}", classes="card-subject"),
                Static(f"⏱  {format_duration(duration)}", classes="card-duration"),
                Static(f"Date: {start.strftime('%Y-%m-%d')}", classes="card-details"),
                Static(
                    f"Time: {start.strftime('%H:%M')} - {end.strftime('%H:%M')}",
                    classes="card-details"
                ),
                Static(f"SESSION ID: {session_id}", classes="card-id"),
                classes="history-card"
            )
            history.mount(card)

    # ---------------- DELETE STUDY SESSION ----------------

    def delete_selected(self):
        value = self.query_one("#delete_id", Input).value.strip()
        try:
            session_id = int(value)
        except ValueError:
            self.set_status("Enter a valid session ID.")
            return

        if session_id not in self.history_rows:
            self.set_status("Session ID not found in the current history results.")
            return

        self.push_screen(
            ConfirmDeleteScreen(session_id),
            lambda confirmed: self.complete_delete(session_id, confirmed)
        )

    def complete_delete(self, session_id, confirmed):
        if not confirmed:
            self.set_status("Deletion cancelled.")
            return

        with closing(connect_db()) as db:
            db.execute(
                "DELETE FROM study_sessions_v2 WHERE id = ?",
                (session_id,)
            )
            db.commit()

        self.query_one("#delete_id", Input).value = ""
        self.refresh_history()
        self.update_all()
        self.set_status(f"Session #{session_id} deleted.")

    # ---------------- BUTTONS / EVENTS ----------------

    def on_button_pressed(self, event):
        button_id = event.button.id

        if button_id == "start":
            self.start_study()
        elif button_id == "pause":
            self.pause_resume_study()
        elif button_id == "finish":
            self.finish_study()
        elif button_id == "save-goal":
            self.save_goal()
        elif button_id == "pomo-start":
            self.start_pomodoro()
        elif button_id == "pomo-stop":
            self.stop_pomodoro()
        elif button_id == "delete":
            self.delete_selected()
        elif button_id == "add-exam":
            self.add_exam()
        elif button_id == "delete-exam":
            self.delete_selected_exam()

    def on_input_changed(self, event):
        if event.input.id == "search":
            self.refresh_history()

    def timer_tick(self):
        self.update_timer_display()
        self.update_goal()
        self.update_statistics()
        self.update_weekly()
        self.update_pomodoro()

        # Keep the HH:MM:SS exam countdown live and purge exams after their date.
        self.refresh_exams()
        self.last_exam_update = date.today()


# ---------------- RUN ----------------

if __name__ == "__main__":
    initialize_database()
    StudyTracker().run()
