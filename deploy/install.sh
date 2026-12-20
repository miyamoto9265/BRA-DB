#!/usr/bin/env bash
# =============================================================================
# BRA-DB 登録 API のインストーラー
#
# BRA-DB と同じサーバー（Ubuntu / Debian）で、root で実行する。
# リポジトリを取得したディレクトリから:
#   sudo ./deploy/install.sh --db-name bra_db_v4_7
#
# HTTPS で公開する場合（nginx と certbot が入っていること）:
#   sudo ./deploy/install.sh --db-name bra_db_v4_7 \
#        --domain bra-api.example.org --email admin@example.org
#
# 2回目以降の実行は更新として動く。設定ファイル（DB パスワードとトークン）は
# そのまま残し、コードと依存パッケージを入れ直してサービスを再起動する。
# =============================================================================
set -euo pipefail

INSTALL_DIR=/opt/bra-db-api
ENV_FILE=/etc/bra-db-api.env
SERVICE_NAME=bra-db-api
SERVICE_USER=bradb-api
DB_NAME=""
DB_USER=bra_api_writer
DB_HOST=localhost
DB_PORT=5432
CLIENT_NAME=braes
PORT=8080
DOMAIN=""
EMAIL=""
CREATE_DB_USER=1
PYTHON=${PYTHON:-python3}

usage() {
    cat <<'EOF'
使い方: sudo ./deploy/install.sh --db-name <DB名> [オプション]

  --db-name NAME        登録先の BRA-DB（必須。例: bra_db_v4_7）
  --db-user NAME        API が使う書き込み用アカウント（既定: bra_api_writer）
  --db-host HOST        DB のホスト（既定: localhost）
  --db-port PORT        DB のポート（既定: 5432）
  --skip-db-user        アカウントを作らない（既存のアカウントを使う。
                        パスワードは環境変数 BRA_DB_PASSWORD で渡す）
  --client NAME         最初に発行するトークンの名前（既定: braes）
  --port PORT           API が待ち受けるローカルのポート（既定: 8080）
  --domain DOMAIN       nginx で HTTPS 公開するドメイン（省略時は nginx を触らない）
  --email EMAIL         certbot に登録するメールアドレス（--domain と一緒に使う）
  --install-dir DIR     設置先（既定: /opt/bra-db-api）
  -h, --help            この説明
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --db-name)      DB_NAME="$2"; shift 2 ;;
        --db-user)      DB_USER="$2"; shift 2 ;;
        --db-host)      DB_HOST="$2"; shift 2 ;;
        --db-port)      DB_PORT="$2"; shift 2 ;;
        --skip-db-user) CREATE_DB_USER=0; shift ;;
        --client)       CLIENT_NAME="$2"; shift 2 ;;
        --port)         PORT="$2"; shift 2 ;;
        --domain)       DOMAIN="$2"; shift 2 ;;
        --email)        EMAIL="$2"; shift 2 ;;
        --install-dir)  INSTALL_DIR="$2"; shift 2 ;;
        -h|--help)      usage; exit 0 ;;
        *) echo "不明なオプション: $1" >&2; usage >&2; exit 2 ;;
    esac
done

step() { printf '\n==> %s\n' "$*"; }
fail() { printf '\nエラー: %s\n' "$*" >&2; exit 1; }
gen_secret() { "$PYTHON" -c 'import secrets; print(secrets.token_urlsafe(32))'; }

[ "$(id -u)" -eq 0 ] || fail "root で実行してください（sudo ./deploy/install.sh ...）"
[ -n "$DB_NAME" ] || { usage >&2; fail "--db-name を指定してください"; }
[[ "$DB_NAME" =~ ^[A-Za-z0-9_]+$ ]] || fail "--db-name に使えない文字があります"
[[ "$DB_USER" =~ ^[A-Za-z0-9_]+$ ]] || fail "--db-user に使えない文字があります"
[[ "$CLIENT_NAME" =~ ^[A-Za-z0-9_.-]+$ ]] || fail "--client に使えない文字があります"
[[ "$PORT" =~ ^[0-9]+$ ]] || fail "--port は数字で指定してください"
if [ -n "$DOMAIN" ]; then
    [[ "$DOMAIN" =~ ^[A-Za-z0-9.-]+$ ]] || fail "--domain に使えない文字があります"
fi

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[ -f "$SRC_DIR/api/app.py" ] && [ -f "$SRC_DIR/import_bra_project.py" ] \
    || fail "リポジトリの中の deploy/install.sh を実行してください（$SRC_DIR に api/app.py がありません）"

# -----------------------------------------------------------------------------
step "事前の確認"
command -v "$PYTHON" >/dev/null || fail "python3 がありません（apt install python3）"
"$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' \
    || fail "Python 3.9 以上が必要です"
"$PYTHON" -m venv --help >/dev/null 2>&1 \
    || fail "python3-venv がありません（apt install python3-venv）"
command -v psql >/dev/null || fail "psql がありません"
command -v systemctl >/dev/null || fail "systemd がありません"

psql_admin() {
    # DB 管理者（postgres）として実行する
    if [ "$DB_HOST" = "localhost" ] || [ "$DB_HOST" = "127.0.0.1" ]; then
        (cd / && sudo -u postgres psql -X -q -v ON_ERROR_STOP=1 -p "$DB_PORT" "$@")
    else
        fail "--db-host が localhost 以外のときは --skip-db-user を付け、アカウントは別途作成してください"
    fi
}

if [ "$CREATE_DB_USER" -eq 1 ]; then
    psql_admin -d "$DB_NAME" -Atc "SELECT 1" >/dev/null \
        || fail "DB $DB_NAME に postgres として接続できません"
    preload=$(psql_admin -d "$DB_NAME" -Atc "SHOW shared_preload_libraries")
    case ",${preload// /}," in
        *,age,*) ;;
        *) echo "注意: shared_preload_libraries に age がありません（現在: '$preload'）。"
           echo "      取り込みでグラフに書き込めない場合は postgresql.conf に追加して再起動してください。" ;;
    esac
    psql_admin -d "$DB_NAME" -Atc "SELECT 1 FROM pg_namespace WHERE nspname = 'bradb_graph'" \
        | grep -q 1 || fail "DB $DB_NAME に bradb_graph（AGE グラフ）がありません。BRA-DB の DDL を先に適用してください"
fi
echo "OK"

# -----------------------------------------------------------------------------
step "サービス用ユーザー $SERVICE_USER"
if id "$SERVICE_USER" >/dev/null 2>&1; then
    echo "既にあります"
else
    useradd --system --home-dir "$INSTALL_DIR" --shell /usr/sbin/nologin "$SERVICE_USER"
    echo "作成しました"
fi

# -----------------------------------------------------------------------------
step "コードを $INSTALL_DIR に配置"
mkdir -p "$INSTALL_DIR/app"
if [ "$(cd "$SRC_DIR" && pwd -P)" != "$(cd "$INSTALL_DIR/app" && pwd -P)" ]; then
    # 必要なものだけをコピーする（.git やテスト用データは持ち込まない）
    rm -rf "$INSTALL_DIR/app.new"
    mkdir -p "$INSTALL_DIR/app.new"
    cp -a "$SRC_DIR/api" "$SRC_DIR/import_bra_project.py" "$SRC_DIR/export_bra_nodes.py" \
          "$SRC_DIR/requirements_venv.txt" "$SRC_DIR/DDL" "$SRC_DIR/deploy" \
          "$INSTALL_DIR/app.new/"
    find "$INSTALL_DIR/app.new" -name '__pycache__' -prune -exec rm -rf {} +
    rm -rf "$INSTALL_DIR/app"
    mv "$INSTALL_DIR/app.new" "$INSTALL_DIR/app"
fi
if git -C "$SRC_DIR" rev-parse --short HEAD >/dev/null 2>&1; then
    git -C "$SRC_DIR" rev-parse --short HEAD > "$INSTALL_DIR/app/REVISION"
fi
chown -R root:root "$INSTALL_DIR/app"
chmod -R go-w "$INSTALL_DIR/app"
echo "OK"

# -----------------------------------------------------------------------------
step "Python の仮想環境と依存パッケージ"
if [ ! -x "$INSTALL_DIR/venv/bin/python" ]; then
    "$PYTHON" -m venv "$INSTALL_DIR/venv"
fi
"$INSTALL_DIR/venv/bin/python" -m pip install -q --upgrade pip
# psycopg2 はビルド済みの psycopg2-binary を使う（コンパイラや libpq-dev が不要）
"$INSTALL_DIR/venv/bin/python" -m pip install -q psycopg2-binary==2.9.13 \
    -r "$INSTALL_DIR/app/api/requirements_api.txt" \
    || fail "依存パッケージを入れられませんでした（PyPI に接続できるか確認してください）"
"$INSTALL_DIR/venv/bin/python" -c "import fastapi, uvicorn, psycopg2" || fail "依存パッケージの読み込みに失敗しました"
echo "OK"

# -----------------------------------------------------------------------------
step "設定ファイル $ENV_FILE"
NEW_TOKEN=""
if [ -f "$ENV_FILE" ]; then
    echo "既にあるので、そのまま使います（DB パスワードとトークンは変わりません）"
    # shellcheck disable=SC1090
    DB_PASSWORD=$(. "$ENV_FILE"; printf '%s' "${BRA_DB_PASSWORD:-}")
else
    if [ "$CREATE_DB_USER" -eq 1 ]; then
        DB_PASSWORD=$(gen_secret)
    else
        DB_PASSWORD=${BRA_DB_PASSWORD:-}
        [ -n "$DB_PASSWORD" ] || fail "--skip-db-user のときは環境変数 BRA_DB_PASSWORD を渡してください"
    fi
    NEW_TOKEN=$(gen_secret)
    umask 077
    cat > "$ENV_FILE" <<EOF
# BRA-DB 登録 API の設定（deploy/install.sh が作成）
BRA_DB_HOST=$DB_HOST
BRA_DB_PORT=$DB_PORT
BRA_DB_NAME=$DB_NAME
BRA_DB_USER=$DB_USER
BRA_DB_PASSWORD=$DB_PASSWORD
BRA_DB_SSLMODE=
# 呼び出し元ごとのトークン（name:token をカンマ区切り）
BRA_API_TOKENS=$CLIENT_NAME:$NEW_TOKEN
BRA_API_MAX_UPLOAD_MB=50
BRA_API_IMPORT_WAIT_SEC=600
EOF
    chmod 600 "$ENV_FILE"
    chown root:root "$ENV_FILE"
    echo "作成しました"
fi

# -----------------------------------------------------------------------------
if [ "$CREATE_DB_USER" -eq 1 ]; then
    step "DB の書き込み用アカウント $DB_USER"
    [ -n "$DB_PASSWORD" ] || fail "$ENV_FILE に BRA_DB_PASSWORD がありません"
    sed "s/bra_api_writer/$DB_USER/g" "$INSTALL_DIR/app/deploy/grant_api_writer.sql" \
        | psql_admin -d "$DB_NAME" -v pw="'$DB_PASSWORD'" -f - >/dev/null
    echo "権限を設定しました"
fi

# -----------------------------------------------------------------------------
step "systemd サービス $SERVICE_NAME"
cat > "/etc/systemd/system/$SERVICE_NAME.service" <<EOF
[Unit]
Description=BRA-DB registration API
After=network.target postgresql.service

[Service]
Type=simple
User=$SERVICE_USER
Group=$SERVICE_USER
WorkingDirectory=$INSTALL_DIR/app
EnvironmentFile=$ENV_FILE
# 取り込みは1件ずつ実行するため、ワーカーは1つにする
ExecStart=$INSTALL_DIR/venv/bin/uvicorn api.app:app --host 127.0.0.1 --port $PORT --workers 1 --proxy-headers
Restart=on-failure
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable "$SERVICE_NAME" >/dev/null 2>&1
systemctl restart "$SERVICE_NAME"

health=""
for _ in $(seq 1 20); do
    sleep 1
    health=$(curl -fsS "http://127.0.0.1:$PORT/healthz" 2>/dev/null || true)
    [ -n "$health" ] && break
done
if [ -z "$health" ]; then
    journalctl -u "$SERVICE_NAME" -n 30 --no-pager || true
    fail "API が起動しませんでした（上のログを確認してください）"
fi
echo "$health"
case "$health" in
    *'"db":"ok"'*) ;;
    *) fail "API は起動しましたが DB に接続できません" ;;
esac

# -----------------------------------------------------------------------------
PUBLIC_URL="http://127.0.0.1:$PORT（サーバー内のみ）"
if [ -n "$DOMAIN" ]; then
    step "nginx（$DOMAIN）"
    command -v nginx >/dev/null || fail "nginx がありません（apt install nginx）"
    site=/etc/nginx/sites-available/$SERVICE_NAME
    cat > "$site" <<EOF
# BRA-DB 登録 API（deploy/install.sh が作成）
server {
    listen 80;
    server_name $DOMAIN;

    client_max_body_size 60m;
    proxy_read_timeout 900s;

    location / {
        proxy_pass http://127.0.0.1:$PORT;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }
}
EOF
    ln -sf "$site" "/etc/nginx/sites-enabled/$SERVICE_NAME"
    nginx -t
    systemctl reload nginx
    if command -v certbot >/dev/null && [ -n "$EMAIL" ]; then
        certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos -m "$EMAIL" --redirect
        PUBLIC_URL="https://$DOMAIN"
    else
        echo "注意: certbot がないか --email がないため、HTTPS はまだ設定していません。"
        echo "      apt install certbot python3-certbot-nginx の後、--email を付けて再実行してください。"
        PUBLIC_URL="http://$DOMAIN（HTTPS 未設定）"
    fi
fi

# -----------------------------------------------------------------------------
step "完了"
cat <<EOF
API の URL : $PUBLIC_URL
設定ファイル: $ENV_FILE
サービス    : systemctl status $SERVICE_NAME / journalctl -u $SERVICE_NAME
EOF
if [ -n "$NEW_TOKEN" ]; then
    cat <<EOF

呼び出し元「$CLIENT_NAME」のトークン（この表示は一度きりです。安全な方法で依頼者に渡してください）:
  $NEW_TOKEN
EOF
fi
if [ -n "$DOMAIN" ]; then
    echo
    echo "外部から使うには、サーバーのパケットフィルターで 443 番（と certbot 用に 80 番）を開けてください。"
fi
