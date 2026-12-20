"""api/app.py（BRA-DB 登録 API）のテスト。

DB を使わないテストはそのまま動く:
    python -m pytest test_scripts/test_api.py

DB を使うテストは、空の BRA-DB（DDL とマイグレーションを適用済み）を用意し、
接続先を環境変数で与えたときだけ動く。このテストは指定した DB に
APITEST_ で始まるプロジェクトを書き込み、最後に削除しない。本番 DB には向けないこと。
    BRA_API_TEST_DB=1 BRA_DB_HOST=localhost BRA_DB_NAME=bra_db_test \\
    BRA_DB_USER=... BRA_DB_PASSWORD=... python -m pytest test_scripts/test_api.py
"""

import csv
import io
import os
import sys
import unittest
import uuid
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from api import app as api_app  # noqa: E402
import import_bra_project as importer  # noqa: E402

TOKEN = "test-token-0123456789abcdef"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


# =============================================================================
# テンプレート（Template-v2-3）形式の小さな CSV 一式
# =============================================================================

def _csv(rows) -> bytes:
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return buf.getvalue().encode("utf-8")


def _project_sheet(pid, n_ref, n_cir, n_con, n_frg) -> bytes:
    return _csv([
        ["Contributor", "Project ID", "List of contributors", "Description", "BRA version"],
        ["Test User", pid, "Test User", "API test project", "Template-v2-3.bra"],
        ["", "", "", "", ""],
        ["Sheet Name", "Review End Line", "", "", ""],
        ["References", n_ref + 1, "", "", ""],
        ["Circuits", n_cir + 1, "", "", ""],
        ["Connections", n_con + 1, "", "", ""],
        ["FRG", n_frg + 1, "", "", ""],
    ])


REF_HEADER = ["Reference ID", "Doc. Link", "BibTex link", "DOI", "BibTex",
              "Litterature type", "Type", "Authors", "Title", "Journal names",
              "Alternative URL", "Contributor", "Project ID"]
CIR_HEADER = ["Circuit ID", "Source of ID", "Names", "DHBA: graph_order",
              *[f"pad{i}" for i in range(14)], "Sub-Circuits", "Super Class", "Uniform",
              "Transmitter", "Modulation Type", "Size", "Output Semantics (0)",
              "Physiological Data", "Comments", "Contributor", "Project ID"]
CON_HEADER = ["Sender Circuit ID (sCID)", "sCID relation", "Notation of sCID in Literature",
              "Receiver Circuit ID (rCID)", "rCID relation", "Notation of rCID in Literature",
              "Size", "Comments", "Reference ID", "Taxon", "Measurement method",
              "Pointers on literature", "Pointers on figure", "In-depth literature",
              "Contributor", "Project ID"]
FRG_BODY = ["Node ID", "Subnodes", "Circuit ID", "Projected Circuits", "Region Category",
            "Interface", "Implementation", "Capability&Mechanism",
            "Implementation of Uniform Circuit", "Requirements Realization by Interface",
            "Requirements", "Output Semantics", "Comments"]
FRG_HEADER = [f"pre{i}" for i in range(importer.FRG_BODY_START)] + FRG_BODY


def _circuit(cid, names, sub="", uniform="TRUE", pid=""):
    row = [cid, "makeshift", names, ""] + [""] * 14
    row += [sub, "", uniform, "Glutamate", "Excitatory", "", "", "", "test", "Test User", pid]
    return row


def bif_sheets(pid, a, b):
    """BIF のみのプロジェクト（Circuit 2つと Connection 1本）。"""
    refs = [["Test2026", "", "", f"10.0000/{pid.lower()}", "", "Original", "", "Test",
             "A test paper", "J Test", "", "Test User", pid]]
    cirs = [_circuit(a, "Region A", pid=pid), _circuit(b, "Region B", pid=pid)]
    cons = [[a, "=", a, b, "=", b, "", "A projects to B", "Test2026", "Mouse",
             "Tracing", "", "", "", "Test User", pid]]
    return {
        "Project": _project_sheet(pid, len(refs), len(cirs), len(cons), 0),
        "References": _csv([REF_HEADER, *refs]),
        "Circuits": _csv([CIR_HEADER, *cirs]),
        "Connections": _csv([CON_HEADER, *cons]),
    }


def bra_sheets(pid, a, b):
    """上の BIF を使う BRA プロジェクト（FRG 3ノード）。"""
    refs = []
    cirs = [_circuit(f"ROI_{pid}", "ROI", sub=f"{a};{b}", uniform="FALSE", pid=pid)]
    cons = []

    def frg(node_id, sub="", circuit="", cap=""):
        body = {k: "" for k in FRG_BODY}
        body.update({"Node ID": node_id, "Subnodes": sub, "Circuit ID": circuit,
                     "Capability&Mechanism": cap})
        return [""] * importer.FRG_BODY_START + [body[k] for k in FRG_BODY]

    nodes = [
        frg("R.Root", sub="C.Step;U.A", cap="Do the task"),
        frg("C.Step", sub="U.B", cap="A step"),
        frg("U.A", circuit=a),
        frg("U.B", circuit=b),
    ]
    return {
        "Project": _project_sheet(pid, len(refs), len(cirs), len(cons), len(nodes)),
        "References": _csv([REF_HEADER, *refs]),
        "Circuits": _csv([CIR_HEADER, *cirs]),
        "Connections": _csv([CON_HEADER, *cons]),
        "FRG": _csv([FRG_HEADER, *nodes]),
    }


def as_zip(pid, sheets, folder="") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for sheet, data in sheets.items():
            zf.writestr(f"{folder}{pid}_{sheet}.csv", data)
    return buf.getvalue()


def form(pid, kind="bra", **extra):
    data = {"project_id": pid, "roi_circuit_id": f"ROI_{pid}", "contributor": "Test User",
            "project_kind": kind}
    if kind == "bra":
        data["tlf"] = "Test TLF"
    data.update({k: str(v).lower() if isinstance(v, bool) else v for k, v in extra.items()})
    return data


class _EnvMixin:
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"BRA_API_TOKENS": f"tester:{TOKEN}"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(api_app.app)


# =============================================================================
# DB を使わないテスト
# =============================================================================

class TestAuth(_EnvMixin, unittest.TestCase):
    def test_missing_token_is_rejected(self):
        r = self.client.get("/v1/projects")
        self.assertEqual(r.status_code, 401)

    def test_wrong_token_is_rejected(self):
        r = self.client.get("/v1/projects", headers={"Authorization": "Bearer nope-nope-nope-nope"})
        self.assertEqual(r.status_code, 401)

    def test_unconfigured_tokens_refuse_everything(self):
        with mock.patch.dict(os.environ, {"BRA_API_TOKENS": ""}):
            r = self.client.get("/v1/projects", headers=AUTH)
        self.assertEqual(r.status_code, 503)

    def test_short_token_in_config_is_an_error(self):
        with mock.patch.dict(os.environ, {"BRA_API_TOKENS": "x:short"}):
            with self.assertRaises(RuntimeError):
                api_app.api_tokens()


class TestUploadParsing(_EnvMixin, unittest.TestCase):
    PID = "UnitProj"

    def post(self, files, **extra):
        return self.client.post("/v1/imports", headers=AUTH, data=form(self.PID, **extra),
                                files=files)

    def test_missing_sheet_is_reported(self):
        sheets = bra_sheets(self.PID, "A", "B")
        del sheets["FRG"]
        r = self.post([("files", ("x.zip", as_zip(self.PID, sheets), "application/zip"))])
        self.assertEqual(r.status_code, 400)
        self.assertIn(f"{self.PID}_FRG.csv", r.json()["error"]["message"])

    def test_bra_requires_tlf(self):
        data = form(self.PID)
        del data["tlf"]
        r = self.client.post("/v1/imports", headers=AUTH, data=data,
                             files=[("files", ("x.zip", b"", "application/zip"))])
        self.assertEqual(r.status_code, 400)

    def test_bad_project_id_is_rejected(self):
        data = form("bad/id")
        r = self.client.post("/v1/imports", headers=AUTH, data=data,
                             files=[("files", ("x.zip", b"", "application/zip"))])
        self.assertEqual(r.status_code, 400)

    def test_unrelated_csv_name_is_rejected(self):
        r = self.post([("files", ("other.csv", b"a,b\n", "text/csv"))])
        self.assertEqual(r.status_code, 400)

    def test_broken_zip_is_rejected(self):
        r = self.post([("files", ("x.zip", b"not a zip", "application/zip"))])
        self.assertEqual(r.status_code, 400)

    def test_duplicate_sheet_is_rejected(self):
        sheets = bra_sheets(self.PID, "A", "B")
        files = [("files", ("x.zip", as_zip(self.PID, sheets), "application/zip")),
                 ("files", (f"{self.PID}_FRG.csv", sheets["FRG"], "text/csv"))]
        r = self.post(files)
        self.assertEqual(r.status_code, 400)

    def test_upload_over_limit_is_rejected(self):
        with mock.patch.dict(os.environ, {"BRA_API_MAX_UPLOAD_MB": "0"}):
            r = self.post([("files", (f"{self.PID}_FRG.csv", b"x", "text/csv"))])
        self.assertEqual(r.status_code, 413)

    def test_zip_in_subfolder_and_loose_csvs_reach_importer(self):
        sheets = bra_sheets(self.PID, "A", "B")
        frg = sheets.pop("FRG")
        files = [("files", ("set.zip", as_zip(self.PID, sheets, folder="deep/dir/"), "application/zip")),
                 ("files", (f"{self.PID.lower()}_frg.csv", frg, "text/csv"))]
        seen = {}

        def fake_import(args, cfg):
            seen["files"] = sorted(os.listdir(args.dir))
            seen["args"] = args
            importer.logger.warning("sample warning")
            return {"project_id": args.project_id, "dry_run": args.dry_run,
                    "replaced": args.replace, "project_kind": "bra", "counts": {}}

        with mock.patch.object(api_app.importer, "import_project", side_effect=fake_import), \
                mock.patch.object(api_app, "_connect") as conn:
            conn.return_value.cursor.return_value.__enter__.return_value.fetchone.return_value = None
            r = self.post(files, dry_run=True)
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["status"], "validated")
        self.assertEqual(body["client"], "tester")
        self.assertEqual(body["warnings"], [{"level": "WARNING", "message": "sample warning"}])
        self.assertEqual(seen["files"], sorted(f"{self.PID}_{s}.csv" for s in api_app.SHEETS))
        self.assertTrue(seen["args"].source_label.startswith("api:tester:set.zip"))
        self.assertTrue(seen["args"].dry_run)

    def test_existing_project_without_replace_is_conflict(self):
        sheets = bra_sheets(self.PID, "A", "B")
        with mock.patch.object(api_app.importer, "import_project") as imp, \
                mock.patch.object(api_app, "_connect") as conn:
            conn.return_value.cursor.return_value.__enter__.return_value.fetchone.return_value = (1,)
            r = self.post([("files", ("x.zip", as_zip(self.PID, sheets), "application/zip"))])
        self.assertEqual(r.status_code, 409)
        imp.assert_not_called()

    def test_validation_error_becomes_422(self):
        sheets = bra_sheets(self.PID, "A", "B")
        with mock.patch.object(api_app.importer, "import_project",
                               side_effect=ValueError("バリデーションエラー: x")), \
                mock.patch.object(api_app, "_connect") as conn:
            conn.return_value.cursor.return_value.__enter__.return_value.fetchone.return_value = None
            r = self.post([("files", ("x.zip", as_zip(self.PID, sheets), "application/zip"))])
        self.assertEqual(r.status_code, 422)
        self.assertEqual(r.json()["error"]["code"], "validation_failed")
        # 失敗してもロックは解放される
        self.assertTrue(api_app._import_lock.acquire(blocking=False))
        api_app._import_lock.release()


# =============================================================================
# DB を使うテスト
# =============================================================================

@unittest.skipUnless(os.environ.get("BRA_API_TEST_DB") == "1", "BRA_API_TEST_DB=1 のときだけ実行")
class TestWithDatabase(_EnvMixin, unittest.TestCase):
    def test_full_flow(self):
        tag = uuid.uuid4().hex[:8]
        bif, bra = f"APITEST_BIF_{tag}", f"APITEST_BRA_{tag}"
        a, b = f"T{tag}A", f"T{tag}B"

        def post(pid, sheets, **extra):
            kind = "bif" if pid == bif else "bra"
            return self.client.post(
                "/v1/imports", headers=AUTH, data=form(pid, kind=kind, **extra),
                files=[("files", ("set.zip", as_zip(pid, sheets), "application/zip"))])

        self.assertEqual(self.client.get("/healthz").json()["db"], "ok")

        r = post(bif, bif_sheets(bif, a, b))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "imported")

        # 検証のみ: 成功を返すが DB には残らない
        r = post(bra, bra_sheets(bra, a, b), dry_run=True)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "validated")
        self.assertEqual(self.client.get(f"/v1/projects/{bra}", headers=AUTH).status_code, 404)

        r = post(bra, bra_sheets(bra, a, b))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["counts"]["nodes"], 4)
        self.assertEqual(r.json()["counts"]["bif_circuits"], 2, r.text)

        r = post(bra, bra_sheets(bra, a, b))
        self.assertEqual(r.status_code, 409, r.text)

        r = post(bra, bra_sheets(bra, a, b), replace=True)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["replaced"])

        detail = self.client.get(f"/v1/projects/{bra}", headers=AUTH).json()
        self.assertEqual(detail["counts"]["nodes"], 4)
        self.assertTrue(detail["imports"][0]["source_path"].startswith("api:tester:"))
        listed = [p["project_id"] for p in self.client.get("/v1/projects", headers=AUTH).json()["projects"]]
        self.assertIn(bif, listed)
        self.assertIn(bra, listed)

    def test_invalid_frg_is_rejected_and_nothing_is_written(self):
        tag = uuid.uuid4().hex[:8]
        bra = f"APITEST_BAD_{tag}"
        sheets = bra_sheets(bra, f"T{tag}A", f"T{tag}B")
        # 同じ Node ID を2回書いた FRG（バリデーションエラーになる）
        lines = sheets["FRG"].decode().splitlines()
        sheets["FRG"] = ("\n".join(lines + [lines[1]]) + "\n").encode()
        sheets["Project"] = _project_sheet(bra, 0, 1, 0, 5)
        r = self.client.post(
            "/v1/imports", headers=AUTH, data=form(bra),
            files=[("files", ("set.zip", as_zip(bra, sheets), "application/zip"))])
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(r.json()["error"]["code"], "validation_failed")
        self.assertEqual(self.client.get(f"/v1/projects/{bra}", headers=AUTH).status_code, 404)


if __name__ == "__main__":
    unittest.main()
