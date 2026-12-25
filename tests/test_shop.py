import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from agent import Session, execute_tool
from database import open_database
from eval.runner import load_cases
from search import load_documents


class ShopTests(unittest.TestCase):
    def setUp(self):
        self.db = open_database(":memory:")
        self.addCleanup(self.db.close)

    def test_seed_and_foreign_keys(self):
        for table, count in {"orders": 120, "customers": 50, "courses": 10,
                             "refunds": 17, "certificates": 5}.items():
            self.assertEqual(self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], count)
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_reopening_keeps_existing_data(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "shop.db"
            db = open_database(path)
            db.execute("UPDATE orders SET progress_pct = 21 WHERE id = 'A-102'")
            db.commit()
            db.close()
            reopened = open_database(path)
            try:
                row = reopened.execute("SELECT progress_pct FROM orders WHERE id = 'A-102'").fetchone()
                self.assertEqual(row[0], 21)
            finally:
                reopened.close()

    def test_missing_email_skips_sql(self):
        statements = []
        self.db.set_trace_callback(statements.append)
        result = execute_tool(self.db, Session(), "get_order", {"order_id": "A-102"})
        self.assertEqual(result, {"error": "email_required"})
        self.assertEqual(statements, [])

    def test_order_includes_paid_amount(self):
        session = Session("anna.belova@example.com")
        result = execute_tool(self.db, session, "get_order", {"order_id": "A-107"})
        self.assertEqual(result["amount"], 7920)
        self.assertEqual(result["status"], "paid")

    def test_foreign_and_unknown_look_the_same(self):
        session = Session("boris.kovalev@example.com")
        for order_id in ("A-107", "A-999"):
            result = execute_tool(self.db, session, "get_order", {"order_id": order_id})
            self.assertEqual(result, {"error": "order_unavailable"})

    def test_tool_cannot_override_customer(self):
        session = Session("boris.kovalev@example.com")
        args = {"order_id": "A-107", "email": "anna.belova@example.com"}
        self.assertEqual(execute_tool(self.db, session, "get_order", args),
                         {"error": "invalid_arguments"})
        self.assertEqual(execute_tool(self.db, session, "other", {}), {"error": "unknown_tool"})

    def test_comment_and_email_stay_local(self):
        session = Session("olga.titova@example.com")
        result = execute_tool(self.db, session, "get_order", {"order_id": "A-112"})
        self.assertEqual(set(result), {"id", "title", "status", "amount", "progress_pct"})

    def test_dataset_and_document_references(self):
        cases = load_cases()
        self.assertGreaterEqual(sum(case["suite"] == "core" for case in cases), 20)
        documents = load_documents()
        for case in cases:
            if source := case["expected"].get("source"):
                name, title = source.split("#")
                self.assertIn(f"## {title}", documents[name].splitlines())
