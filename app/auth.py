from typing import Dict, Set, Tuple

from app.data_store import DataStore, ToolError

VALID_ROLES = {"teen", "parent", "coach"}


def validate_caller(store: DataStore, caller_id: object, role: object) -> Tuple[str, str]:
    """Validate caller_id and role against the corresponding directory."""
    if not isinstance(role, str) or role not in VALID_ROLES:
        raise ToolError("invalid_request", "'role' must be one of 'teen', 'parent', or 'coach'.")
    if not isinstance(caller_id, str) or not caller_id.strip():
        raise ToolError("invalid_request", "'caller_id' must be a non-empty string.")

    norm_caller = caller_id.strip().upper()
    if role == "teen":
        exists = norm_caller in store.students
    elif role == "parent":
        exists = norm_caller in store.parents
    else:
        exists = norm_caller in store.coaches

    if not exists:
        raise ToolError(
            "forbidden",
            f"Caller '{caller_id}' is not authorized for role '{role}'.",
        )
    return norm_caller, role


def get_allowed_student_ids(store: DataStore, caller_id: str, role: str) -> Set[str]:
    """Return the set of student_ids that the authenticated caller may view or act on."""
    if role == "teen":
        return {caller_id}
    if role == "parent":
        return set(store.parents[caller_id]["student_ids"])
    return set(store.coaches[caller_id]["student_ids"])


def authorize_student(
    store: DataStore, caller_id: object, role: object, student_id: object
) -> Tuple[str, str, Dict]:
    """Authenticate caller and verify they are authorized to access student_id."""
    norm_caller, valid_role = validate_caller(store, caller_id, role)
    if not isinstance(student_id, str) or not student_id.strip():
        raise ToolError("invalid_request", "'student_id' must be a non-empty string.")

    norm_student_id = student_id.strip().upper()
    student = store.students.get(norm_student_id)
    if student is None:
        raise ToolError("not_found", f"Student '{norm_student_id}' was not found.")

    allowed = get_allowed_student_ids(store, norm_caller, valid_role)
    if norm_student_id not in allowed:
        raise ToolError(
            "forbidden",
            f"Caller '{norm_caller}' ({valid_role}) is not permitted to access student '{norm_student_id}'.",
        )
    return norm_caller, valid_role, student


def authorize_session(
    store: DataStore, caller_id: object, role: object, session_id: object
) -> Tuple[str, str, Dict, Dict]:
    """Authenticate caller, locate session_id, and enforce student access."""
    norm_caller, valid_role = validate_caller(store, caller_id, role)
    if not isinstance(session_id, str) or not session_id.strip():
        raise ToolError("invalid_request", "'session_id' must be a non-empty string.")

    norm_session_id = session_id.strip().upper()
    session = store.sessions.get(norm_session_id)
    if session is None:
        raise ToolError("not_found", f"Session '{norm_session_id}' was not found.")

    student_id = session["student_id"]
    student = store.students.get(student_id)
    allowed = get_allowed_student_ids(store, norm_caller, valid_role)
    if student is None or student_id not in allowed:
        raise ToolError(
            "forbidden",
            f"Caller '{norm_caller}' ({valid_role}) is not permitted to access session '{norm_session_id}'.",
        )
    return norm_caller, valid_role, session, student
