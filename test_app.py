import io
import json
import unittest
from unittest.mock import patch

from agents import CONTRACT, SAMPLE, InputError, ProviderError, Session, advance, function_node, inspect_code
from app import handle


class ApplicationTests(unittest.TestCase):
    def test_demo_memory_and_stale_turn(self):
        for reply, typ in [("Строки", "str"), ("Целые числа", "int"), ("bool", "bool")]:
            start = handle(dict(mode="demo", source=SAMPLE, context=CONTRACT))
            self.assertEqual(start["state"], "waiting")
            followup = dict(session_id=start["session_id"], turn=0, reply=reply)
            end = handle(followup)
            self.assertIn(f"dict[str, {typ}]", end["result"])
            self.assertTrue(all(end["events"][-2]["checks"].values()))
            self.assertEqual(end["answers"][0]["question"], start["question"])
            with self.assertRaises(InputError):
                handle(followup)

    def test_checker_detects_changed_keyword_defaults_and_nested_code(self):
        code = 'def f(x, /, *args, limit=1, **kwargs):\n    return x + limit'
        draft = '''def f(x: int, /, *args: int, limit: int = 1, **kwargs: int) -> int:
    """Суммирует.

    Args:
        x: Число.
    Returns:
        Сумма.
    """
    return x + limit'''
        self.assertFalse(inspect_code(code, draft)[1])
        for bad in (draft.replace("int = 1", "int = 2"), draft.replace("x + limit", "x - limit"),
                    draft.replace("*args: int", "*args"), draft + "\nside_effect()"):
            self.assertTrue(inspect_code(code, bad)[1])

    def test_bad_program_is_rejected(self):
        with self.assertRaises(InputError):
            function_node("def f(x, x):\n    return x")

    def test_reviewer_returns_reason_and_does_not_publish_failed_draft(self):
        s = Session(SAMPLE, CONTRACT, "live", "test")
        feedbacks = []
        def author(session, feedback):
            feedbacks.append(feedback)
            return {"action": "draft", "code": SAMPLE}, "test"
        advance(s, author)
        self.assertIn("аннотации", str(feedbacks[1]["issues"]))
        self.assertEqual((s.state, s.result), ("rejected", ""))

    def test_router_protocol_and_retry_after_invalid_output(self):
        def response(decision):
            return io.BytesIO(json.dumps({"model":"test/model",
                "choices":[{"message":{"content":decision}}]}).encode())
        ask = response(json.dumps({"action":"ask", "question":"Какого типа x?"}))
        invalid = response("bad format")
        code = 'def twice(x: int) -> int:\n    """Удваивает.\n\n    Args:\n        x: Целое.\n\n    Returns:\n        Удвоенное число.\n    """\n    return 2 * x'
        good = response(json.dumps({"action":"draft", "code":code}))
        with patch("agents.request.urlopen", side_effect=[ask, invalid, good]) as call:
            start = handle(dict(mode="live", model="test/model", source="def twice(x):\n    return 2 * x",
                                key="test-only", context=""))
            followup = dict(session_id=start["session_id"], turn=0, reply="Целое", key="test-only")
            with self.assertRaises(ProviderError):
                handle(followup)
            end = handle(followup)
            outbound = call.call_args.args[0]
            self.assertEqual(outbound.unredirected_hdrs.get("Authorization"), "Bearer test-only")
            self.assertNotIn("Authorization", outbound.headers)
            self.assertNotIn(b"test-only", outbound.data)
            sent = json.loads(outbound.data)
            facts = json.loads(sent["messages"][1]["content"])
            self.assertEqual(facts["clarifications"], [{"question":"Какого типа x?", "answer":"Целое"}])
            self.assertEqual(end["result"], code)
            self.assertNotIn("test-only", json.dumps(end))

    def test_punctuation_in_model_text_and_original_string(self):
        source = 'def separator():\n    return "\u2014"'
        candidate = 'def separator() -> str:\n    """Знак.\n\n    Returns:\n        Исходный знак.\n    """\n    return "\u2014"'
        self.assertFalse(inspect_code(source, candidate)[1])
        self.assertTrue(inspect_code(source, candidate.replace("Исходный знак.", "Результат \u2014 знак."))[1])
        session = Session(source, "", "live", "test")
        advance(session, lambda s, f: ({"action": "ask", "question": "Знак \u2013 строка?"}, "test"))
        self.assertEqual(session.question, "Знак - строка?")


if __name__ == "__main__":
    unittest.main()
