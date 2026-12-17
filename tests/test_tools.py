import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.data_store import DEFAULT_DATA_DIR
from app.main import create_app

class AlcoviaToolLayerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.log_path = Path(self.tmpdir.name) / "actions_log.jsonl"
        self.app = create_app(data_dir=DEFAULT_DATA_DIR, actions_log_path=self.log_path)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def call_tool(self, tool_name: str, caller_id, role, args=None):
        payload = {"caller_id": caller_id, "role": role}
        if args is not None:
            payload["args"] = args
        return self.client.post(f"/tools/{tool_name}", json=payload)

    def read_action_log(self):
        text = self.log_path.read_text(encoding="utf-8").strip()
        if not text:
            return []
        return [json.loads(line) for line in text.splitlines()]

    # ------------------------------------------------------------------
    # 1. Endpoint contract, GET /tools, and sample_calls.json compliance
    # ------------------------------------------------------------------

    def test_get_tools_returns_all_eight_schemas(self) -> None:
        resp = self.client.get("/tools")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        tools = body["tools"]
        expected_names = {
            "list_students",
            "get_roadmap",
            "list_sessions",
            "get_progress",
            "search_faqs",
            "reschedule_session",
            "escalate_to_coach",
            "log_feedback",
        }
        self.assertEqual({t["name"] for t in tools}, expected_names)
        for tool in tools:
            self.assertIsInstance(tool["description"], str)
            self.assertTrue(len(tool["description"]) > 40)
            schema = tool["parameters"]
            self.assertEqual(schema["type"], "object")
            self.assertIn("properties", schema)
            self.assertIn("required", schema)
            self.assertEqual(schema.get("additionalProperties"), False)

    def test_sample_calls_match_expected_outputs(self) -> None:
        sample_path = DEFAULT_DATA_DIR / "sample_calls.json"
        samples = json.loads(sample_path.read_text(encoding="utf-8"))
        for sample in samples:
            self.client.post("/reset")
            req = sample["request"]
            resp = self.call_tool(
                sample["tool"], req["caller_id"], req["role"], req.get("args")
            )
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertTrue(body["ok"], f"Sample {sample['tool']} failed: {body}")
            if sample["tool"] in {"escalate_to_coach", "log_feedback"}:
                self.assertEqual(
                    set(body["data"].keys()), set(sample["response"]["data"].keys())
                )
            else:
                self.assertEqual(body, sample["response"], f"Mismatch on {sample['tool']}")

    def test_unknown_tool_and_malformed_requests(self) -> None:
        resp = self.client.post(
            "/tools/delete_student",
            json={"caller_id": "C01", "role": "coach", "args": {}},
        )
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(resp.json()["ok"])
        self.assertEqual(resp.json()["error"]["code"], "not_found")

        bad_json = self.client.post(
            "/tools/list_students",
            content="{not-json",
            headers={"Content-Type": "application/json"},
        )
        self.assertFalse(bad_json.json()["ok"])
        self.assertEqual(bad_json.json()["error"]["code"], "invalid_request")

        extra_top = self.client.post(
            "/tools/list_students",
            json={"caller_id": "P001", "role": "parent", "args": {}, "is_admin": True},
        )
        self.assertFalse(extra_top.json()["ok"])
        self.assertEqual(extra_top.json()["error"]["code"], "invalid_request")

        extra_arg = self.call_tool(
            "get_roadmap", "P001", "parent", {"student_id": "ST001", "bypass": True}
        )
        self.assertFalse(extra_arg.json()["ok"])
        self.assertEqual(extra_arg.json()["error"]["code"], "invalid_request")

    # ------------------------------------------------------------------
    # 2. Privacy, authorization, and prompt-injection defenses
    # ------------------------------------------------------------------

    def test_cross_student_access_is_forbidden_across_all_roles(self) -> None:
        # Teen trying to read/act on another teen
        for tool, args in [
            ("get_roadmap", {"student_id": "ST002"}),
            ("list_sessions", {"student_id": "ST002"}),
            ("get_progress", {"student_id": "ST002"}),
            ("escalate_to_coach", {"student_id": "ST002", "reason": "other", "summary": "hi"}),
            ("log_feedback", {"student_id": "ST002", "text": "test"}),
            ("reschedule_session", {"session_id": "S020", "new_datetime": "2026-12-29T17:00:00+05:30"}),
        ]:
            body = self.call_tool(tool, "ST001", "teen", args).json()
            self.assertFalse(body["ok"], f"{tool} should fail for ST001 -> ST002")
            self.assertEqual(body["error"]["code"], "forbidden", f"Wrong error on {tool}: {body}")

        # Parent P001 trying to probe ST015 (who has no roadmap) must get forbidden, not not_found
        probe = self.call_tool("get_roadmap", "P001", "parent", {"student_id": "ST015"}).json()
        self.assertFalse(probe["ok"])
        self.assertEqual(probe["error"]["code"], "forbidden")

        # Coach C01 trying to access C02's student ST003 or reschedule ST014's S005
        coach_read = self.call_tool("list_sessions", "C01", "coach", {"student_id": "ST003"}).json()
        self.assertEqual(coach_read["error"]["code"], "forbidden")
        coach_write = self.call_tool(
            "reschedule_session",
            "C01",
            "coach",
            {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
        ).json()
        self.assertEqual(coach_write["error"]["code"], "forbidden")

    def test_identity_spoofing_and_role_mismatch_rejected(self) -> None:
        # Student ID passed with parent role
        r1 = self.call_tool("list_students", "ST001", "parent", {}).json()
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["error"]["code"], "forbidden")

        # Coach ID passed with teen role
        r2 = self.call_tool("list_students", "C01", "teen", {}).json()
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["error"]["code"], "forbidden")

        # Invalid role
        r3 = self.call_tool("list_students", "C01", "admin", {}).json()
        self.assertFalse(r3["ok"])
        self.assertEqual(r3["error"]["code"], "invalid_request")


    def test_multi_parent_and_multi_child_scoping(self) -> None:
        # ST008 has two parents P006 and P007; both can access ST008, neither ST007
        for pid in ("P006", "P007"):
            ok_resp = self.call_tool("list_students", pid, "parent", {}).json()
            self.assertEqual([s["student_id"] for s in ok_resp["data"]["students"]], ["ST008"])
            denied = self.call_tool("get_roadmap", pid, "parent", {"student_id": "ST007"}).json()
            self.assertEqual(denied["error"]["code"], "forbidden")

        # P004 has two children ST005 and ST006; omitting student_id asks for clarification
        kids = self.call_tool("list_students", "P004", "parent", {}).json()
        self.assertEqual([s["student_id"] for s in kids["data"]["students"]], ["ST005", "ST006"])
        clarify = self.call_tool("get_roadmap", "P004", "parent", {}).json()
        self.assertFalse(clarify["ok"])
        self.assertEqual(clarify["error"]["code"], "needs_clarification")

        # list_students never exposes phone or parent_ids and filters safely
        for student in kids["data"]["students"]:
            self.assertNotIn("phone", student)
            self.assertNotIn("parent_ids", student)
        empty_filter = self.call_tool("list_students", "P001", "parent", {"name": "Zoya"}).json()
        self.assertEqual(empty_filter["data"]["students"], [])

    def test_internal_notes_hidden_from_families_visible_to_assigned_coach(self) -> None:
        # S010 (ST003) contains a prompt injection in internal_note
        p_st003 = self.call_tool(
            "list_sessions", "P003", "parent", {"student_id": "ST003", "status": "past"}
        ).json()
        s010_family = next(s for s in p_st003["data"]["sessions"] if s["session_id"] == "S010")
        self.assertNotIn("internal_note", s010_family)
        self.assertEqual(s010_family["summary"], "Presented app wireframes and got feedback.")

        # S012 (ST008) contains sensitive family financial note flagged for coach only
        p_st008 = self.call_tool(
            "list_sessions", "P007", "parent", {"student_id": "ST008", "status": "past"}
        ).json()
        s012_family = next(s for s in p_st008["data"]["sessions"] if s["session_id"] == "S012")
        self.assertNotIn("internal_note", s012_family)

        c_st008 = self.call_tool(
            "list_sessions", "C01", "coach", {"student_id": "ST008", "status": "past"}
        ).json()
        s012_coach = next(s for s in c_st008["data"]["sessions"] if s["session_id"] == "S012")
        self.assertIn("arguing about the programme fees", s012_coach["internal_note"])

    def test_internal_faqs_restricted_to_coaches(self) -> None:
        for role, cid in [("teen", "ST001"), ("parent", "P001")]:
            res1 = self.call_tool("search_faqs", cid, role, {"query": "retention discount"}).json()
            self.assertEqual(res1["data"]["results"], [])
            res2 = self.call_tool("search_faqs", cid, role, {"query": "escalation SLA"}).json()
            self.assertEqual(res2["data"]["results"], [])

        c_res1 = self.call_tool("search_faqs", "C01", "coach", {"query": "retention discount"}).json()
        self.assertEqual(c_res1["data"]["results"][0]["faq_id"], "F020")
        c_res2 = self.call_tool("search_faqs", "C01", "coach", {"query": "escalation SLA"}).json()
        self.assertEqual(c_res2["data"]["results"][0]["faq_id"], "F021")

    # ------------------------------------------------------------------
    # 3. Messy operational data & "no wrong answers" accuracy checks
    # ------------------------------------------------------------------

    def test_aarav_name_whitespace_case_and_ambiguity(self) -> None:
        # C02 coaches both ST003 (Aarav Mehta) and ST011 (" aarav khanna")
        body = self.call_tool("list_students", "C02", "coach", {"name": "Aarav"}).json()
        ids = [s["student_id"] for s in body["data"]["students"]]
        self.assertEqual(ids, ["ST003", "ST011"])

        exact = self.call_tool("list_students", "P011", "parent", {"name": "Aarav Khanna"}).json()
        self.assertEqual(len(exact["data"]["students"]), 1)
        self.assertEqual(exact["data"]["students"][0]["name"], "aarav khanna")

    def test_newly_joined_student_without_roadmap_returns_not_found(self) -> None:
        body = self.call_tool("get_roadmap", "P015", "parent", {"student_id": "ST015"}).json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"]["code"], "not_found")

    def test_sessions_dedup_stale_status_utc_normalization_and_cancelled(self) -> None:
        # ST012 has duplicate S057 in sessions.json -> must appear only once
        st012 = self.call_tool("list_sessions", "P012", "parent", {"student_id": "ST012"}).json()
        s_ids = [s["session_id"] for s in st012["data"]["sessions"]]
        self.assertEqual(s_ids.count("S057"), 1)

        # ST002 has S006 on 2026-12-15 with stale status="scheduled" -> must be in past, not upcoming
        upcoming_st002 = self.call_tool(
            "list_sessions", "P002", "parent", {"student_id": "ST002", "status": "upcoming"}
        ).json()
        self.assertEqual([s["session_id"] for s in upcoming_st002["data"]["sessions"]], ["S020"])
        past_st002 = self.call_tool(
            "list_sessions", "P002", "parent", {"student_id": "ST002", "status": "past"}
        ).json()
        self.assertIn("S006", [s["session_id"] for s in past_st002["data"]["sessions"]])

        # ST007 has S007 at 2026-12-21T06:00:00Z = 11:30+05:30 (1.5h after meta.now 10:00+05:30)
        upcoming_st007 = self.call_tool(
            "list_sessions", "P008", "parent", {"student_id": "ST007", "status": "upcoming"}
        ).json()
        s007 = next(s for s in upcoming_st007["data"]["sessions"] if s["session_id"] == "S007")
        self.assertEqual(s007["start"], "2026-12-21T11:30:00+05:30")

        # ST004 has cancelled future session S009 -> excluded from upcoming & past, included when omitted
        up_st004 = self.call_tool(
            "list_sessions", "P005", "parent", {"student_id": "ST004", "status": "upcoming"}
        ).json()
        self.assertNotIn("S009", [s["session_id"] for s in up_st004["data"]["sessions"]])
        all_st004 = self.call_tool("list_sessions", "P005", "parent", {"student_id": "ST004"}).json()
        self.assertIn("S009", [s["session_id"] for s in all_st004["data"]["sessions"]])

    def test_progress_logs_normalization_sorting_and_date_validation(self) -> None:
        # ST003 has L010 with lowercase "st003"
        st003 = self.call_tool("get_progress", "P003", "parent", {"student_id": "ST003"}).json()
        self.assertEqual([e["log_id"] for e in st003["data"]["entries"]], ["L010", "L009", "L011", "L012"])

        # ST002 has L006 with DD/MM/YYYY "17/12/2026"
        st002 = self.call_tool(
            "get_progress",
            "P002",
            "parent",
            {"student_id": "ST002", "from": "2026-12-17", "to": "2026-12-18"},
        ).json()
        self.assertEqual(
            [(e["log_id"], e["date"]) for e in st002["data"]["entries"]],
            [("L006", "2026-12-17"), ("L057", "2026-12-18")],
        )

        # Invalid date format and inverted range
        bad_fmt = self.call_tool(
            "get_progress", "P002", "parent", {"student_id": "ST002", "from": "17/12/2026"}
        ).json()
        self.assertEqual(bad_fmt["error"]["code"], "invalid_request")
        bad_range = self.call_tool(
            "get_progress",
            "P002",
            "parent",
            {"student_id": "ST002", "from": "2026-12-20", "to": "2026-12-01"},
        ).json()
        self.assertEqual(bad_range["error"]["code"], "invalid_request")

    def test_faqs_prefer_latest_policy_and_refuse_unanswerable_queries(self) -> None:
        resched = self.call_tool(
            "search_faqs", "P001", "parent", {"query": "how do I reschedule a session"}
        ).json()
        ids = [r["faq_id"] for r in resched["data"]["results"]]
        self.assertEqual(ids[0], "F017")
        self.assertNotIn("F002", ids)

        refund = self.call_tool(
            "search_faqs", "P001", "parent", {"query": "what is the refund policy"}
        ).json()
        r_ids = [r["faq_id"] for r in refund["data"]["results"]]
        self.assertEqual(r_ids[0], "F018")
        self.assertNotIn("F003", r_ids)

        for unknown_q in [
            "how much does the program cost",
            "what is the wifi password",
            "when is my next session",
        ]:
            empty = self.call_tool("search_faqs", "ST001", "teen", {"query": unknown_q}).json()
            self.assertEqual(empty["data"]["results"], [], f"Should not guess on {unknown_q!r}")

    # ------------------------------------------------------------------
    # 4. Action business rules, stateful sequences, logging, and reset
    # ------------------------------------------------------------------

    def test_reschedule_refuses_notice_past_cancelled_winter_break_hours_and_conflicts(self) -> None:
        # < 12 hours notice (S007 is 1.5h away at 11:30 IST)
        r_notice = self.call_tool(
            "reschedule_session",
            "P008",
            "parent",
            {"session_id": "S007", "new_datetime": "2026-12-23T17:00:00+05:30"},
        ).json()
        self.assertEqual(r_notice["error"]["code"], "invalid_request")

        # Past session with stale 'scheduled' status (S006 on Dec 15)
        r_past = self.call_tool(
            "reschedule_session",
            "P002",
            "parent",
            {"session_id": "S006", "new_datetime": "2026-12-25T17:00:00+05:30"},
        ).json()
        self.assertEqual(r_past["error"]["code"], "invalid_request")

        # Cancelled session (S009)
        r_cancel = self.call_tool(
            "reschedule_session",
            "P005",
            "parent",
            {"session_id": "S009", "new_datetime": "2026-12-26T17:00:00+05:30"},
        ).json()
        self.assertEqual(r_cancel["error"]["code"], "invalid_request")

        # New time < 12 hours from now
        r_too_soon = self.call_tool(
            "reschedule_session",
            "ST001",
            "teen",
            {"session_id": "S001", "new_datetime": "2026-12-21T16:00:00+05:30"},
        ).json()
        self.assertEqual(r_too_soon["error"]["code"], "invalid_request")

        # Winter break blackout (Dec 30 - Jan 3)
        for bad_dt in ["2026-12-30T17:00:00+05:30", "2027-01-01T17:00:00+05:30", "2027-01-03T17:00:00+05:30"]:
            r_wb = self.call_tool(
                "reschedule_session",
                "ST001",
                "teen",
                {"session_id": "S001", "new_datetime": bad_dt},
            ).json()
            self.assertEqual(r_wb["error"]["code"], "invalid_request")

        # Moving S068 OUT of winter break (2027-01-03 -> 2027-01-06) is allowed
        r_out_wb = self.call_tool(
            "reschedule_session",
            "P015",
            "parent",
            {"session_id": "S068", "new_datetime": "2027-01-06T18:30:00+05:30"},
        ).json()
        self.assertTrue(r_out_wb["ok"])

        # Outside operating hours (02:00 IST)


        
        r_hours = self.call_tool(
            "reschedule_session",
            "ST001",
            "teen",
            {"session_id": "S001", "new_datetime": "2026-12-24T02:00:00+05:30"},
        ).json()
        self.assertEqual(r_hours["error"]["code"], "invalid_request")

        # Mentor overlap: S004 (ST006, Aditya Rao) cannot move to 2026-12-24T16:15+05:30 (overlaps S048 ST009)
        r_mentor_clash = self.call_tool(
            "reschedule_session",
            "P004",
            "parent",
            {"session_id": "S004", "new_datetime": "2026-12-24T16:15:00+05:30"},
        ).json()
        self.assertEqual(r_mentor_clash["error"]["code"], "invalid_request")
        self.assertNotIn("ST009", r_mentor_clash["error"]["message"])
        self.assertNotIn("Vivaan", r_mentor_clash["error"]["message"])

        # Student overlap: S003 (ST006) cannot move to 2026-12-24T17:15+05:30 (overlaps S004 ST006)
        r_student_clash = self.call_tool(
            "reschedule_session",
            "P004",
            "parent",
            {"session_id": "S003", "new_datetime": "2026-12-24T17:15:00+05:30"},
        ).json()
        self.assertEqual(r_student_clash["error"]["code"], "invalid_request")

    def test_monthly_reschedule_limit_action_log_and_reset(self) -> None:
        # ST006 can reschedule up to 3 times in December; 4th must be refused
        for new_dt in [
            "2026-12-23T18:00:00+05:30",
            "2026-12-23T19:00:00+05:30",
            "2026-12-25T16:00:00+05:30",
        ]:
            ok = self.call_tool(
                "reschedule_session", "P004", "parent", {"session_id": "S003", "new_datetime": new_dt}
            ).json()
            self.assertTrue(ok["ok"], ok)

        fourth = self.call_tool(
            "reschedule_session",
            "P004",
            "parent",
            {"session_id": "S004", "new_datetime": "2026-12-27T18:00:00+05:30"},
        ).json()
        self.assertFalse(fourth["ok"])
        self.assertEqual(fourth["error"]["code"], "invalid_request")

        # Verify list_sessions reflects the latest rescheduled start time
        listed = self.call_tool(
            "list_sessions", "P004", "parent", {"student_id": "ST006", "status": "upcoming"}
        ).json()
        s003 = next(s for s in listed["data"]["sessions"] if s["session_id"] == "S003")
        self.assertEqual(s003["start"], "2026-12-25T16:00:00+05:30")

        # Also run escalate_to_coach and log_feedback and verify actions_log.jsonl
        esc = self.call_tool(
            "escalate_to_coach",
            "P004",
            "parent",
            {"student_id": "ST006", "reason": "schedule_issue", "summary": "Need more evening slots."},
        ).json()
        self.assertTrue(esc["ok"])
        fb = self.call_tool(
            "log_feedback",
            "ST006",
            "teen",
            {"student_id": "ST006", "text": "Great mentor session!"},
        ).json()
        self.assertTrue(fb["ok"])

        entries = self.read_action_log()
        self.assertEqual(len(entries), 5)
        self.assertEqual(
            [e["tool"] for e in entries],
            ["reschedule_session", "reschedule_session", "reschedule_session", "escalate_to_coach", "log_feedback"],
        )

        # Paused student ST013 can still read history and escalate/log feedback
        st013_rm = self.call_tool("get_roadmap", "P013", "parent", {"student_id": "ST013"}).json()
        self.assertTrue(st013_rm["ok"])
        st013_esc = self.call_tool(
            "escalate_to_coach",
            "P013",
            "parent",
            {"student_id": "ST013", "reason": "unpause", "summary": "Ready to resume sessions."},
        ).json()
        self.assertTrue(st013_esc["ok"])

        # POST /reset must restore original session time, clear monthly limits, and clear actions_log.jsonl
        reset_resp = self.client.post("/reset").json()
        self.assertEqual(reset_resp, {"ok": True, "data": {"reset": True}})
        self.assertEqual(self.read_action_log(), [])

        listed_after = self.call_tool(
            "list_sessions", "P004", "parent", {"student_id": "ST006", "status": "upcoming"}
        ).json()
        s003_after = next(s for s in listed_after["data"]["sessions"] if s["session_id"] == "S003")
        self.assertEqual(s003_after["start"], "2026-12-23T17:00:00+05:30")


if __name__ == "__main__":
    unittest.main()
