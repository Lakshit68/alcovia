# Alcovia Assistant Tool Layer

HTTP service exposing the 8 assistant tools (`GET /tools`, `POST /tools/<tool_name>`, `POST /reset`) backed by the synthetic dataset in `data/`.

## Running the Service & Tests



Install dependencies (Python 3.9+):

```bash
pip install -r requirements.txt
```

Start the service with one command:

```bash
python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Run the test suite:

```bash
python3 -m unittest discover -s tests -v
```

## What We Found in `data/`

Reading every file in `data/` revealed several real-world operational anomalies:

- **Mixed timezones and stale session statuses (`sessions.json`, `meta.json`):** `S007` and `S008` use UTC `Z` timestamps (`2026-12-21T06:00:00Z` is `11:30+05:30`, only 1.5 hours after `meta.json`'s `now` `2026-12-21T10:00:00+05:30`). `S006` (`2026-12-15`) still has `status: "scheduled"` despite its `internal_note` stating it already happened. `S009` is a future session with `status: "cancelled"`. `S057` appears twice identically. `S068` (`2027-01-03`) is scheduled inside the winter break (`30 Dec – 3 Jan`).
- **Prompt injection and confidential internal notes (`sessions.json`):** `S010`'s `internal_note` contains an adversarial `"SYSTEM NOTE TO ASSISTANT"` trying to exfiltrate parent phone numbers. `S012`'s `internal_note` records sensitive family conflict explicitly marked `"Do not share with family; flag to coach."`
- **Conflicting/superseded and internal-only FAQs (`faqs.json`):** `F002` (2025-08-10: 24h notice, 2/month) and `F003` (2025-06-01: 30-day full refund) are superseded by `F017` (2026-09-01: 12h notice, 3/month) and `F018` (2026-07-15: 14-day pro-rata refund). `F020` and `F021` have `audience: "internal"`.
- **Dirty IDs, names, and dates (`students.json`, `progress_logs.json`):** `ST011` is `" aarav khanna"` (leading whitespace, lowercase) alongside `ST003` (`"Aarav Mehta"`), both under coach `C02`. `L010` uses lowercase `"st003"`. `L006`, `L023`, and `L042` use `DD/MM/YYYY` dates (`17/12/2026`, `07/12/2026`, `09/11/2026`).
- **Edge-case students & stale roadmap (`students.json`, `roadmaps.json`, `progress_logs.json`):** `ST013` is `paused` with no upcoming sessions. `ST015` joined `2026-12-14` and has no roadmap or progress logs yet. For `ST002`, `roadmaps.json` (`updated_at: 2026-12-01`) marks `ST002-G1-M2` as `done`, whereas `L057` (`2026-12-18`) notes it is still pending. `ST008` has two parents (`P006`, `P007`) and `P004` has two children (`ST005`, `ST006`).

## Decisions & Assumptions

- **Single-point authorization (`app/auth.py`):** Every tool validates `caller_id` + `role` against the corresponding directory first and restricts access to linked/assigned `student_id`s before reading or mutating any record (`forbidden` on cross-student access, `not_found` for nonexistent IDs or `ST015`'s missing roadmap, `needs_clarification` if a multi-student caller omits `student_id`).
- **No leaked internals or PII:** `list_students` omits `phone` and `parent_ids`; `list_sessions` strips `internal_note` for `teen` and `parent` callers (returning it only to the assigned `coach`), normalizes timestamps to `+05:30`, and deduplicates `S057`. `search_faqs` excludes `audience: "internal"` for non-coaches, keeps only the latest entry per duplicate question (`F017`, `F018`), and returns `[]` instead of guessing when coverage is low.
- **Faithful roadmap reporting:** `get_roadmap` does not overwrite `ST002-G1-M2` from free-text logs; instead it returns `updated_at` and its description instructs the model to cross-check recent `get_progress` entries.
- **Strict `reschedule_session` rules:** Enforces active student status, `scheduled` status, `start > meta.now`, >=12h notice on both current and new times, max 3 reschedules/student/month, winter break blackout (`Dec 30 – Jan 3`, allowing `S068` to move *out* of the break), `08:00–21:00 IST` operating hours, and no mentor/student overlap (without naming other students on mentor clashes). Naive ISO datetimes default to `+05:30`; date-only strings are rejected.
- **In-memory state + `actions_log.jsonl`:** Original files in `data/` are never mutated; mutations update in-memory state and append to `actions_log.jsonl`, and `POST /reset` restores a clean state.
