"""ACE acceptance tests for `026-database` (`D:/autostack/auto-database`).

Exercises the real `auto-ui-tool --internal-vm-exec-ace` package lane:
- opening a real temporary SQLite DB file via in-process `/api/db/*` (`db_open`, `db_objects`, `db_columns`, `db_table_data`)
- schema tab inspection (`WSelectTab:schema`), read-only SQL query execution (`WSetSql`, `WRunSql`), and write-query guard refusal
- missing DB file error (`st_open_err`) without connecting
- multi-instance state isolation and negative `AUTO_UI_ENGINE=vm` refusal
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
APP_ENTRY = REPO_ROOT / "src" / "front" / "app.at"
DEFAULT_TOOL = pathlib.Path(
    r"D:\autostack\plan-artifacts\plan-064\auto-os\build\debug\auto-ui-tool.exe"
)


def resolve_tool_bin() -> pathlib.Path:
    env_bin = os.environ.get("AUTO_UI_ACE_BIN") or os.environ.get("AUTO_UI_TOOL_BIN")
    if env_bin:
        p = pathlib.Path(env_bin)
        if not p.is_file():
            raise FileNotFoundError(f"AUTO_UI_TOOL_BIN not found: {p}")
        return p
    if DEFAULT_TOOL.is_file():
        return DEFAULT_TOOL
    raise FileNotFoundError(
        f"auto-ui-tool.exe not found at {DEFAULT_TOOL}; set AUTO_UI_TOOL_BIN"
    )


def create_sample_sqlite_db(path: pathlib.Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT NOT NULL, role TEXT)"
        )
        conn.execute(
            "INSERT INTO users (id, name, role) VALUES (1, 'Alice', 'admin'), (2, 'Bob', 'user')"
        )
        conn.commit()
    finally:
        conn.close()


def package_states(ev: dict, instance: int = 0) -> dict:
    sessions = ev.get("sessions") or []
    if not sessions:
        raise AssertionError("evidence missing sessions")
    pkg = sessions[0].get("package_states") or []
    if instance >= len(pkg):
        raise AssertionError(f"missing package_states[{instance}] (len={len(pkg)})")
    return dict(pkg[instance])


def run_ace_database(
    *,
    script: str = "",
    hold_ms: int = 15000,
    min_frames: int = 4,
    tick_ms: int = 100,
    instances: int = 1,
    engine: str = "ace",
    expect_ok: bool = True,
) -> tuple[subprocess.CompletedProcess[str], dict | None]:
    tool = resolve_tool_bin()
    tmp_dir = pathlib.Path(tempfile.mkdtemp(prefix="auto-database-ace-"))
    ev_path = tmp_dir / "evidence.json"
    try:
        env = os.environ.copy()
        env["AUTO_UI_ENGINE"] = engine
        env["AUTO_UI_EVIDENCE_PATH"] = str(ev_path)
        env["AUTO_UI_HOLD_MS"] = str(hold_ms)
        env["AUTO_UI_MIN_FRAMES"] = str(min_frames)
        env["AUTO_UI_TICK_INTERVAL_MS"] = str(tick_ms)
        env["AUTO_UI_INSTANCES"] = str(instances)
        if script:
            env["AUTO_UI_SCRIPT"] = script
        else:
            env.pop("AUTO_UI_SCRIPT", None)

        res = subprocess.run(
            [str(tool), "--internal-vm-exec-ace", str(APP_ENTRY)],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        if expect_ok and res.returncode != 0:
            raise AssertionError(
                f"auto-ui-tool failed (rc={res.returncode})\n"
                f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
            )
        ev = (
            json.loads(ev_path.read_text(encoding="utf-8"))
            if ev_path.is_file()
            else None
        )
        return res, ev
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


class AutoDatabaseAceAcceptanceTests(unittest.TestCase):
    def test_01_open_sqlite_schema_and_readonly_sql_query(self) -> None:
        tmp_dir = pathlib.Path(tempfile.mkdtemp(prefix="auto-db-fixture-"))
        db_path = tmp_dir / "sample.db"
        try:
            create_sample_sqlite_db(db_path)
            db_posix = db_path.as_posix()
            res, ev = run_ace_database(
                script=(
                    f"1:send:0:WPathInput:{db_posix},"
                    "2:send:0:WOpenDb,"
                    "25:send:0:WSelectTab:schema,"
                    "35:send:0:WSelectTab:sql,"
                    "36:send:0:WSetSql:SELECT * FROM users ORDER BY id,"
                    "37:send:0:WRunSql"
                ),
                hold_ms=30000,
                min_frames=45,
                tick_ms=100,
            )
            combined = res.stdout + "\n" + res.stderr
            self.assertIn("/api/db/open", combined)
            self.assertIsNotNone(ev)
            self.assertEqual(ev.get("errors"), [])
            s0 = package_states(ev, 0)
            self.assertTrue(s0.get("st_connected"))
            self.assertEqual(s0.get("st_activeTable"), "users")
            self.assertEqual(s0.get("st_table_count"), 1)
            self.assertEqual(s0.get("st_activeTab"), "sql")
            self.assertIn("CREATE TABLE", s0.get("st_schemaDdl", ""))
            self.assertEqual(s0.get("st_sqlErr"), "")
            self.assertEqual(s0.get("st_sqlStatus"), "success")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_02_missing_db_and_write_sql_guard(self) -> None:
        tmp_dir = pathlib.Path(tempfile.mkdtemp(prefix="auto-db-neg-"))
        db_path = tmp_dir / "guard.db"
        missing_path = (tmp_dir / "does_not_exist.db").as_posix()
        try:
            create_sample_sqlite_db(db_path)
            db_posix = db_path.as_posix()
            _, ev_missing = run_ace_database(
                script=f"1:send:0:WPathInput:{missing_path},2:send:0:WOpenDb",
                hold_ms=15000,
                min_frames=8,
                tick_ms=100,
            )
            self.assertIsNotNone(ev_missing)
            s_miss = package_states(ev_missing, 0)
            self.assertFalse(s_miss.get("st_connected"))
            self.assertNotEqual(s_miss.get("st_open_err", ""), "")

            _, ev_write = run_ace_database(
                script=(
                    f"1:send:0:WPathInput:{db_posix},"
                    "2:send:0:WOpenDb,"
                    "25:send:0:WSelectTab:sql,"
                    "26:send:0:WSetSql:DELETE FROM users WHERE id = 1,"
                    "27:send:0:WRunSql"
                ),
                hold_ms=30000,
                min_frames=35,
                tick_ms=100,
            )
            self.assertIsNotNone(ev_write)
            s_wr = package_states(ev_write, 0)
            self.assertNotEqual(s_wr.get("st_sqlErr", ""), "")
            self.assertNotEqual(s_wr.get("st_sqlErr", ""), "未打开数据库")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_03_multi_instance_isolation(self) -> None:
        _, ev = run_ace_database(
            script="1:send:1:WSelectTab:sql,2:send:1:WSetSql:SELECT 1",
            hold_ms=30000,
            min_frames=6,
            tick_ms=100,
            instances=2,
        )
        self.assertIsNotNone(ev)
        s0 = package_states(ev, 0)
        s1 = package_states(ev, 1)
        self.assertEqual(s0.get("st_activeTab"), "data")
        self.assertEqual(s0.get("st_sqlInput"), "")
        self.assertEqual(s1.get("st_activeTab"), "sql")
        self.assertEqual(s1.get("st_sqlInput"), "SELECT 1")

    def test_04_vm_engine_refusal(self) -> None:
        res, _ = run_ace_database(
            hold_ms=2000,
            min_frames=2,
            engine="vm",
            expect_ok=False,
        )
        self.assertNotEqual(res.returncode, 0)


if __name__ == "__main__":
    unittest.main()
