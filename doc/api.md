# BRA-DB 登録 API

BRA データを HTTP で BRA-DB に登録する API です。中身は `import_bra_project.py` の取り込み処理そのものなので、取り込みの規則や検査はコマンドラインで実行した場合と同じです。BRA-DB と同じサーバーで動かし、nginx などで TLS を終端する前提です。

## エンドポイント

すべての `/v1/...` は `Authorization: Bearer <token>` が必要です。トークンは呼び出し元ごとに発行し、環境変数 `BRA_API_TOKENS` に `name:token` の形で並べます。取り込み記録（`bradb_import_log.source_path`）には `api:<name>:<アップロードしたファイル名>` が残ります。

| メソッド | パス | 内容 |
|---|---|---|
| GET | `/healthz` | API と DB への接続を確かめます。認証は不要です。 |
| POST | `/v1/imports` | BRA データを取り込みます。`dry_run=true` なら検査だけ行います。 |
| GET | `/v1/projects` | 登録済みプロジェクトの一覧を返します。 |
| GET | `/v1/projects/{project_id}` | 1プロジェクトの登録内容、件数、直近5回の取り込み記録を返します。 |

### POST /v1/imports

`multipart/form-data` で送ります。

`files` には、シートを CSV にした `<project_id>_Project.csv`・`_References.csv`・`_Circuits.csv`・`_Connections.csv`・`_FRG.csv` を送ります。5枚を zip にまとめて1つで送っても、CSV を別々に送ってもかまいません。zip の中のフォルダ構成は問いません。ファイル名の大文字小文字は区別しません。`project_kind=bif` では FRG は不要です。CSV は Template-v2-3 のシートの形（BRA Data Converter の出力と同じ）で、文字コードは UTF-8 です。

フォームの項目は CLI のオプションと同じ意味です。

| 項目 | 必須 | 内容 |
|---|---|---|
| `project_id` | はい | 英数字と `. _ ~` だけを使えます。 |
| `roi_circuit_id` | はい | 対象脳領域の Circuit ID です。 |
| `contributor` | はい | 作成者名です。Project シートに記載があればそちらを優先します。 |
| `tlf` | bra では必須 | TLF の説明です。 |
| `project_kind` | | `bra`（既定）または `bif` です。 |
| `replace` | | `true` で同じ `project_id` のデータを入れ替えます。付けずに登録済みの ID を送ると 409 になります。 |
| `allow_shrink` | | `replace` で Circuit や Connection が減ることを認めます。 |
| `dry_run` | | `true` なら書き込みと整合性チェックまで行った後に ROLLBACK します。DB は変わりません。 |
| `id_format` | | `none`（既定）または `layer_first` です。 |
| `roi_label`・`tlf_label` | | 表示用の短いラベルです。 |
| `cobrac_generated` | | CoBRAC で作ったデータなら `true` にします。 |
| `cultivate_source` | | `HARVEST` または `GRAFT` です。 |

成功すると 200 で次のような JSON を返します。`status` は登録したときは `imported`、検査だけのときは `validated` です。`warnings` には取り込み中に出た警告がそのまま入ります。

```json
{
  "status": "imported",
  "client": "braes",
  "project_id": "ExampleBRA",
  "project_kind": "bra",
  "dry_run": false,
  "replaced": false,
  "counts": {"nodes": 48, "edges": 70, "circuits": 9, "bif_circuits": 12,
             "connections": 19, "references": 47},
  "warnings": [{"level": "WARNING", "message": "..."}],
  "log": [{"level": "INFO", "message": "..."}]
}
```

失敗したときは `{"error": {"code": ..., "message": ...}, "log": [...]}` を返します。失敗した取り込みはすべて ROLLBACK されます。

| ステータス | `code` | 意味 |
|---|---|---|
| 400 | `bad_request`・`bad_upload` | 項目の値やファイルの形が正しくありません。 |
| 401 | `unauthorized` | トークンがないか、正しくありません。 |
| 404 | `not_found` | そのプロジェクトは登録されていません。 |
| 409 | `already_exists` | 登録済みの `project_id` です。入れ直すなら `replace=true` を付けます。 |
| 413 | `too_large` | アップロードが上限を超えています。 |
| 422 | `validation_failed`・`import_failed`・`db_rejected` | 検査に通らなかったか、DB が書き込みを拒否しました。 |
| 503 | `db_unavailable`・`busy`・`not_configured` | DB に繋がらない、別の取り込みが長く続いている、またはトークンが未設定です。 |

取り込みは1件ずつ順に実行します。実行中に届いた依頼は、前の取り込みが終わるまで最大 `BRA_API_IMPORT_WAIT_SEC` 秒待ちます。

### 呼び出し例

```bash
curl -fsS https://bra-api.example.org/v1/imports \
  -H "Authorization: Bearer $BRA_API_TOKEN" \
  -F files=@ExampleBRA.zip \
  -F project_id=ExampleBRA -F roi_circuit_id=ExampleROI \
  -F tlf="対象とする機能の説明" -F contributor="作成者名" \
  -F dry_run=true
```

## サーバーへの設置

### インストーラーを使う（おすすめ）

BRA-DB が動いているサーバーで、次の3つのコマンドを実行します。root 権限が必要です。

```bash
git clone https://github.com/miyamoto9265/BRA-DB.git bra-db-api-src
cd bra-db-api-src
sudo ./deploy/install.sh --db-name bra_db_v4_7
```

インストーラーは次のことを行います。

1. Python の仮想環境を `/opt/bra-db-api` に作り、必要なパッケージを入れます。
2. 書き込み用の DB アカウント `bra_api_writer` を作り、BRA-DB のテーブルと AGE のグラフに書き込む権限を与えます。パスワードは自動で作ります。
3. 設定ファイル `/etc/bra-db-api.env`（権限 600）を作り、呼び出し元 `braes` 用のトークンを発行します。
4. systemd のサービス `bra-db-api` を登録して起動し、DB に繋がることを確かめます。API は `127.0.0.1:8080` で待ち受けます。
5. 最後に、発行したトークンを一度だけ表示します。

外から HTTPS で使えるようにするには、nginx と certbot を入れたうえで `--domain` と `--email` を付けて実行します。インストーラーが nginx の設定と証明書の取得まで行います。そのあと、パケットフィルターで 443 番と 80 番を開けてください。

```bash
sudo apt install nginx certbot python3-certbot-nginx
sudo ./deploy/install.sh --db-name bra_db_v4_7 --domain bra-api.example.org --email admin@example.org
```

更新するときは、`git pull` してから同じコマンドをもう一度実行します。DB のパスワードとトークンは変わりません。オプションの一覧は `./deploy/install.sh --help` で確認できます。

前提として、PostgreSQL で AGE が読み込まれている必要があります（`shared_preload_libraries = 'age'`）。これはコマンドラインで取り込む場合と同じ条件です。グラフのラベルがまだ1つもない新しい DB では、最初の取り込みだけはグラフの所有者で行ってください。

### 手で設置する

インストーラーを使わない場合は、次の例を参考にしてください。

- 依存パッケージ: [api/requirements_api.txt](../api/requirements_api.txt)
- 書き込み用アカウント: [deploy/grant_api_writer.sql](../deploy/grant_api_writer.sql)
- 設定ファイル: [api/.env.example](../api/.env.example)
- systemd: [deploy/bra-db-api.service](../deploy/bra-db-api.service)
- nginx: [deploy/nginx-bra-db-api.conf](../deploy/nginx-bra-db-api.conf)

## テスト

DB を使わないテストは次のコマンドで動きます。

```bash
python -m pip install httpx pytest
python -m pytest test_scripts/test_api.py
```

DB を使うテストは、テスト用の空の BRA-DB を指定したときだけ動きます。`APITEST_` で始まるプロジェクトを書き込み、削除しないので、本番の DB には向けないでください。

```bash
BRA_API_TEST_DB=1 BRA_DB_NAME=bra_db_test BRA_DB_USER=... BRA_DB_PASSWORD=... \
  python -m pytest test_scripts/test_api.py
```
