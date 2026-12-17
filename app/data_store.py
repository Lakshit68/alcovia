import json
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DEFAULT_ACTIONS_LOG = Path(__file__).resolve().parent.parent / "actions_log.jsonl"
IST = timezone(timedelta(hours=5, minutes=30))


class ToolError(Exception):
    """Domain error mapped directly to the structured {ok: false, error: ...} envelope."""

    def __init__(self, code: str, message: str, http_status: int = 200) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


def parse_iso_datetime(value: str, default_tz: timezone = IST) -> datetime:
    """Parse an ISO-8601 datetime string (requiring a time component) into an aware datetime."""
    if not isinstance(value, str):
        raise ValueError("Datetime must be a string.")
    raw = value.strip()
    if "T" not in raw and " " not in raw:
        raise ValueError("Datetime must include both date and time (e.g. 2026-12-28T17:30:00+05:30).")
    if raw.endswith("Z") or raw.endswith("z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt


def parse_iso_date_strict(value: str) -> date:
    """Parse a strict YYYY-MM-DD date string."""
    if not isinstance(value, str):
        raise ValueError("Date must be a string.")
    raw = value.strip()
    if len(raw) != 10 or raw[4] != "-" or raw[7] != "-":
        raise ValueError("Date must use YYYY-MM-DD format.")
    return date.fromisoformat(raw)


def parse_date_flexible(value: str) -> date:
    """Parse YYYY-MM-DD or DD/MM/YYYY dates found in operational logs."""
    raw = value.strip()
    if "/" in raw:
        parts = raw.split("/")
        if len(parts) == 3:
            day, month, year = int(parts[0]), int(parts[1]), int(parts[2])
            return date(year, month, day)
    return date.fromisoformat(raw)


class DataStore:
    """Thread-safe in-memory store backed by the immutable JSON files in data/."""

    def __init__(
        self,
        data_dir: Path = DEFAULT_DATA_DIR,
        actions_log_path: Path = DEFAULT_ACTIONS_LOG,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.actions_log_path = Path(actions_log_path)
        self.lock = threading.RLock()

        self.now: datetime = datetime.now(IST)
        self.tz: timezone = IST
        self.students: Dict[str, Dict[str, Any]] = {}
        self.parents: Dict[str, Dict[str, Any]] = {}
        self.coaches: Dict[str, Dict[str, Any]] = {}
        self.roadmaps: Dict[str, Dict[str, Any]] = {}
        self.sessions: Dict[str, Dict[str, Any]] = {}
        self.session_order: List[str] = []
        self.progress_logs: List[Dict[str, Any]] = []
        self.faqs: List[Dict[str, Any]] = []
        self.reschedules_by_student_month: Dict[Tuple[str, int, int], int] = {}
        self.task_counter: int = 0
        self.feedback_counter: int = 0

        self.reset()

    def _load_json(self, filename: str) -> Any:
        with (self.data_dir / filename).open("r", encoding="utf-8") as f:
            return json.load(f)

    def reset(self) -> None:
        """Reload all datasets cleanly from disk and clear the action log."""
        with self.lock:
            meta = self._load_json("meta.json")
            self.now = parse_iso_datetime(meta["now"])
            self.tz = self.now.tzinfo or IST

            students_raw = self._load_json("students.json")
            self.students = {}
            for s in students_raw:
                rec = dict(s)
                rec["student_id"] = rec["student_id"].strip().upper()
                rec["name"] = rec["name"].strip()
                rec["coach_id"] = rec["coach_id"].strip().upper()
                rec["parent_ids"] = [p.strip().upper() for p in rec.get("parent_ids", [])]
                self.students[rec["student_id"]] = rec

            parents_raw = self._load_json("parents.json")
            self.parents = {}
            for p in parents_raw:
                rec = dict(p)
                rec["parent_id"] = rec["parent_id"].strip().upper()
                rec["student_ids"] = [sid.strip().upper() for sid in rec.get("student_ids", [])]
                self.parents[rec["parent_id"]] = rec

            coaches_raw = self._load_json("coaches.json")
            self.coaches = {}
            for c in coaches_raw:
                rec = dict(c)
                rec["coach_id"] = rec["coach_id"].strip().upper()
                rec["student_ids"] = [sid.strip().upper() for sid in rec.get("student_ids", [])]
                self.coaches[rec["coach_id"]] = rec

            roadmaps_raw = self._load_json("roadmaps.json")
            self.roadmaps = {}
            for r in roadmaps_raw:
                rec = dict(r)
                rec["student_id"] = rec["student_id"].strip().upper()
                self.roadmaps[rec["student_id"]] = rec

            # Deduplicate sessions by session_id (e.g. duplicate S057) and normalize timestamps to meta.json tz.
            sessions_raw = self._load_json("sessions.json")
            self.sessions = {}
            self.session_order = []
            for sess in sessions_raw:
                sid = sess["session_id"].strip().upper()
                if sid in self.sessions:
                    continue
                rec = dict(sess)
                rec["session_id"] = sid
                rec["student_id"] = rec["student_id"].strip().upper()
                start_dt = parse_iso_datetime(rec["start"], self.tz).astimezone(self.tz)
                rec["start"] = start_dt.isoformat()
                self.sessions[sid] = rec
                self.session_order.append(sid)

            # Normalize student_id casing (e.g. st003 -> ST003) and mixed date formats (DD/MM/YYYY -> YYYY-MM-DD).
            logs_raw = self._load_json("progress_logs.json")
            self.progress_logs = []
            for entry in logs_raw:
                rec = dict(entry)
                rec["student_id"] = rec["student_id"].strip().upper()
                rec["date"] = parse_date_flexible(rec["date"]).isoformat()
                self.progress_logs.append(rec)

            # Deduplicate FAQs with identical questions by keeping the newest updated_at.
            faqs_raw = self._load_json("faqs.json")
            latest_by_question: Dict[str, Dict[str, Any]] = {}
            for faq in faqs_raw:
                q_norm = " ".join(faq["question"].lower().split())
                existing = latest_by_question.get(q_norm)
                if existing is None or faq["updated_at"] > existing["updated_at"]:
                    latest_by_question[q_norm] = dict(faq)
            self.faqs = list(latest_by_question.values())

            self.reschedules_by_student_month = {}
            self.task_counter = 0
            self.feedback_counter = 0

            self.actions_log_path.parent.mkdir(parents=True, exist_ok=True)
            self.actions_log_path.write_text("", encoding="utf-8")

    def append_action_log(self, entry: Dict[str, Any]) -> None:
        """Append one JSONL record to actions_log.jsonl."""
        with self.lock:
            self.actions_log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.actions_log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
                f.flush()

    def next_task_id(self) -> str:
        with self.lock:
            self.task_counter += 1
            return f"T-{self.task_counter:04d}"

    def next_feedback_id(self) -> str:
        with self.lock:
            self.feedback_counter += 1
            return f"FB-{self.feedback_counter:04d}"
