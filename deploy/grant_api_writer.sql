-- 登録 API 用の書き込みアカウントの例。DB 管理者が実行する。
-- パスワードは psql の変数で渡す:
--   psql -d bra_db_v4_7 -v pw="'...'" -f deploy/grant_api_writer.sql
-- 取り込み処理は ag_catalog / public の BRA-DB テーブルと bradb_graph（AGE）に書き込む。

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bra_api_writer') THEN
        CREATE ROLE bra_api_writer LOGIN;
    END IF;
END $$;
ALTER ROLE bra_api_writer PASSWORD :pw;
ALTER ROLE bra_api_writer SET search_path = ag_catalog, "$user", public;

GRANT CONNECT ON DATABASE :"DBNAME" TO bra_api_writer;
GRANT USAGE ON SCHEMA ag_catalog, public, bradb_graph TO bra_api_writer;

-- BRA-DB の本体テーブル（ag_catalog または public にある）
DO $$
DECLARE t record;
BEGIN
    FOR t IN
        SELECT schemaname, tablename FROM pg_tables
        WHERE tablename LIKE 'bradb\_%' AND schemaname IN ('ag_catalog', 'public')
    LOOP
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %I.%I TO bra_api_writer',
                       t.schemaname, t.tablename);
    END LOOP;
END $$;
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA ag_catalog, public TO bra_api_writer;

-- AGE のグラフ（ラベルの追加に備えて CREATE も付ける）
GRANT SELECT ON ag_catalog.ag_graph, ag_catalog.ag_label TO bra_api_writer;
GRANT CREATE ON SCHEMA bradb_graph TO bra_api_writer;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA bradb_graph TO bra_api_writer;
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA bradb_graph TO bra_api_writer;
