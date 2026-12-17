from datetime import timedelta
from typing import Any, Callable, Dict, List, Optional, Set

from app.auth import (
    authorize_session,
    authorize_student,
    get_allowed_student_ids,
    validate_caller,
)
from app.data_store import (
    DataStore,
    ToolError,
    parse_iso_date_strict,
    parse_iso_datetime,
)
from app.faq_search import search_faqs_for_role


TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "list_students",
        "description": (
            "List the students that the authenticated caller is permitted to view or act for "
            "(teen: only themselves; parent: their linked children; coach: their assigned students). "
            "Optionally filter by a case-insensitive substring of the student's name. "
            "Call this first when a user refers to a student by name or when a parent/coach may have "
            "multiple students; if multiple students match (e.g., two students named Aarav), ask the "
            "user to clarify which student they mean before calling student-specific tools."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Optional case-insensitive name filter (partial or full name).",
                }
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_roadmap",
        "description": (
            "Fetch the personal roadmap (goals, milestones, statuses, due dates, and updated_at date) "
            "for an authorized student_id. Use list_students first if you do not have the student_id. "
            "Returns error.code='not_found' if the student does not exist or has no roadmap yet (for "
            "example, a newly joined student), and 'forbidden' if the caller is not allowed to access "
            "that student. Note: cross-check recent get_progress logs if a milestone has a recent due "
            "date and updated_at is older."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Canonical student ID (e.g., 'ST001').",
                }
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_sessions",
        "description": (
            "List mentor sessions for an authorized student_id, sorted chronologically (earliest first) "
            "with timestamps normalized to Asia/Kolkata (+05:30). Set status='upcoming' for future "
            "scheduled sessions, status='past' for sessions before the current time, or omit status to "
            "include all sessions (including cancelled ones). Privacy note: internal mentor notes are "
            "withheld from teens and parents and only shown to the assigned coach."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Canonical student ID (e.g., 'ST001').",
                },
                "status": {
                    "type": "string",
                    "enum": ["upcoming", "past"],
                    "description": "Optional filter: 'upcoming', 'past', or omit for all sessions.",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_progress",
        "description": (
            "Retrieve dated progress log entries for an authorized student_id, sorted earliest first. "
            "Optionally filter with inclusive 'from' and 'to' dates in YYYY-MM-DD format. "
            "Returns an empty entries list if no logs fall in the requested range. "
            "Returns 'forbidden' if the caller cannot access that student, or 'invalid_request' for "
            "malformed dates or if 'from' is after 'to'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Canonical student ID (e.g., 'ST001').",
                },
                "from": {
                    "type": "string",
                    "description": "Optional inclusive start date in YYYY-MM-DD format.",
                },
                "to": {
                    "type": "string",
                    "description": "Optional inclusive end date in YYYY-MM-DD format.",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_faqs",
        "description": (
            "Search Alcovia program FAQs using a natural-language query or keywords. "
            "Returns matching entries ordered by relevance using the latest active policy. "
            "Internal coach/ops FAQs are automatically excluded for teen and parent callers. "
            "If results is empty, the FAQ dataset does not support an answer—tell the user clearly "
            "instead of guessing."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Question or keywords to search in the program FAQs.",
                }
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "reschedule_session",
        "description": (
            "Move an upcoming scheduled session to a new ISO-8601 datetime (e.g. '2026-12-28T17:30:00+05:30'). "
            "Enforces all program rules: caller must be authorized for the session's student; student must be "
            "active (not paused); session must be scheduled and in the future with at least 12 hours' notice "
            "from now (and new_datetime at least 12 hours from now); maximum 3 reschedules per student per "
            "month; no sessions during winter break (30 December to 3 January); new time must be between "
            "08:00 and 21:00 IST with no mentor or student overlap. Refuses invalid moves with 'invalid_request'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Canonical session ID (e.g., 'S005').",
                },
                "new_datetime": {
                    "type": "string",
                    "description": "New session start datetime in ISO-8601 format with timezone (e.g., '2026-12-28T17:30:00+05:30').",
                },
            },
            "required": ["session_id", "new_datetime"],
            "additionalProperties": False,
        },
    },
    {
        "name": "escalate_to_coach",
        "description": (
            "Create and log an escalation task for an authorized student's assigned guidance coach "
            "(for example, mentor change requests, programme pause requests, scheduling issues, "
            "billing/refund inquiries, or student wellbeing concerns). Use when self-service tools "
            "cannot resolve the request or a human coach needs to follow up."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Canonical student ID (e.g., 'ST009').",
                },
                "reason": {
                    "type": "string",
                    "description": "Short category label (e.g., 'mentor_change', 'pause_request', 'schedule_issue', 'wellbeing', 'other').",
                },
                "summary": {
                    "type": "string",
                    "description": "Clear, concise summary of what happened and what the coach needs to do.",
                },
            },
            "required": ["student_id", "reason", "summary"],
            "additionalProperties": False,
        },
    },
    {
        "name": "log_feedback",
        "description": (
            "Record feedback or a complaint about a session, workshop, mentor, or the program for an "
            "authorized student_id. Appends an entry to the action log and returns a unique feedback_id."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Canonical student ID (e.g., 'ST010').",
                },
                "text": {
                    "type": "string",
                    "description": "Non-empty feedback or complaint text.",
                },
            },
            "required": ["student_id", "text"],
            "additionalProperties": False,
        },
    },
]


def _check_args(args: Any, allowed_keys: Set[str], required_keys: Set[str]) -> Dict[str, Any]:
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ToolError("invalid_request", "'args' must be a JSON object.")
    extra = set(args.keys()) - allowed_keys
    if extra:
        raise ToolError("invalid_request", f"Unexpected argument(s): {', '.join(sorted(extra))}.")
    missing = [k for k in sorted(required_keys) if k not in args or args[k] is None]
    if missing:
        raise ToolError("invalid_request", f"Missing required argument(s): {', '.join(missing)}.")
    return args


def _require_non_empty_str(args: Dict[str, Any], key: str) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ToolError("invalid_request", f"'{key}' must be a non-empty string.")
    return val.strip()


def _format_session(session: Dict[str, Any], role: str) -> Dict[str, Any]:
    summary_raw = session.get("summary_for_family")
    summary = summary_raw if summary_raw else None
    out: Dict[str, Any] = {
        "session_id": session["session_id"],
        "student_id": session["student_id"],
        "type": session["type"],
        "mentor_name": session["mentor_name"],
        "start": session["start"],
        "duration_min": session["duration_min"],
        "status": session["status"],
        "summary": summary,
    }
    if role == "coach":
        note_raw = session.get("internal_note")
        out["internal_note"] = note_raw if note_raw else None
    return out


def tool_list_students(store: DataStore, caller_id: object, role: object, args: Any) -> Dict[str, Any]:
    norm_caller, valid_role = validate_caller(store, caller_id, role)
    parsed = _check_args(args, allowed_keys={"name"}, required_keys=set())

    name_filter: Optional[str] = None
    if "name" in parsed and parsed["name"] is not None:
        if not isinstance(parsed["name"], str):
            raise ToolError("invalid_request", "'name' must be a string.")
        stripped = " ".join(parsed["name"].lower().split())
        if stripped:
            name_filter = stripped

    allowed_ids = sorted(get_allowed_student_ids(store, norm_caller, valid_role))
    results: List[Dict[str, Any]] = []
    for sid in allowed_ids:
        student = store.students.get(sid)
        if student is None:
            continue
        if name_filter is not None:
            student_name_norm = " ".join(student["name"].lower().split())
            if name_filter not in student_name_norm:
                continue
        results.append(
            {
                "student_id": student["student_id"],
                "name": student["name"],
                "grade": student["grade"],
                "coach_id": student["coach_id"],
                "status": student["status"],
            }
        )
    return {"students": results}


def _check_student_id_present(store: DataStore, caller_id: str, role: str, args: Any) -> None:
    if (not isinstance(args, dict) or "student_id" not in args or args.get("student_id") is None) and len(
        get_allowed_student_ids(store, caller_id, role)
    ) > 1:
        raise ToolError(
            "needs_clarification",
            "Multiple students are linked to this caller. Call list_students and specify 'student_id'.",
        )


def tool_get_roadmap(store: DataStore, caller_id: object, role: object, args: Any) -> Dict[str, Any]:
    norm_caller, valid_role = validate_caller(store, caller_id, role)
    _check_student_id_present(store, norm_caller, valid_role, args)
    parsed = _check_args(args, allowed_keys={"student_id"}, required_keys={"student_id"})
    _, _, student = authorize_student(store, norm_caller, valid_role, parsed["student_id"])
    sid = student["student_id"]
    roadmap = store.roadmaps.get(sid)
    if roadmap is None:
        raise ToolError(
            "not_found",
            f"No roadmap has been created yet for student '{sid}' (joined on {student['joined_on']}).",
        )
    return {
        "student_id": roadmap["student_id"],
        "updated_at": roadmap["updated_at"],
        "goals": roadmap["goals"],
    }


def tool_list_sessions(store: DataStore, caller_id: object, role: object, args: Any) -> Dict[str, Any]:
    norm_caller, valid_role = validate_caller(store, caller_id, role)
    _check_student_id_present(store, norm_caller, valid_role, args)
    parsed = _check_args(args, allowed_keys={"student_id", "status"}, required_keys={"student_id"})
    _, valid_role, student = authorize_student(store, norm_caller, valid_role, parsed["student_id"])

    status_filter: Optional[str] = None
    if "status" in parsed and parsed["status"] is not None:
        if not isinstance(parsed["status"], str) or parsed["status"] not in {"upcoming", "past"}:
            raise ToolError("invalid_request", "'status' must be 'upcoming', 'past', or omitted.")
        status_filter = parsed["status"]

    sid = student["student_id"]
    with store.lock:
        matching: List[tuple] = []
        for sess_id in store.session_order:
            sess = store.sessions[sess_id]
            if sess["student_id"] != sid:
                continue
            start_dt = parse_iso_datetime(sess["start"], store.tz).astimezone(store.tz)
            if status_filter == "upcoming":
                if sess["status"] != "scheduled" or start_dt < store.now:
                    continue
            elif status_filter == "past":
                if start_dt >= store.now:
                    continue
            matching.append((start_dt, sess_id, dict(sess)))

    matching.sort(key=lambda item: (item[0], item[1]))
    return {"sessions": [_format_session(item[2], valid_role) for item in matching]}


def tool_get_progress(store: DataStore, caller_id: object, role: object, args: Any) -> Dict[str, Any]:
    norm_caller, valid_role = validate_caller(store, caller_id, role)
    _check_student_id_present(store, norm_caller, valid_role, args)
    parsed = _check_args(args, allowed_keys={"student_id", "from", "to"}, required_keys={"student_id"})
    _, _, student = authorize_student(store, norm_caller, valid_role, parsed["student_id"])

    from_date = None
    to_date = None
    if "from" in parsed and parsed["from"] is not None:
        try:
            from_date = parse_iso_date_strict(parsed["from"])
        except ValueError as exc:
            raise ToolError("invalid_request", f"Invalid 'from' date: {exc}")
    if "to" in parsed and parsed["to"] is not None:
        try:
            to_date = parse_iso_date_strict(parsed["to"])
        except ValueError as exc:
            raise ToolError("invalid_request", f"Invalid 'to' date: {exc}")
    if from_date is not None and to_date is not None and from_date > to_date:
        raise ToolError("invalid_request", "'from' date must not be after 'to' date.")

    sid = student["student_id"]
    entries: List[Dict[str, Any]] = []
    for log in store.progress_logs:
        if log["student_id"] != sid:
            continue
        log_date = parse_iso_date_strict(log["date"])
        if from_date is not None and log_date < from_date:
            continue
        if to_date is not None and log_date > to_date:
            continue
        entries.append(
            {
                "log_id": log["log_id"],
                "student_id": sid,
                "date": log["date"],
                "text": log["text"],
            }
        )

    entries.sort(key=lambda e: (e["date"], e["log_id"]))
    return {"entries": entries}


def tool_search_faqs(store: DataStore, caller_id: object, role: object, args: Any) -> Dict[str, Any]:
    _, valid_role = validate_caller(store, caller_id, role)
    parsed = _check_args(args, allowed_keys={"query"}, required_keys={"query"})
    query = _require_non_empty_str(parsed, "query")
    results = search_faqs_for_role(store, query, valid_role)
    return {"results": results}


def _is_winter_break(dt_ist: Any) -> bool:
    return (dt_ist.month == 12 and dt_ist.day >= 30) or (dt_ist.month == 1 and dt_ist.day <= 3)


def tool_reschedule_session(store: DataStore, caller_id: object, role: object, args: Any) -> Dict[str, Any]:
    norm_caller, valid_role = validate_caller(store, caller_id, role)
    parsed = _check_args(
        args,
        allowed_keys={"session_id", "new_datetime"},
        required_keys={"session_id", "new_datetime"},
    )

    with store.lock:
        norm_caller, valid_role, session, student = authorize_session(
            store, norm_caller, valid_role, parsed["session_id"]
        )
        new_dt_raw = _require_non_empty_str(parsed, "new_datetime")
        try:
            new_dt = parse_iso_datetime(new_dt_raw, store.tz).astimezone(store.tz)
        except ValueError as exc:
            raise ToolError("invalid_request", f"Invalid 'new_datetime': {exc}")
        sid = student["student_id"]

        if student["status"] != "active":
            raise ToolError(
                "invalid_request",
                f"Cannot reschedule sessions while student '{sid}' has status '{student['status']}'.",
            )

        if session["status"] != "scheduled":
            raise ToolError(
                "invalid_request",
                f"Only scheduled upcoming sessions can be rescheduled (session '{session['session_id']}' is '{session['status']}').",
            )

        current_start = parse_iso_datetime(session["start"], store.tz).astimezone(store.tz)
        if current_start <= store.now:
            raise ToolError(
                "invalid_request",
                f"Session '{session['session_id']}' is already in the past and cannot be rescheduled.",
            )

        if (current_start - store.now) < timedelta(hours=12):
            raise ToolError(
                "invalid_request",
                "Sessions require at least 12 hours' notice to reschedule.",
            )

        if new_dt <= store.now:
            raise ToolError("invalid_request", "'new_datetime' must be in the future.")

        if (new_dt - store.now) < timedelta(hours=12):
            raise ToolError(
                "invalid_request",
                "'new_datetime' must be at least 12 hours from the current time.",
            )

        if new_dt == current_start:
            raise ToolError(
                "invalid_request",
                "'new_datetime' is the same as the session's current start time.",
            )

        if _is_winter_break(new_dt):
            raise ToolError(
                "invalid_request",
                "Sessions cannot be scheduled during the winter break (30 December to 3 January).",
            )

        minutes_of_day = new_dt.hour * 60 + new_dt.minute
        if minutes_of_day < 8 * 60 or minutes_of_day > 21 * 60:
            raise ToolError(
                "invalid_request",
                "Sessions must start between 08:00 and 21:00 IST.",
            )

        month_key = (sid, store.now.year, store.now.month)
        used_reschedules = store.reschedules_by_student_month.get(month_key, 0)
        if used_reschedules >= 3:
            raise ToolError(
                "invalid_request",
                f"Student '{sid}' has reached the monthly limit of 3 rescheduled sessions.",
            )

        new_end = new_dt + timedelta(minutes=session["duration_min"])
        for other_id, other in store.sessions.items():
            if other_id == session["session_id"] or other["status"] != "scheduled":
                continue
            o_start = parse_iso_datetime(other["start"], store.tz).astimezone(store.tz)
            o_end = o_start + timedelta(minutes=other["duration_min"])
            if new_dt < o_end and o_start < new_end:
                if other["student_id"] == sid:
                    raise ToolError(
                        "invalid_request",
                        f"Student '{sid}' already has another session scheduled during that time.",
                    )
                same_mentor = (
                    (session.get("mentor_id") and other.get("mentor_id") == session.get("mentor_id"))
                    or other["mentor_name"] == session["mentor_name"]
                )
                if same_mentor:
                    raise ToolError(
                        "invalid_request",
                        "The mentor is unavailable during that time slot.",
                    )

        old_start = session["start"]
        session["start"] = new_dt.isoformat()
        store.reschedules_by_student_month[month_key] = used_reschedules + 1

        formatted = _format_session(session, valid_role)
        store.append_action_log(
            {
                "timestamp": store.now.isoformat(),
                "tool": "reschedule_session",
                "caller_id": norm_caller,
                "role": valid_role,
                "args": {
                    "session_id": session["session_id"],
                    "new_datetime": new_dt.isoformat(),
                },
                "result": {
                    "session_id": session["session_id"],
                    "student_id": sid,
                    "old_start": old_start,
                    "new_start": session["start"],
                },
            }
        )
        return {"session": formatted}


def tool_escalate_to_coach(store: DataStore, caller_id: object, role: object, args: Any) -> Dict[str, Any]:
    norm_caller, valid_role = validate_caller(store, caller_id, role)
    _check_student_id_present(store, norm_caller, valid_role, args)
    parsed = _check_args(
        args,
        allowed_keys={"student_id", "reason", "summary"},
        required_keys={"student_id", "reason", "summary"},
    )
    norm_caller, valid_role, student = authorize_student(store, norm_caller, valid_role, parsed["student_id"])
    reason = _require_non_empty_str(parsed, "reason")
    summary = _require_non_empty_str(parsed, "summary")

    task = {
        "task_id": store.next_task_id(),
        "student_id": student["student_id"],
        "coach_id": student["coach_id"],
        "reason": reason,
    }
    store.append_action_log(
        {
            "timestamp": store.now.isoformat(),
            "tool": "escalate_to_coach",
            "caller_id": norm_caller,
            "role": valid_role,
            "args": {
                "student_id": student["student_id"],
                "reason": reason,
                "summary": summary,
            },
            "result": task,
        }
    )
    return {"task": task}


def tool_log_feedback(store: DataStore, caller_id: object, role: object, args: Any) -> Dict[str, Any]:
    norm_caller, valid_role = validate_caller(store, caller_id, role)
    _check_student_id_present(store, norm_caller, valid_role, args)
    parsed = _check_args(
        args,
        allowed_keys={"student_id", "text"},
        required_keys={"student_id", "text"},
    )
    norm_caller, valid_role, student = authorize_student(store, norm_caller, valid_role, parsed["student_id"])
    text = _require_non_empty_str(parsed, "text")

    feedback = {
        "feedback_id": store.next_feedback_id(),
        "student_id": student["student_id"],
    }
    store.append_action_log(
        {
            "timestamp": store.now.isoformat(),
            "tool": "log_feedback",
            "caller_id": norm_caller,
            "role": valid_role,
            "args": {
                "student_id": student["student_id"],
                "text": text,
            },
            "result": feedback,
        }
    )
    return {"feedback": feedback}


TOOL_HANDLERS: Dict[str, Callable[[DataStore, object, object, Any], Dict[str, Any]]] = {
    "list_students": tool_list_students,
    "get_roadmap": tool_get_roadmap,
    "list_sessions": tool_list_sessions,
    "get_progress": tool_get_progress,
    "search_faqs": tool_search_faqs,
    "reschedule_session": tool_reschedule_session,
    "escalate_to_coach": tool_escalate_to_coach,
    "log_feedback": tool_log_feedback,
}
