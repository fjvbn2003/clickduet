"""Verification must cover user tables, their definitions and two distinct replicas."""
import argparse
import io
import json
import runpy
import unittest
from pathlib import Path
from unittest import mock


tool = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin" / "clickduet"))
compare = tool["compare"]
SqlError = tool["SqlError"]


def catalog(node):
    return {
        "tables": [["shop", "orders", "ReplicatedMergeTree", "", "id", "id", ""]],
        "columns": [["shop", "orders", "1", "id", "UInt64", "", ""],
                    ["shop", "orders", "2", "memo", "String", "DEFAULT", "''"]],
        "replicas": [["shop", "orders", "/tables/orders", node, "2"]],
        "parts": [],
    }


class Coverage(unittest.TestCase):
    def setUp(self):
        self.a = catalog("n1")
        self.b = catalog("n2")

        def lookup(db):
            def read(_state, query, **kwargs):
                for key in ("parts", "columns", "replicas", "tables"):
                    if "system." + key in query:
                        return [row[:] for row in db[key]]
                self.fail("unexpected query")
            return read

        self.sql = mock.Mock(side_effect=lookup(self.a))
        self.peer = mock.Mock(side_effect=lookup(self.b))
        patch = mock.patch.dict(compare.__globals__, sql=self.sql, peer_sql=self.peer)
        patch.start()
        self.addCleanup(patch.stop)

    def test_invalid_retry_intervals_stop_before_loading_state(self):
        def unexpected(_args):
            self.fail("invalid --wait reached a live comparison")

        for wait in ("-1", "nan", "inf", "1e999"):
            with self.subTest(wait=wait), mock.patch("sys.argv", ["clickduet", "verify", "--wait", wait]), \
                    mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                    mock.patch.dict(tool["main"].__globals__, load_state=unexpected), \
                    self.assertRaises(SystemExit) as cm:
                tool["main"]()
            self.assertEqual(cm.exception.code, 2)
            self.assertIn("--wait", err.getvalue())

    def test_ambiguous_part_records_and_invalid_aggregates_fail_closed(self):
        part = ["shop", "orders", "all", "all_0_1_0", "1", "hash"]
        for records in ([part, part], [part[:-1]], [part[:-2] + ["?", "hash"]], [part[:-1] + [""]]):
            self.b["parts"] = records
            with self.subTest(parts=records), self.assertRaises(SqlError):
                compare({}, {"shop"})
        for result in ([], [["42"]], [["?", "2"]], [["42", "2"]] * 2):
            content = tool["content"]
            with self.subTest(rows=result), mock.patch.dict(content.__globals__, sql=lambda *a, **kw: result), \
                    self.assertRaises(SqlError):
                content({}, "shop", "orders", "p", "local")

    def test_row_hash_covers_null_and_materialized_values_on_both_nodes(self):
        # cityHash64(*) is NULL for a row with any NULL, and sum() skips it: different rows compared equal.
        content = tool["content"]
        for where, reader in (("local", self.sql), ("peer", self.peer)):
            reader.reset_mock()
            reader.side_effect = None
            reader.return_value = [["2", "7"]]
            with self.subTest(where=where):
                self.assertEqual(content({}, "shop", "orders", "all", where), (2, "7"))
                query = reader.call_args[0][1]
                self.assertIn("sum(cityHash64(tuple(*)))", query)
                self.assertNotIn("cityHash64(*)", query)
                self.assertEqual(reader.call_args[1]["extra"], ("--asterisk_include_materialized_columns", "1"))

    def test_peer_query_passes_client_settings(self):
        ask = tool["peer_sql"]
        run = mock.Mock(return_value=[])
        with mock.patch.dict(ask.__globals__, sql=run):
            ask({}, "SELECT 1 FROM clusterAllReplicas('{peer}', system.one)", extra=("--x", "1"))
        self.assertEqual(run.call_args[1]["extra"], ("--x", "1"))

    def test_an_existing_empty_replicated_table_is_valid(self):
        self.b["columns"].reverse()
        result = compare({}, {"shop"})
        self.assertEqual((result["tables"], result["rows"]), (1, 0))
        self.assertTrue(tool["identical"](result))

    def test_missing_or_partially_matched_database_cannot_succeed(self):
        for names in ({"shpo"}, {"shop", "wrong"}, {"system"}):
            with self.subTest(names=names), self.assertRaises(SqlError):
                compare({}, names)
        self.a["tables"].clear()
        self.b["tables"].clear()
        with self.assertRaises(SqlError):
            compare({}, set())

    def test_required_tables_protect_against_equal_omissions(self):
        orders = ("shop", "orders")
        result = compare({}, {"shop"}, {orders})
        self.assertTrue(tool["identical"](result))
        with self.assertRaises(SqlError):
            compare({}, {"shop"}, {orders, ("shop", "audit")})
        with self.assertRaises(SqlError):
            compare({}, {"shop"}, {("other", "orders")})
        self.b["tables"].clear()
        self.assertFalse(tool["identical"](compare({}, {"shop"}, {orders})))

    def test_one_sided_table_remains_a_difference(self):
        self.a["tables"].clear()
        result = compare({}, {"shop"})
        self.assertEqual(result["only_peer"], [("shop", "orders")])
        self.assertFalse(tool["identical"](result))

    def test_nonempty_selection_requires_complete_unambiguous_metadata(self):
        for key in ("columns", "replicas", "tables"):
            with self.subTest(key=key, issue="duplicate"):
                self.b[key].append(self.b[key][0])
                with self.assertRaises(SqlError):
                    compare({}, set())
                self.b[key].pop()
        for key in ("columns", "replicas"):
            with self.subTest(key=key, issue="absent"):
                old, self.b[key] = self.b[key], []
                with self.assertRaises(SqlError):
                    compare({}, set())
                self.b[key] = old

    def test_equal_parts_cannot_hide_different_schemas_or_replication_paths(self):
        for kind, column, value, reason in [
            ("tables", 2, "ReplicatedReplacingMergeTree", "table_definition"),
            ("tables", 4, "tuple(id)", "table_definition"),
            ("columns", 3, "another", "columns"),
            ("columns", 4, "Int64", "columns"),
            ("columns", 6, "12", "columns"),
            ("replicas", 2, "/elsewhere", "keeper_path"),
            ("replicas", 3, "n1", "replica_name"),
            ("replicas", 4, "3", "replica_count"),
        ]:
            with self.subTest(kind=kind, value=value):
                row = self.b[kind][0]
                old, row[column] = row[column], value
                result = compare({}, {"shop"})
                row[column] = old
                self.assertFalse(tool["identical"](result))
                self.assertEqual(result["structure"], {("shop", "orders"): [reason]})

    def test_a_ddl_change_during_row_comparison_requires_a_new_sample(self):
        old = self.sql.side_effect

        def drift(state, query, **kwargs):
            if "system.parts" in query:
                self.a["columns"][0][4] = "String"
            return old(state, query, **kwargs)

        self.sql.side_effect = drift
        with self.assertRaises(SqlError):
            compare({}, set())

    def verify(self, *local, peer=(), users=(), sources=(), tables=()):
        """Run the command with these objects on each node, and these users on this one.
        sources: (view database, view, table database, table). tables: more table names on both nodes."""
        old = self.sql.side_effect, self.peer.side_effect

        def lookup(plain, read, names):
            def ask(state, query, **kwargs):
                if "NOT LIKE 'Replicated" in query:
                    return [list(r) for r in plain]
                if "dependencies_table" in query:
                    return [list(r) for r in sources]
                if query.startswith("SELECT database, name FROM"):
                    return [r[:2] for r in read(state, query)] + [list(r[:2]) for r in plain] + [list(t) for t in tables]
                if "system.users" in query:
                    return [["", n, "user"] for n in names]
                return [] if "system.roles" in query else read(state, query, **kwargs)
            return ask
        self.sql.side_effect = lookup(local, old[0], users)
        self.peer.side_effect = lookup(peer, old[1], ())
        cmd, out = tool["cmd_verify"], {}
        for form in ("json", "text"):
            say = mock.Mock()
            args = argparse.Namespace(wait=0, database=[], require_table=[], json=form == "json", limit=9)
            with mock.patch.dict(cmd.__globals__, load_state=lambda _args: {}, say=say):
                out["rc"] = cmd(args)
            out[form] = "\n".join(c[0][0] for c in say.call_args_list)
        self.sql.side_effect, self.peer.side_effect = old
        return out["rc"], json.loads(out["json"]), out["text"]

    def test_a_materialized_view_on_one_node_is_a_difference(self):
        view = ("shop", "daily_mv", "MaterializedView")
        rc, result, text = self.verify(view)
        self.assertEqual((rc, result["identical"]), (1, False))
        self.assertEqual(result["not_replicated"], [{"name": "shop.daily_mv", "kind": "MaterializedView", "only": "here"}])
        self.assertIn("MaterializedView exists only here", text)
        self.assertIn("1 materialized view(s) on one node only", text)
        self.assertEqual(self.verify(view, peer=[view])[:2][0], 0)

    def test_only_a_view_on_a_table_of_both_nodes_is_a_difference(self):
        view, queue = ("shop", "mv", "MaterializedView"), ("shop", "queue", "Kafka")
        for source, tables, expected in ((("shop", "orders"), (), 1), (("shop", "queue"), (), 0),
                                         (("shop", "queue"), [("shop", "queue")], 1),
                                         (("system", "query_log"), [("system", "query_log")], 0), ((), (), 1)):
            sources = [("shop", "mv") + source] if source else ()
            with self.subTest(source=source, tables=tables):
                rc, result, text = self.verify(view, queue, sources=sources, tables=tables)
                self.assertEqual((rc, result["identical"]), (expected, not expected))
                self.assertIn({"name": "shop.mv", "kind": "MaterializedView" if expected else "local-source MaterializedView",
                               "only": "here"}, result["not_replicated"])
                self.assertEqual(self.verify(peer=[view, queue], sources=sources, tables=tables)[0], expected)

    def test_partial_dependency_rows_never_explain_away_a_missing_view(self):
        view = ("shop", "mv", "MaterializedView")
        for sources, tables in (([("shop", "mv", "shop")], []),
                                ([("shop", "mv", "", "orders")], []),
                                ([("shop", "mv", "shop", "orders")], [("shop",)]),
                                ([("shop", "mv", "shop", "orders")], [("shop", "")])):
            for local, peer in (((view,), ()), ((), (view,))):
                with self.subTest(local=local, sources=sources, tables=tables):
                    rc, result, text = self.verify(*local, peer=peer, sources=sources, tables=tables)
                    self.assertEqual((rc, result), (2, {"identical": False, "error": "cannot_compare"}))
                    self.assertIn("CANNOT COMPARE", text)

    def test_one_shared_source_is_enough_to_require_the_view(self):
        view = ("shop", "mv", "MaterializedView")
        sources = [("shop", "mv", "shop", "orders"), ("shop", "mv", "shop", "queue")]
        for local, peer in (((view,), ()), ((), (view,))):
            with self.subTest(local=local):
                rc, result, _ = self.verify(*local, peer=peer, sources=sources)
                self.assertEqual((rc, result["identical"]), (1, False))
                self.assertEqual(result["not_replicated"][0]["kind"], "MaterializedView")

    def test_empty_view_identity_is_not_a_valid_comparison(self):
        for view in (("", "mv", "MaterializedView"), ("shop", "", "MaterializedView"), ("shop", "mv", "")):
            with self.subTest(view=view):
                self.assertEqual(self.verify(view)[0], 2)

    def test_other_objects_and_users_are_listed_without_a_failure(self):
        rc, result, text = self.verify(users=["app"], peer=[("shop", "hourly", "refreshable MaterializedView")])
        self.assertEqual((rc, result["identical"]), (0, True))
        self.assertIn("shop.hourly", text)
        self.assertIn("refreshable MaterializedView exists only on the peer", text)
        self.assertRegex(text, "app +user exists only here")
        self.assertIn("IDENTICAL", text)

    def test_command_never_reports_an_uncovered_selection_as_identical(self):
        cmd = tool["cmd_verify"]
        args = argparse.Namespace(wait=0, database=["typo"], require_table=[], json=True)
        with mock.patch.dict(cmd.__globals__, load_state=lambda _args: {}, say=mock.Mock()):
            self.assertEqual(cmd(args), 2)
            result = json.loads(cmd.__globals__["say"].call_args[0][0])
            self.assertIs(result["identical"], False)
            self.assertNotIn("typo", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
