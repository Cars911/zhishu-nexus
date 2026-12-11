import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import archive_handler
import database


class ArchiveInitializationRegressionTests(unittest.TestCase):
    def test_duplicate_archive_id_is_rejected_without_replacing_session(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            archive_root = Path(temporary_directory) / "archive_tmp"
            archive_root.mkdir()
            archive_id = "qa-archive_002"
            original_session = {"created_at": 1, "sentinel": True}
            archive_handler._sessions[archive_id] = original_session
            try:
                with patch.object(archive_handler, "ARCHIVE_TMP", archive_root), patch.object(
                    archive_handler.database, "create_archive", return_value=False
                ), patch.object(archive_handler, "_prune_sessions"):
                    with self.assertRaises(archive_handler.ArchiveError):
                        archive_handler.init_session(
                            archive_id=archive_id,
                            total_chunks=1,
                            chunk_hmacs=["00" * 32],
                            file_hash="a" * 64,
                            header_b64=base64.b64encode(b"x" * 49).decode(),
                            tail_b64=base64.b64encode(b"y" * 32).decode(),
                            user_id="alice",
                            device_id="d",
                        )
                self.assertIs(archive_handler._sessions.get(archive_id), original_session)
            finally:
                archive_handler._sessions.pop(archive_id, None)


class ForumTagCountRegressionTests(unittest.TestCase):
    def test_deleted_posts_are_excluded_from_tag_counts(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            db_path = Path(temporary_directory) / "forum-test.db"
            with patch.object(database, "DB_PATH", db_path), patch.object(
                database, "_SCHEMA_READY", False
            ):
                post = database.create_forum_post(
                    "alice", "title", "content", True, ["regression-tag"]
                )
                conn = database.get_conn()
                try:
                    conn.execute(
                        "UPDATE forum_posts SET status='deleted' WHERE id=?",
                        (post["id"],),
                    )
                    conn.commit()
                finally:
                    conn.close()

                tags = database.list_forum_tags()
                self.assertEqual(
                    next(tag["post_count"] for tag in tags if tag["name"] == "regression-tag"),
                    0,
                )


class ForumListPerformanceRegressionTests(unittest.TestCase):
    def test_post_tags_are_loaded_in_one_query_and_keep_response_shape(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            db_path = Path(temporary_directory) / "forum-list-test.db"
            statements = []
            with patch.object(database, "DB_PATH", db_path), patch.object(
                database, "_SCHEMA_READY", False
            ):
                first = database.create_forum_post(
                    "alice", "first", "body", True, ["z-tag", "a-tag"]
                )
                second = database.create_forum_post(
                    "alice", "second", "body", True, ["only-tag"]
                )
                empty = database.create_forum_post("alice", "empty", "body", True, [])
                original_get_conn = database.get_conn

                def traced_get_conn():
                    conn = original_get_conn()
                    conn.set_trace_callback(statements.append)
                    return conn

                with patch.object(database, "get_conn", side_effect=traced_get_conn):
                    posts = database.list_forum_posts()

            tags_by_id = {post["id"]: post["tags"] for post in posts}
            self.assertEqual(tags_by_id[first["id"]], ["a-tag", "z-tag"])
            self.assertEqual(tags_by_id[second["id"]], ["only-tag"])
            self.assertEqual(tags_by_id[empty["id"]], [])
            tag_selects = [
                sql for sql in statements
                if sql.startswith("SELECT pt.post_id, t.name")
            ]
            self.assertEqual(len(tag_selects), 1)


if __name__ == "__main__":
    unittest.main()
