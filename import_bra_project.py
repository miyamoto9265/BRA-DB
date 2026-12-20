"""
import_bra_project.py
BRA-DB インポートスクリプト v3.18

概要:
    BRAシートデータ（5枚のCSV/TSV）を読み込み、
    PostgreSQL（SQL層）とApache AGE（グラフ層）に
    1トランザクションで書き込む。

BRAシート構成（5シート）:
    {project_id}_Project.csv     ← Projectシート（メタ情報・読み取り範囲）
    {project_id}_References.csv  ← Referencesシート
    {project_id}_Circuits.csv    ← Circuitsシート
    {project_id}_Connections.csv ← Connectionsシート（現バージョンでは参照のみ）
    {project_id}_FRG.csv         ← FRGシート

Projectシートの想定フォーマット（実テンプレート準拠・縦持ち）:
    1枚のProjectシートに複数の表（Contributor情報、ReviewEndLine表、注記など）が縦に並ぶ。
    本スクリプトは "Sheet Name" と "Review End Line" を含むヘッダー行を走査して探し、
    その下の行から各シートの読み取り範囲を取得する。

    例:
        Contributor,Project ID,List of contributors,Description,BRA version
        Yoshimasa Tawatsuji,YT25ITcAssociativeMemory,...,Template-v2-2.bra
        ,,,,
        Sheet Name,Review End Line,,,
        References,3,,,
        Circuits,5,,,
        Connections,4,,,
        FRG,5,,,
        ,"Note: fill in ""1"" if you do not register any data",,,

    Review End Line の値はシート上の絶対行番号（1-indexed・ヘッダー行を含む）。
    例えば References の Review End Line=3 は、シート上の1〜3行目までを取り込み対象とし、
    1行目はヘッダー、2〜3行目（2行）がデータ行であることを意味する。
    値が 1 の場合は「データ無し」（ヘッダーのみ）を意味する。

使用方法:
    python import_bra_project.py \\
        --dir path/to/csvdir \\
        --project_id HY24CA1MemoryEncoding \\
        --roi_circuit_id CA1 \\
        --tlf "Pattern Separationを実現する" \\
        --contributor "Hiroshi Yamakawa" \\
        --host localhost --port 5432 \\
        --dbname bradb --user onodera --password xxxxxxxx

変更履歴:
    v3.18 (2026-11-14): 取り込み件数の警告と --replace 時のインポートログを修正（小野寺さん報告）
        - Review End Line の範囲内で ID 空欄・空行を読み飛ばし、読み込み件数が
          Review End Line から想定される件数を下回った場合に WARNING を出す
          （該当シート行番号を表示）。CSV が Review End Line に届かない場合も警告する。
        - --replace で bradb_import_log を削除しないよう変更（ログは常に追記）。
        - bradb_import_log.notes の版数を実際の版（SCRIPT_VERSION）に合わせ、
          --replace の有無とシートごとの読み込み件数・読み飛ばし件数を記録する。
    v3.17 (2026-11-08): 専用列を持たなかった入力列を列化（DDL v4.7）
        - FRG: Subnodes / Projected Circuits をシート上の順序のまま
          bradb_bra_nodes.subnodes / projected_circuits に保存する（エッジも従来どおり作成）。
        - FRG: Capability&Mechanism の原文を capability_mechanism に保存する
          （capability / mechanism への分割も従来どおり）。符号化スキーム部も失わない。
        - FRG: Implementation of Uniform Circuit / Requirements Realization by Interface を
          extra から専用列へ移す。
        - Connections: Project ID を extra から bradb_connections.sheet_project_id へ移す。
        - References: Contributor / Project ID を bradb_literature.sheet_contributor /
          sheet_project_id に保存する。従来シートの値は捨てていた
          （contributor は従来どおり取り込み実行者）。
        - Circuits: Super Class の原文を bradb_local_circuits.super_class に、
          Project ID を sheet_project_id に保存する。従来はどちらも捨てていた。
    v3.16 (2026-10-12): --replace で Circuit を削除せず更新するよう変更（小野寺さん提案）
        - Circuit は他プロジェクトから circuit_id で参照される共有語彙のため、文献と同じく
          --replace でも削除しない。従来は WholeBIF を入れ替えると、それを参照する
          プロジェクト（YS24 等）の PROJECTS / HAS_SUBCIRCUIT / FRG のエッジが警告なく
          外れていた（テストDBで再現: 参照側のエッジ6本が消失）。
        - 入れ直すのは当プロジェクトに閉じたデータのみ（Connection、FRG、当プロジェクトが
          張った HAS_SUBCIRCUIT、文献との対応、履歴・ログ）。
        - bradb_projects も削除せず更新し、project_key を維持する（version を加算）。
          従来は取り込むたびに project_key が変わり、Circuit の定義元が外れる原因になる。
        - シートから外れたCircuit（ID変更・削除）は、参照が無ければ削除し、参照があれば
          定義元と承認を外して（unverified）残したうえで、参照元プロジェクトを警告する。
          承認済みのまま残すと、旧IDがBIFとして照合され続けるため。
        - 他プロジェクトが定義済みのCircuitがシートにある場合、SQL層と同じくグラフ層でも
          書き換えない（従来はAGE側だけ定義元を上書きしていた）。その Sub-Circuits も
          定義元に従い、当プロジェクトからは HAS_SUBCIRCUIT を張らない。
        - v3.15 の運用上の注記（BIF正本の入れ替え後に参照側を再取り込み）は不要になった。
          例外はCircuit種別（bif/local）が変わる場合で、頂点を作り直すため警告を出す。
    v3.15 (2026-10-11): 参照先Circuitの未定義警告を整理（小野寺さん報告）
        - エラー121/202/224相当の警告を、当プロジェクトのCircuitsシートではなく
          DB上の全Circuitに照らして出すようにした。WholeBIF など事前登録済みの
          Circuitを参照するのは正常な形であり、従来はこれも「未定義」と警告していた
          （YS24: Receiver 18件・Sender 4件・Sub-Circuit 4件。いずれもWholeBIFで解決済み）。
        - 他プロジェクト定義のCircuitへの参照は、定義元ごとの件数をINFOで1行出す。
        - DBにも存在しない参照のみを警告とし、エッジを作成しない（v3.14と同じ扱い）。
          警告はSender（202）/ Receiver（224）/ Sub-Circuit（121）に分けて集約する。
        - 運用上の前提: WholeBIF などのBIF正本は、それを参照するプロジェクトより先に
          登録しておく。BIF正本を --replace で入れ替えた場合は、参照する側の
          プロジェクトも再取り込みする（入れ替えで参照先のエッジが外れるため）。
    v3.14 (2026-10-06): WholeBIF取り込み時の整合性チェック失敗を修正（小野寺さん報告）
        - 参照先Circuitが無いエッジ（データ欠落）と、参照先はあるのに作成できない
          エッジ（実装不具合）を区別するようにした。前者は作成を試みず警告に集約し、
          整合性チェックの期待値から除く。後者は従来どおりエラーにする。
          従来はどちらも区別されず、WholeBIF では Sub-Circuit 269件・Connection 32件の
          参照欠落だけで整合性チェックが失敗し、全体がROLLBACKしていた。
        - 参照先の判定はDB上の全Circuit（他プロジェクト定義分を含む）に対して行う。
        - HAS_SUBCIRCUIT の照合を当該プロジェクトの親Circuitに限定した
          （従来は全プロジェクトの本数を数えており、不足を見逃しうる状態だった）。
        - 行単位の警告（Relation未記載、エラー120/121/202/224/252、graph_order 変換）を
          種類ごとの件数と例5件に集約した。WholeBIFでは4,000行超のログが数十行になる。
          行ごとの詳細は DEBUG レベルで出力する。
    v3.13 (2026-09-26): BIFモードの不具合修正（小野寺さん報告）
        - エラー203（SenderがUniform Circuitでない）の検査を撤去。203は廃止済みで、
          Collection Circuit を起点とする投射が実データで使われている。
          Circuitsシート未定義の検出は 202（Sender）/ 224（Receiver）として警告で残す。
        - project_kind=bif では FRGシートを読み込まない。
        - 列マップのログが2回出ていた（シート復元用の対応表作成で再解決していた）ため、
          同一ヘッダーの再解決をキャッシュした。
    v3.12 (2026-09-22): FRGのRegion Category表記をDB制約に合わせて正規化（不具合修正）
    v3.11 (2026-09-13): BRAシートファイル名をシート名の大文字小文字に合わせるよう変更（仕様変更）
        - {project_id}_Project.csv / References.csv / Circuits.csv /
          Connections.csv / FRG.csv を読み込むように変更。
    v3.10 (2026-08-23): 列名解決の誤マッチを修正（不具合修正）
        - 部分一致のみで照合していたため、本来の列より手前にある派生列に
          当たっていた。FRGシートで3列が誤マッチしていた:
            region_category  → "[WS] inROI (for Region Category)"（値 TRUE）
            requirements     → "Requirements Realization by Interface Review (LLM)"
            output_semantics → "[WS] Output Semantics with Modulation Type"
          region_category に TRUE が入り CHECK 制約違反で取り込みが失敗していた。
        - 完全一致を先に試し、見つからない場合のみ部分一致にフォールバックする
          方式に変更。あわせて "[WS]" で始まる作業列を照合対象から除外した。
    v3.9 (2026-08-19): テンプレート実物との照合による列位置バグ修正（不具合修正）
        - 全シートをヘッダー名解決に統一した。従来 Connections のみで、
          Circuits・References・FRG は固定インデックスだった。
        - Circuits: transmitter が "Super Class" を、modulation_type が Transmitter の値を
          読んでいた（テンプレートに Super Class 列が追加され2列ずれていた）。
          Transmitter の値は modulation_type の CHECK 制約に違反するため、
          実データでは取り込みが失敗する状態だった。
        - References: doi が "Doc. Link"、alt_url が "BibTex link"、
          literature_type が DOI を読んでいた。CHECK 制約がないため
          誤った値が静かに格納されていた。
        - 従来まったく取り込まれていなかった列を追加:
          Circuits の Size / Output Semantics (0) / Physiological Data / Comments /
          Super Class、References の Title / Authors / Journal names、
          FRG の Region Category / Interface / Implementation。
        - Capability&Mechanism の区切りが実テンプレートでは2つあり、
          3つ目（粗い符号化スキームでの機構）が implementation に紛れ込んでいた。
        - 分割後半は Mechanism であり Implementation とは別概念のため
          （BRA Data Review Manual 表8）、mechanism として分離した。
          implementation は FRGシートの実列から読む。
        - エラーコードの引用を Error Code List（マスター）と照合して修正:
          128→120（Collection時のSub-Circuits未記載）、205→203（Senderが非Uniform）。
          421 は「BIF Image記載の出力先と不一致」で意味が異なるため引用を取り下げた。
    v3.8 (2026-08-18): Circuit の包含関係をグラフ化（機能追加）
        - HAS_SUBCIRCUIT エッジ（Circuit → Sub-Circuit）を追加。
          従来 sub_circuit_ids は SQL層のJSONB配列としてのみ保持され、
          AGE層に包含関係のエッジが存在しなかった。このため
          「領野Circuitを構成する層Circuit」をグラフ探索で辿れなかった。
          例: A8m_L -[:HAS_SUBCIRCUIT]-> L3.A8m_L
        - 包含関係は木ではなくDAG（同一Circuitが複数の親に属しうる）ため、
          エッジは親子ごとに独立して作成する。
    v3.7 (2026-08-18): 列挙式カラムの区切り文字を修正（不具合修正）
        - BRAシートの列挙式は「要素ごとの末尾に ';' を付加する」仕様だが、
          カンマ区切りとして解釈していた。このため Subnodes / Projected Circuits /
          Sub-Circuits の複数要素がすべて1要素として扱われ、
          SUBNODE / PROJECTS_TO エッジが作成できなかった。
          例: "U.ITC-ex;\nU.ITC-in;" → 従来は1件、正しくは2件。
        - 3箇所に散っていた分割処理を _split_enumerated() に集約した。
    v3.6 (2026-08-17): 小野寺さん報告の2件を修正（不具合修正）
        - FRGエッジ（SUBNODE / PROJECTS_TO / MAPS_TO_*）が1本も作成されていなかった。
          MATCH句を2つ並べる書き方がこの環境のAGEで動作しないため。
          カンマ区切りの単一MATCHに統一した（PROJECTSエッジだけが動いていたのは
          そちらが元からカンマ形式だったため）。
        - PROJECTS_TO の終端はFRG「Projected Circuits」列由来のCircuit IDであり、
          node_id で照合していたため一致しようがなかった。circuit_id で照合する。
        - node_id はプロジェクト内でのみ一意のため、エッジ照合を project_id で絞った。
        - エッジ書き込みのログに種別ごとの内訳を出し、作成できなかったものを
          エラーとして表示するようにした。整合性チェックにもエッジ本数の照合を追加。
        - bradb_literature を ON CONFLICT DO NOTHING から DO UPDATE に変更。
          文献はDOI単位の共有マスタのため --replace では削除しないが、
          従来は既存レコードが更新されず extra 等が古いままだった。
          ログも実際の新規／更新件数を出すようにした（従来は入力件数を表示していた）。
    v3.5 (2026-08-15): Projectシート第1表の解析（機能追加）
        - Projectシート第1表（Contributor / Project ID / List of contributors /
          Description / BRA version / Public Comment）を解析するようにした。
          従来この表は一度も読まれておらず、bradb_projects.contributors と
          description は列があるにもかかわらず常にNULLだった。
          テンプレートへの Public Comment 列追加にあわせて対応する。
        - 解析しない列は sheet_meta に原本として残る。
    v3.4 (2026-08-15): BRAシート全列を本体テーブルに保持（設計変更）
        - bradb_source_rows（原本行アーカイブ）を廃止。復元の供給源として使うと
          生データと競合する第二の表現になり、編集が反映されない問題があった。
        - 各本体テーブルの extra JSONB に、取り込みが解釈しない列を保持。
          データ領域を本体テーブルに一本化する。
        - bradb_bra_nodes を新設し、BRANodeの属性の正をSQL層へ移す。
          v3.0 決定③（bradb_frg_node_current の廃止）を意図的に取り消す。
          FRGシートは76列あり、AGEのスキーマレスなプロパティでは扱いにくいため。
          Circuit と同じく「構造はAGE、属性はSQL」に揃える。
        - bradb_projects.sheet_headers に列順とDB列対応を、sheet_meta に
          Projectシート（縦持ち）を保持し、シート復元を可能にする。
    v3.3 (2026-08-15): 小野寺さん報告の2件を修正（不具合修正）
        - 原本行の保持範囲を Review End Line までに限定。
          従来は全行を読んでいたため、レビュー範囲外の空行やWholeBIF由来行まで
          取り込んでいた（実測: circuits 3549行/実データ4件、frg 197行/実データ4件）。
        - LocalCircuit に origin_project_key（定義元プロジェクト）を導入。
          従来 --replace の削除条件が approval_source のみで、approval_source が
          NULL となる通常BRAプロジェクトのLocalCircuitが削除されず、
          再取り込み時に「既存のためスキップ」となって更新が反映されなかった。
          あわせて ON CONFLICT DO UPDATE とし、自プロジェクト定義（および
          定義元不明）のCircuitは更新できるようにした。他プロジェクトが
          定義済みのCircuitは従来どおり書き換えず、警告を出す。
    v3.2 (2026-08-05): WholeBIF-RDB廃止に伴うデータ保持の見直し（機能追加）
        - 取り込み元シートの原本行を bradb_source_rows に保存。
          解釈しなかった列（Connections 42列中31列、FRG 65列中57列）も失わない。
          5シート形式への復元と、後からの列追加（再取り込み不要）を可能にする。
        - Connection の属性を bradb_connections（SQL層）に保存。
          Circuit と同じく「SQL層が属性の正、AGE層は構造と最小限」とする。
        - Connectionsシートから Notation of sCID/rCID in Literature を採取。
          relation はCircuit IDと論文記載名の粒度関係を表すため、記載名が無いと
          関係の片側しか残らない。ROSETTAが必要とする論文上の領野名でもある。
        - AGE の PROJECTS エッジを最小限に削減（project_id / connection_key /
          derived_flow / approval_status）。SQLとAGEに同じ属性を持たせない。
    v3.1 (2026-07-20): Connections取り込み・BIFのみプロジェクト・認可フラグ（機能追加＋不具合修正）
  1. Connectionsシートの取り込みを実装（付録E の列定義に準拠）。
     Circuit間の投射を PROJECTS エッジとしてAGEに書き込む。
  2. プロジェクト種別 project_kind（bra / bif）を導入。
     BRA駆動開発が認める「BIFのみを登録するプロジェクト」に対応し、
     project_kind='bif' では tlf_description を省略できる。
  3. 実在照合の参照先を WholeBIF-RDB（外部）から BRA-DB 自身へ変更。
     承認済みBIFプロジェクト由来のCircuit（circuit_kind='bif' かつ
     approval_status='approved'）と照合する。--wb_* は廃止。
  4. 認可フラグ（approval_status / approval_source / verified_at）を
     Circuit・Connection の双方に付与。approval_source には project_id を
     版数込みで記録し、暫定版→正式版の差し替え対象を機械的に特定できる。
  5. node_role をBRAオントロジー 5.1.1節に合わせる（不具合修正）。
     U. = Uniform（従来 Unit）、A. = Assembly。
  6. AGE層に names / region / layer / circuit_kind / 認可フラグを投入。
     従来 source_of_id / is_uniform / transmitter の3つしか載せておらず、
     グラフから領野名を引けなかった。
  7. Connection の Sender が Uniform Circuit であることを検証（エラーコード205）。
     Collection Circuit は投射の起点になれない（オントロジー 4.1.2）。
  8. write_import_log に記録する版数のハードコード（v2.6）を修正。
  9. --replace を追加。BIF正本の差し替え（総入れ替え）に対応。Circuit IDが
     変わりうる（L5→L5IT）ため部分更新ではなく総入れ替えとし、approval_source を
     削除範囲の決定に用いる。投入データが既存より少ない場合は誤投入を疑って中止する。

    v3.0.1 (2026-07-18): AGE非互換の MERGE ... ON CREATE SET を修正（バグ修正）
        - write_to_age() の LocalCircuit 書き込みが AGE 未サポートの
          `ON CREATE SET` を使用しており、syntax error at or near "ON" で
          ROLLBACK していた（v3.0でLocalCircuitが実データ生成され初めて発現）。
        - MERGE（ノード作成・重複排除）と SET（プロパティ代入）を、
          それぞれ独立した cypher() 呼び出しに分割して回避。
    v3.0 (2026-07-04): 回路のLocal/BIF分類軸をWholeBIF-RDB実在ベースへ変更（破壊的）
        - Source of IDによる分類（makeshift/collection/reference弾き）を撤廃
        - verify_bif_circuits() を classify_circuits() に置き換え、分類判定器として必須化
          （--wb_* 未指定・接続失敗はエラーで停止。任意スキップを廃止）
        - WholeBIFに実在する回路→BIFCircuit、実在しない回路→LocalCircuitへ振り分け
        - FRG U.ノード参照回路の無条件BIF化を廃止。実在照合の結果で
          MAPS_TO_BIF / MAPS_TO_LOCAL に解決（MAPS_TO_LOCALエッジを追加）
        - 外部オントロジー群にBNAを追加（DHBA/MBA/UBERON/BNA。整合性警告に使用）
        - LocalのSource of ID（文献引用[...]等）をenum(reference等)へ正規化してSQL格納
    v2.6 (2026-06-07): WholeBIF-RDB BIFCircuit ID照合を追加
        - verify_bif_circuits() を新設（2.5節）
        - FRGシートの MAPS_TO_BIF が参照するBIFCircuit IDをWholeBIF-RDBの
          circuitsテーブルに照合し、不在IDをWARNINGで報告する
        - WholeBIF-RDB接続情報（--wb_host/--wb_dbname/--wb_user/--wb_password）は
          すべてオプション。未指定時は照合スキップ（既存動作に影響なし）
        - 接続失敗・クエリエラー・不在IDはいずれもWARNING扱いで、インポートは中断しない
        - BRA-DBのトランザクションとは独立した別接続で実行
    v2.5 (2026-05-23): 整合性チェックを2引数 cypher() に対応
        - check_integrity() が3引数版 cypher()（jsonbパラメータ渡し）を
          使っていたが、この環境のAGEには存在せず関数解決に失敗していたため修正
        - 相関サブクエリ内で cypher() に外側SQLの列を渡す構造をやめ、
          AGE側のBRANode件数とSQL側(bradb_bra_node_history)のノード件数を
          それぞれ取得して Python 側で突き合わせる方式に変更
        - project_id は _cypher_value で Cypher リテラルとして埋め込む
    v2.4 (2026-05-19): AGE Cypher構文に準拠した書き込みへ修正
        - dollar-quoted文字列 $$...$$ 内では psycopg2 の %s バインディングが
          機能しないため、Python側で値を Cypher リテラルに変換するヘルパー
          (_cypher_value / _cypher_props / _cypher_string_literal) を追加
        - write_to_age・_write_edge を Cypher マップリテラル {key: value, ...}
          を用いる形式に書き換え（JSON文字列を CREATE 句に埋め込む方式は廃止）
        - LocalCircuit の MERGE は ON CREATE SET でプロパティを個別に代入
    v2.3 (2026-05-15): Projectシートを実テンプレート仕様（縦持ち）に対応
        - "Sheet Name" / "Review End Line" ヘッダー行をシート内から走査
        - キー名を ReviewEndline → Review End Line に変更
        - 値=1 を「データ無し」として明示的にサポート
    v2.2 (2026-05-10): Projectシートによる読み取り範囲の制御に変更
        - --max_rows CLIオプションを廃止
        - {project_id}_project.csv を新たに必須入力として追加（5シート構成へ拡張）
        - ProjectMeta データクラスを追加し、シートごとの Review End Line を保持
        - 各 _load_*_csv() は review_endline 引数を受け取り、シート別に行範囲を制御
    v2.0 (2026-03-27): BRAシートの実際の列構造（付録E）に対応
        - 単一CSVから4シートCSVに変更
        - FRGシートの列番号（AC/AD/AE/AF/BA/BI/BK/BM）に対応
        - Circuitsシートの列番号（A/B/S/T/U/V/AB/AC）に対応
        - Referencesシートの列番号に対応
        - Capability&Mechanismの分割パース実装
    v1.0 (2026-03-27): 初版（骨格）

Phase 1: CSV/TSVファイル入力（5シート）
Phase 2: Google Sheets API入力（load_from_sheets()に切り替え）
"""

import argparse
import collections
import csv
import json
import logging
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

import psycopg2
from psycopg2.extras import RealDictCursor

# =============================================================================
# ログ設定
# =============================================================================
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger(__name__)

# =============================================================================
# 定数定義（列番号はすべて0-indexed）
# =============================================================================

# FRGシートの列番号（付録E: FRGシート手動入力列）

# Circuitsシートの列番号（付録E: Circuitsシート手動入力列）

# Referencesシートの列番号

# Capability&Mechanismの区切り文字（オントロジー文書 5.6節）
# BRAシートの列は、付録Eの記載と実テンプレート（Template-v2-3.bra）で食い違う。
# 実測でConnectionsのrelationが7列、CircuitsのTransmitterが2列、
# ReferencesのDOIが2列ずれていたため、固定インデックスに頼らず
# ヘッダー行の列名から解決する。fallback はヘッダーが取得できない場合のみ使う。
#
# 照合規則: ヘッダー名を小文字化し、matcher のいずれかを含む「まだ未割当の最初の列」を採る。
# 相対順序を保つため、同名を含む列が複数あっても先頭から順に割り当てられる
# （例: Connections の "Reference ID" と "[Reference ID]"）。

# --- Connections（実テンプレート 42列）---
CON_COLUMN_MATCHERS = [
    ("sender",        ("sender circuit",)),
    ("s_relation",    ("scid relation", "sender relation")),
    ("s_notation",    ("notation of scid", "notation of sender")),
    ("receiver",      ("receiver circuit",)),
    ("r_relation",    ("rcid relation", "receiver relation")),
    ("r_notation",    ("notation of rcid", "notation of receiver")),
    ("size",          ("size",)),
    ("comments",      ("comment",)),
    ("reference_id",  ("reference id",)),
    ("taxon",         ("taxon",)),
    ("measurement",   ("measurement method",)),
    ("pointers_lit",  ("pointers on literature",)),
    ("pointers_fig",  ("pointers on figure",)),
    ("in_depth",      ("in-depth literature", "in depth literature")),
    ("contributor",   ("contributor",)),
    ("project_id",    ("project id",)),
]
CON_FALLBACK = {
    "sender": 0, "s_relation": 1, "s_notation": 2,
    "receiver": 3, "r_relation": 4, "r_notation": 5,
    "size": 6, "comments": 7, "reference_id": 8, "taxon": 9, "measurement": 10,
    "pointers_lit": 11, "pointers_fig": 12, "in_depth": 13, "contributor": 30,
    "project_id": 31,
}

# --- Circuits（実テンプレート 29列）---
# v3.9: 付録Eは T(20)=Transmitter / V(22)=Functional form Type としているが、
# 実テンプレートは T(20)=Super Class / V(22)=Transmitter / W(23)=Modulation Type。
# 従来の固定インデックスは transmitter に "Super Class" を、
# modulation_type に Transmitter の値を読み込んでいた（CHECK制約違反の原因）。
CIR_COLUMN_MATCHERS = [
    ("circuit_id",        ("circuit id",)),
    ("source_of_id",      ("source of id",)),
    ("names",             ("names",)),
    ("graph_order",       ("graph_order", "graph order")),
    ("sub_circuits",      ("sub-circuits", "sub circuits")),
    ("super_class",       ("super class",)),
    ("uniform",           ("uniform",)),
    ("transmitter",       ("transmitter",)),
    ("modulation_type",   ("modulation type", "functional form type")),
    ("size",              ("size",)),
    ("output_semantics_0",("output semantics",)),
    ("physiological_data",("physiological data",)),
    ("comments",          ("comments",)),
    ("contributor",       ("contributor",)),
    ("project_id",        ("project id",)),
]
CIR_FALLBACK = {
    "circuit_id": 0, "source_of_id": 1, "names": 2, "graph_order": 3,
    "sub_circuits": 18, "super_class": 19, "uniform": 20, "transmitter": 21,
    "modulation_type": 22, "size": 23, "output_semantics_0": 24,
    "physiological_data": 25, "comments": 26, "contributor": 27, "project_id": 28,
}

# --- References（実テンプレート 23列）---
# v3.9: 従来は DOI に "Doc. Link"（値 "DOC"）、alt_url に "BibTex link"（値 "BIB"）、
# literature_type に DOI を読み込んでいた。
REF_COLUMN_MATCHERS = [
    ("literature_id",   ("reference id",)),
    ("doc_link",        ("doc. link", "doc link")),
    ("bibtex_link",     ("bibtex link",)),
    ("doi",             ("doi",)),
    ("bibtex",          ("bibtex",)),
    ("literature_type", ("litterature type", "literature type")),
    ("type",            ("type",)),
    ("authors",         ("authors",)),
    ("title",           ("title",)),
    ("journal_name",    ("journal names", "journal name")),
    ("alt_url",         ("alternative url",)),
    ("contributor",     ("contributor",)),
    ("project_id",      ("project id",)),
]
REF_FALLBACK = {
    "literature_id": 0, "doc_link": 1, "bibtex_link": 2, "doi": 3, "bibtex": 4,
    "literature_type": 5, "type": 6, "authors": 7, "title": 8, "journal_name": 9,
    "alt_url": 10, "contributor": 11, "project_id": 12,
}

# --- FRG（実テンプレート 76列）---
# 前半（0-27）はCircuit側の転記列で、Node ID(28)以降がFRG本体。
# 同名の列（Circuit ID・Comments 等）が前半にもあるため、
# 誤照合を避けて FRG本体の開始位置以降のみを探索する。
FRG_BODY_START = 28
FRG_COLUMN_MATCHERS = [
    ("node_id",          ("node id",)),
    ("subnodes",         ("subnodes",)),
    ("circuit_id",       ("circuit id",)),
    ("projected",        ("projected circuits",)),
    ("region_category",  ("region category",)),
    ("interface",        ("interface",)),
    ("implementation",   ("implementation",)),
    ("capability",       ("capability&mechanism", "capability & mechanism")),
    ("implementation_of_uniform_circuit", ("implementation of uniform circuit",)),
    ("requirements_realization_by_interface", ("requirements realization by interface",)),
    ("requirements",     ("requirements",)),
    ("output_semantics", ("output semantics",)),
    ("comments",         ("comments",)),
]
FRG_FALLBACK = {
    "node_id": 28, "subnodes": 29, "circuit_id": 30, "projected": 31,
    "region_category": 49, "interface": 50, "implementation": 51,
    "capability": 52, "implementation_of_uniform_circuit": 54,
    "requirements_realization_by_interface": 58,
    "requirements": 60, "output_semantics": 62, "comments": 64,
}

VALID_RELATION_SYMBOLS = {"=", "<", ">"}

# 各シートで取り込みが解釈する列（列index → DB列名）。
# ここに無い列は extra JSONB に保持され、シート復元時に元の位置へ戻される。
def _split_enumerated(raw: str) -> list:
    """BRAシートの列挙式カラムを要素のリストに分解する。

    仕様: 要素ごとの末尾に ';' を付加する。
        例) "U.ITC-ex;\nU.ITC-in;" → ["U.ITC-ex", "U.ITC-in"]

    セル内改行も区切りとして扱う。カンマも区切りに含めるのは、
    ';' 導入前に作られたデータとの互換のため（Node ID・Circuit ID に
    カンマは現れないため、誤分割の懸念はない）。
    """
    if not raw:
        return []
    return [t for t in (x.strip() for x in re.split(r"[;\n\r,]+", raw)) if t]


def _extra_from_row(row: list, header: list, mapped: dict) -> Optional[dict]:
    """解釈しない列を {列名: 値} として抜き出す。

    値が空の列は保持しない（復元時は空欄として補われるため、情報を失わない）。
    列名が空の列は位置で識別する（復元時に列順から復元できる）。
    """
    out = {}
    for i, v in enumerate(row):
        if i in mapped or not (v or "").strip():
            continue
        name = (header[i] if i < len(header) else "") or f"__col{i + 1}"
        out[name.strip() or f"__col{i + 1}"] = v
    return out or None


def _read_header(filepath: str) -> list:
    """シートのヘッダー行（1行目）を返す。"""
    with open(filepath, encoding="utf-8") as f:
        return next(csv.reader(f), []) or []


# Capability&Mechanism 列の区切り（実テンプレート Template-v2-3.bra）。
# v3.9: 実テンプレートでは区切りが2つある。従来は1つ目しか扱っておらず、
# 3つ目の部分（粗い符号化スキームでの機構）が implementation に紛れ込んでいた。
CAPABILITY_MECHANISM_DELIMITER = "<<mechanism to realize the capability>>"
CODING_SCHEME_DELIMITER        = "<<mechanism realized by grainest coding scheme>>"

# Node IDプレフィックスからnode_roleへのマッピング（オントロジー文書 5.1節）
NODE_ROLE_MAP = {
    "R.": "Requirement",
    "C.": "Capability",
    "U.": "Uniform",     # v3.1: Unit から修正（オントロジー 5.1.1節）
    "A.": "Assembly",
}

# Projectシートの「Sheet Name × Review End Line」表を特定するための識別子。
# 実際のテンプレートでは、1枚のProjectシートに複数の表（Contributor情報、ReviewEndLine表、注記など）
# が縦に並んでいる。そのうちReviewEndLine表を見つけるためにヘッダー行のキーワードで照合する。
PROJECT_META_SHEET_NAME_HEADER  = "Sheet Name"
PROJECT_META_REVIEW_LINE_HEADER = "Review End Line"

# 変更履歴（モジュール docstring）の最新版と合わせること。インポートログに記録する。
SCRIPT_VERSION = "v3.18"
PROJECT_META_SHEET_NAMES        = ("References", "Circuits", "Connections", "FRG")

# =============================================================================
# データクラス定義
# =============================================================================

@dataclass
class ProjectData:
    """プロジェクトメタデータ"""
    project_id: str
    roi_circuit_id: str
    tlf_description: Optional[str]      # project_kind='bif' では None を許容
    contributor: str
    project_kind: str = "bra"           # bra / bif
    bra_version: Optional[str] = None
    public_comment: Optional[str] = None
    roi_label: Optional[str] = None
    tlf_label: Optional[str] = None
    contributors: Optional[str] = None
    description: Optional[str] = None
    root_node_id: Optional[str] = None
    source_file: Optional[str] = None
    cobrac_generated: bool = False
    cultivate_source: Optional[str] = None  # HARVEST / GRAFT / None


@dataclass
class BRANode:
    """BRAノード（HCD/FRG統合ノード）"""
    node_id: str
    project_id: str
    node_role: str
    mechanism: Optional[str] = None         # Capability&Mechanism の後半（Implementationとは別）                           # Requirement / Capability / Unit / Assembly
    capability: Optional[str] = None        # BA列のCapability部分
    requirements: Optional[str] = None      # BI(61)列
    output_semantics: Optional[str] = None  # BK(63)列
    interface: Optional[str] = None         # AF(32) Projected Circuits（生テキスト保持）
    implementation: Optional[str] = None    # BA列のMechanism部分
    region_category: Optional[str] = None   # ROI / inROI / outROI / Input / Output / Input/Output
    comments: Optional[str] = None          # BM(65)列
    circuit_id: Optional[str] = None        # AE(31) U.ノードが参照するCircuit
    # v3.17: 専用列を持たなかった入力列
    subnodes: Optional[list] = None              # Subnodes（シート上の順序）
    projected_circuits: Optional[list] = None    # Projected Circuits（シート上の順序）
    capability_mechanism: Optional[str] = None   # Capability&Mechanism の原文
    implementation_of_uniform_circuit: Optional[str] = None
    requirements_realization_by_interface: Optional[str] = None
    extra: Optional[dict] = None            # 解釈しない列（列名→値）
    source_row_no: Optional[int] = None


@dataclass
class BRAEdge:
    """BRAエッジ"""
    edge_type: str                          # SUBNODE / PROJECTS_TO / MAPS_TO_BIF
    from_node_id: str
    to_node_id: str
    order: Optional[int] = None            # SUBNODEの兄弟間順序
    projection_type: Optional[str] = None  # PROJECTS_TOのプロパティ


@dataclass
class LocalCircuitData:
    """Circuit定義（Circuitsシート由来・全件）。Local/BIFの分類は実在照合で後段決定する。"""
    circuit_id: str
    source_of_id: str                       # 生値（citation [...] 等）。SQL格納時にenumへ正規化
    names: Optional[str] = None
    graph_order: Optional[float] = None
    is_uniform: bool = False
    transmitter: Optional[str] = None
    modulation_type: Optional[str] = None
    sub_circuit_ids: Optional[list] = None
    contributor: Optional[str] = None
    # v3.1 追加
    circuit_kind: str = "local"                  # local / bif
    # v3.9: DDL v4 に列があるのに従来取り込まれていなかった項目
    size: Optional[str] = None
    output_semantics_0: Optional[str] = None
    physiological_data: Optional[str] = None
    comments: Optional[str] = None
    super_class: Optional[str] = None            # Super Class の原文（v3.17で保存開始）
    sheet_project_id: Optional[str] = None       # v3.17: シートの Project ID 列
    extra: Optional[dict] = None                 # 解釈しない列（列名→値）
    source_row_no: Optional[int] = None
    region: Optional[str] = None                 # 所属領野（例: A8m_L）
    layer: Optional[str] = None                  # 層プレフィックス（例: L3, L5IT）
    approval_status: str = "unverified"          # approved / provisional / unverified
    approval_source: Optional[str] = None        # 認可の根拠となったBIFプロジェクトID（版数込み）
    verified_at: Optional[str] = None


@dataclass
class ConnectionData:
    """Connection定義（Connectionsシート由来）。Circuit間の神経投射。

    sender_relation / receiver_relation は投射の向きではなく、
    Circuit ID と文献記載の回路名との粒度関係（オントロジー 4.2.3）。
    投射の向き（Feedforward / Feedback）は comments に自由記述される。
    """
    sender_circuit_id: str
    receiver_circuit_id: str
    reference_id: Optional[str] = None
    sender_relation: Optional[str] = None
    receiver_relation: Optional[str] = None
    sender_notation: Optional[str] = None      # 論文上の送信側回路名（ROSETTA対応付け元）
    receiver_notation: Optional[str] = None
    size: Optional[str] = None
    in_depth_literature: Optional[str] = None
    source_row_no: Optional[int] = None        # Connectionsシート上の行番号
    connection_key: Optional[int] = None       # SQL INSERT 後に設定。AGEエッジの結合キー
    extra: Optional[dict] = None               # 解釈しない列（スコア・レビュー列等）
    taxon: Optional[str] = None
    measurement_method: Optional[str] = None
    pointers_on_literature: Optional[str] = None
    pointers_on_figure: Optional[str] = None
    comments: Optional[str] = None
    derived_flow: Optional[str] = None           # commentsから導出（Feedforward/Feedback）
    contributor: Optional[str] = None
    sheet_project_id: Optional[str] = None       # v3.17: シートの Project ID 列
    approval_status: str = "unverified"
    approval_source: Optional[str] = None
    verified_at: Optional[str] = None


@dataclass
class LiteratureData:
    """文献データ（Referencesシート由来）"""
    literature_id: str
    contributor: str
    doi: Optional[str] = None
    alt_url: Optional[str] = None
    literature_type: Optional[str] = None
    bibtex: Optional[str] = None
    # v3.9: 従来まったく取り込まれていなかった書誌情報
    title: Optional[str] = None
    authors: Optional[str] = None
    journal_name: Optional[str] = None
    # v3.17: シートの Contributor / Project ID 列（contributor は取り込み実行者）
    sheet_contributor: Optional[str] = None
    sheet_project_id: Optional[str] = None
    extra: Optional[dict] = None             # 解釈しない列（列名→値）
    source_row_no: Optional[int] = None


@dataclass
class ProjectBundle:
    """1プロジェクト分のデータ一式"""
    project: ProjectData
    nodes: list = field(default_factory=list)            # BRANode[]
    edges: list = field(default_factory=list)            # BRAEdge[]
    bif_circuit_ids: list = field(default_factory=list)  # MAPS_TO_BIF先のCircuitID群
    local_circuits: list = field(default_factory=list)   # LocalCircuitData[]（local/bif両方）
    connections: list = field(default_factory=list)      # ConnectionData[]
    sheet_headers: dict = field(default_factory=dict)    # {sheet: {"columns":[...], "mapped":{...}}}
    sheet_meta_rows: list = field(default_factory=list)  # Projectシートの原本（縦持ち）
    literatures: list = field(default_factory=list)      # LiteratureData[]
    # v3.14: グラフ書き込みの結果（整合性チェックの期待値に使う）
    edge_stats: dict = field(default_factory=dict)
    # v3.16: シート上にあるが他プロジェクトが定義済みのため書き換えないCircuit
    foreign_circuit_ids: set = field(default_factory=set)
    # v3.17: シートごとの {"loaded": 件数, "skipped": 件数}（インポートログ用）
    sheet_stats: dict = field(default_factory=dict)


@dataclass
class ProjectMeta:
    """
    Projectシート由来のメタ情報。

    各 *_review_endline はシート上の絶対行番号（1-indexed・ヘッダー行を含む）。
    例えば references_review_endline=50 は、Referencesシートの1〜50行目を取り込み対象とし、
    1行目はヘッダー、2〜50行目（49行）がデータ行であることを意味する。
    None の場合は「指定なし＝全行を読み込む」を表す。
    """
    # 第1表（Contributor / Project ID / List of contributors / Description /
    # BRA version / Public Comment）由来。v3.5で解析対象に加えた。
    contributor: Optional[str] = None
    contributors: Optional[str] = None
    description: Optional[str] = None
    bra_version: Optional[str] = None
    public_comment: Optional[str] = None

    references_review_endline: Optional[int] = None
    circuits_review_endline: Optional[int] = None
    connections_review_endline: Optional[int] = None
    frg_review_endline: Optional[int] = None


# =============================================================================
# 1. 入力層（Phase 1: CSV / Phase 2: Google Sheets API）
# =============================================================================

def load_project_data(source: str, project_id: str, roi_circuit_id: str,
                      tlf_description: Optional[str], contributor: str, **kwargs) -> ProjectBundle:
    """入力ソースに応じてProjectBundleを返す"""
    if source.startswith("https://docs.google.com") or source.startswith("sheets:"):
        return load_from_sheets(source, project_id)
    return load_from_csv_dir(
        source, project_id, roi_circuit_id, tlf_description, contributor, **kwargs
    )


def load_from_csv_dir(dirpath: str, project_id: str, roi_circuit_id: str,
                      tlf_description: Optional[str], contributor: str,
                      roi_label: str = None, tlf_label: str = None,
                      cobrac_generated: bool = False,
                      cultivate_source: str = None,
                      project_kind: str = "bra",
                      id_format: str = "none") -> ProjectBundle:
    """
    5枚のCSVファイルからProjectBundleを読み込む。

    期待するファイル構成:
        {dirpath}/{project_id}_Project.csv      ← Projectシート（メタ情報）
        {dirpath}/{project_id}_References.csv
        {dirpath}/{project_id}_Circuits.csv
        {dirpath}/{project_id}_Connections.csv  （v3.1で取り込み対応）
        {dirpath}/{project_id}_FRG.csv

    Projectシートに記載された Review End Line（シート別の絶対行番号、ヘッダー込み）に従って
    各シートの読み取り範囲を制御する。
    Projectシートが存在しない、または Review End Line が読み取れない場合は警告を出して全行を読み込む。
    """
    logger.info(f"CSVディレクトリを読み込みます: {dirpath}/{project_id}_*.csv")
    _SHEET_STATS.clear()

    meta_path = os.path.join(dirpath, f"{project_id}_Project.csv")
    ref_path  = os.path.join(dirpath, f"{project_id}_References.csv")
    cir_path  = os.path.join(dirpath, f"{project_id}_Circuits.csv")
    con_path  = os.path.join(dirpath, f"{project_id}_Connections.csv")
    frg_path  = os.path.join(dirpath, f"{project_id}_FRG.csv")

    meta = _load_project_meta_csv(meta_path) if os.path.exists(meta_path) else ProjectMeta()
    if not os.path.exists(meta_path):
        logger.warning(f"Projectシートが見つかりません: {meta_path}。全行を読み込みます")

    project = ProjectData(
        project_id=project_id,
        roi_circuit_id=roi_circuit_id,
        tlf_description=tlf_description,
        # 第1表に記載があればそれを優先する（シートが一次情報のため）。
        # 無い場合はCLI引数にフォールバックする。
        contributor=meta.contributor or contributor,
        contributors=meta.contributors,
        description=meta.description,
        bra_version=meta.bra_version,
        public_comment=meta.public_comment,
        project_kind=project_kind,
        roi_label=roi_label,
        tlf_label=tlf_label,
        source_file=dirpath,
        cobrac_generated=cobrac_generated,
        cultivate_source=cultivate_source,
    )

    literatures    = _load_references_csv(ref_path, contributor,
                                          meta.references_review_endline) if os.path.exists(ref_path) else []
    local_circuits = _load_circuits_csv(cir_path, project_id,
                                        meta.circuits_review_endline,
                                        id_format)                       if os.path.exists(cir_path) else []
    connections    = _load_connections_csv(con_path, contributor,
                                           meta.connections_review_endline) if os.path.exists(con_path) else []
    if not os.path.exists(con_path):
        logger.warning(f"Connectionsシートが見つかりません: {con_path}")
    # v3.13: BIFのみのプロジェクトは FRG を持たないため、FRGシートを読まない。
    # テンプレート版の古いFRGシートが同梱されていると列解決が誤マッチしうるため、
    # 読み込み自体を行わない。
    if project_kind == "bif":
        nodes, edges, bif_circuit_ids = [], [], []
        if os.path.exists(frg_path) and (meta.frg_review_endline or 1) > 1:
            logger.warning(
                f"project_kind=bif のため FRGシートは読み込みません"
                f"（Review End Line[FRG]={meta.frg_review_endline} の記載は無視されます）"
            )
        else:
            logger.info("project_kind=bif のため FRGシートの読み込みを省略します")
    else:
        nodes, edges, bif_circuit_ids = _load_frg_csv(frg_path, project_id,
                                                      meta.frg_review_endline)

    # v3.4: シート復元のため、列順とDB列対応を保持する。
    # 各行の値そのものは本体テーブル（明示列 + extra JSONB）に入る。
    # v3.9: 全シートをヘッダー名解決に統一したため、対応表もリゾルバから作る。
    sheet_headers = {}
    for sheet, path, resolver in (
        ("references",  ref_path, _resolve_reference_columns),
        ("circuits",    cir_path, _resolve_circuit_columns),
        ("connections", con_path, _resolve_connection_columns),
        ("frg",         frg_path, _resolve_frg_columns),
    ):
        if sheet == "frg" and project_kind == "bif":
            continue
        if os.path.exists(path):
            hdr = _read_header(path)
            resolved = resolver(hdr)
            sheet_headers[sheet] = {
                "columns": hdr,
                "mapped": {str(i): k for k, i in resolved.items()},
            }

    # Projectシートは縦持ちで複数の表が積まれた構造のため、行＝エンティティに写せない。
    # 生の行列としてそのまま保持する。
    sheet_meta_rows = []
    if os.path.exists(meta_path):
        with open(meta_path, encoding="utf-8") as f:
            sheet_meta_rows = [r for r in csv.reader(f)]

    if nodes:
        project.root_node_id = nodes[0].node_id

    logger.info(
        f"読み込み完了: project_id={project_id}, "
        f"nodes={len(nodes)}, edges={len(edges)}, "
        f"circuits={len(local_circuits)}, connections={len(connections)}, "
        f"literatures={len(literatures)}"
    )
    return ProjectBundle(
        project=project, nodes=nodes, edges=edges,
        bif_circuit_ids=bif_circuit_ids,
        local_circuits=local_circuits, connections=connections,
        literatures=literatures,
        sheet_headers=sheet_headers, sheet_meta_rows=sheet_meta_rows,
        sheet_stats=dict(_SHEET_STATS),
    )


def _load_project_meta_csv(filepath: str) -> ProjectMeta:
    """
    Projectシートを読み込み ProjectMeta を返す。

    実テンプレートでは1枚のProjectシートに複数の表（Contributor情報、ReviewEndLine表、
    注記など）が縦に並んでいる。このため、"Sheet Name" と "Review End Line" を
    含むヘッダー行を走査して探し、その下の行から「シート名 → 値」のマップを構築する。

    想定フォーマット（実テンプレート準拠・縦持ち）:
        Contributor,Project ID,List of contributors,Description,BRA version
        <値1>,<値2>,...
        ,,,,
        Sheet Name,Review End Line,,,
        References,3,,,
        Circuits,5,,,
        Connections,4,,,
        FRG,5,,,
        ,"Note: fill in ""1"" if you do not register any data",,,

    シート名・ヘッダー名の大文字小文字は区別しない。
    Sheet Name 表が見つからない場合や値が読み取れない場合は警告を出して None として扱う。
    値が 1 の場合は「データ無し」を意味する仕様としてそのまま 1 を保持する（後段で0件読み込みとなる）。
    """
    logger.info(f"Projectシートを読み込みます: {filepath}")
    meta = ProjectMeta()

    try:
        with open(filepath, encoding="utf-8") as f:
            reader = csv.reader(f)
            rows = list(reader)
    except OSError as e:
        logger.warning(f"Projectシートの読み込みに失敗: {e}。全行を読み込みます")
        return meta

    if not rows:
        logger.warning(f"Projectシートが空です: {filepath}。全行を読み込みます")
        return meta

    # ReviewEndLine 表のヘッダー行（"Sheet Name" と "Review End Line" を含む行）を探す。
    # 見つかった行の列インデックスを記憶し、その下の行から「シート名 → 値」のマップを構築する。
    header_row_idx: Optional[int] = None
    sheet_name_col: Optional[int] = None
    review_value_col: Optional[int] = None

    for row_idx, row in enumerate(rows):
        sheet_col_candidate: Optional[int] = None
        review_col_candidate: Optional[int] = None
        for col_idx, cell in enumerate(row):
            if not isinstance(cell, str):
                continue
            normalized = cell.strip().lower()
            if normalized == PROJECT_META_SHEET_NAME_HEADER.lower():
                sheet_col_candidate = col_idx
            elif normalized == PROJECT_META_REVIEW_LINE_HEADER.lower():
                review_col_candidate = col_idx
        if sheet_col_candidate is not None and review_col_candidate is not None:
            header_row_idx   = row_idx
            sheet_name_col   = sheet_col_candidate
            review_value_col = review_col_candidate
            break

    if header_row_idx is None:
        logger.warning(
            f"Projectシートに '{PROJECT_META_SHEET_NAME_HEADER}' / "
            f"'{PROJECT_META_REVIEW_LINE_HEADER}' のヘッダー行が見つかりません。"
            f"全行を読み込みます"
        )
        return meta

    # ヘッダー行の下から、シート名→値のマップを構築する。
    # 空行や、シート名列が空・対象シート名以外の場合はスキップ。
    # ただし、シート名列に値があるが対象シート名ではない別表が始まった場合は打ち切る。
    sheet_to_raw: dict = {}
    target_names_lower = {name.lower() for name in PROJECT_META_SHEET_NAMES}

    for row in rows[header_row_idx + 1:]:
        if not row:
            continue
        sheet_cell = _safe_get(row, sheet_name_col) if sheet_name_col < len(row) else ""
        if not sheet_cell:
            # 空行は表の終わりまたは間の空白行として扱い、次行を見続ける。
            # （実テンプレートでは "Note: ..." 行や空欄行が表の直後に来る場合がある）
            continue
        sheet_cell_lower = sheet_cell.lower()
        if sheet_cell_lower not in target_names_lower:
            # 別セクションに入った可能性が高いのでここで打ち切る
            break
        value_cell = _safe_get(row, review_value_col) if review_value_col < len(row) else ""
        sheet_to_raw[sheet_cell_lower] = value_cell

    if not sheet_to_raw:
        logger.warning(
            f"Projectシートの '{PROJECT_META_SHEET_NAME_HEADER}' 表に対象シート名の行が"
            f"見つかりません。全行を読み込みます"
        )
        return meta

    # 各シートの値を解釈する
    def _parse_int(sheet_label: str) -> Optional[int]:
        raw = sheet_to_raw.get(sheet_label.lower())
        if raw is None:
            return None
        raw = raw.strip()
        if not raw:
            return None
        try:
            value = int(raw)
        except ValueError:
            logger.warning(
                f"{PROJECT_META_REVIEW_LINE_HEADER}[{sheet_label}] を整数変換できません（'{raw}'）。"
                f"このシートは全行読み込みにフォールバックします"
            )
            return None
        if value <= 1:
            # テンプレート注記: "fill in 1 if you do not register any data"
            # 値が1の場合は「ヘッダーのみ＝データ無し」を意味する。
            # その場合は0件として扱いたいので max_data_rows=0 となるよう review_endline=1 を返す。
            if value == 1:
                logger.info(
                    f"{PROJECT_META_REVIEW_LINE_HEADER}[{sheet_label}]=1（データ無し）として扱います"
                )
                return 1
            logger.warning(
                f"{PROJECT_META_REVIEW_LINE_HEADER}[{sheet_label}]={value} は不正な値です。"
                f"このシートは全行読み込みにフォールバックします"
            )
            return None
        return value

    # --- 第1表（Contributor / Project ID / ... / Public Comment）---
    # "Contributor" と "Project ID" を含むヘッダー行を探し、その次行を値とする。
    # 列の追加（Public Comment 等）に耐えるよう、位置ではなく列名で対応づける。
    _FIRST_TABLE_FIELDS = {
        "contributor":         "contributor",
        "list of contributors":"contributors",
        "description":         "description",
        "bra version":         "bra_version",
        "public comment":      "public_comment",
    }
    for i, row in enumerate(rows):
        low = [(c or "").strip().lower() for c in row]
        if "contributor" in low and "project id" in low and i + 1 < len(rows):
            values = rows[i + 1]
            found = []
            for j, name in enumerate(low):
                field = _FIRST_TABLE_FIELDS.get(name)
                if not field:
                    continue
                v = (values[j] if j < len(values) else "").strip()
                if v:
                    setattr(meta, field, v)
                    found.append(name)
            if found:
                logger.info(f"Projectシート第1表: {', '.join(found)}")
            unknown = [n for n in low
                       if n and n not in _FIRST_TABLE_FIELDS and n != "project id"]
            if unknown:
                logger.info(f"Projectシート第1表の未対応列（sheet_metaに原本を保持）: "
                            f"{', '.join(unknown)}")
            break
    else:
        logger.warning("Projectシート第1表（Contributor / Project ID …）が見つかりません")

    meta.references_review_endline  = _parse_int("References")
    meta.circuits_review_endline    = _parse_int("Circuits")
    meta.connections_review_endline = _parse_int("Connections")
    meta.frg_review_endline         = _parse_int("FRG")

    logger.info(
        f"Projectシート読み込み完了: {PROJECT_META_REVIEW_LINE_HEADER} = "
        f"References:{meta.references_review_endline}, "
        f"Circuits:{meta.circuits_review_endline}, "
        f"Connections:{meta.connections_review_endline}, "
        f"FRG:{meta.frg_review_endline}"
    )
    return meta


def _format_row_numbers(rows: list, limit: int = 10) -> str:
    shown = ", ".join(str(r) for r in rows[:limit])
    return shown + (f" …（他{len(rows) - limit}行）" if len(rows) > limit else "")


# シートごとの読み込み件数・読み飛ばし件数（bradb_import_log.notes に記録する）。
# load_from_csv_dir の開始時にクリアし、ProjectBundle.sheet_stats へ写す。
_SHEET_STATS: dict = {}


def _report_sheet_rows(sheet: str, key_label: str, review_endline: Optional[int],
                       n_loaded: int, rows_seen: int,
                       blank_rows: list, incomplete_rows: list) -> None:
    """シートの件数を記録し、Review End Line までの行を取り込めなかった場合に WARNING を出す。

    blank_rows / incomplete_rows はシート上の行番号（1-indexed・ヘッダー込み）。
    Review End Line 未指定時は末尾の空行・転記行が通常のため警告しない。
    """
    _SHEET_STATS[sheet] = {"loaded": n_loaded, "skipped": len(blank_rows) + len(incomplete_rows)}
    if not review_endline:
        return
    expected = review_endline - 1
    if n_loaded >= expected:
        return
    logger.warning(
        f"{sheet}シート: 読み込み件数 {n_loaded}件が Review End Line={review_endline} "
        f"から想定される {expected}件より少なくなっています"
    )
    if incomplete_rows:
        logger.warning(
            f"{sheet}シート: {key_label}が空のため{len(incomplete_rows)}行を読み飛ばしました"
            f"（シート行: {_format_row_numbers(incomplete_rows)}）"
        )
    if blank_rows:
        logger.warning(
            f"{sheet}シート: Review End Line の範囲内に空行が{len(blank_rows)}行あります"
            f"（シート行: {_format_row_numbers(blank_rows)}）"
        )
    if rows_seen < expected:
        logger.warning(
            f"{sheet}シート: CSVのデータ行が{rows_seen}行（シート{rows_seen + 1}行目）で終わっており、"
            f"Review End Line={review_endline} に達していません"
        )


def _classify_skipped_row(row: list, sheet_row_no: int,
                          blank_rows: list, incomplete_rows: list) -> None:
    if any((cell or "").strip() for cell in row):
        incomplete_rows.append(sheet_row_no)
    else:
        blank_rows.append(sheet_row_no)


def _load_references_csv(filepath: str, contributor: str, review_endline: Optional[int] = None) -> list:
    """
    Referencesシートを読み込みLiteratureDataのリストを返す。

    review_endline: シート上の絶対行番号（1-indexed・ヘッダー込み）。
                    指定された場合、シート上の review_endline 行までを取り込み対象とし、
                    1行目のヘッダーを除いたデータ行（review_endline - 1 行）を読み込む。
                    None の場合は全行を読み込む。
    """
    max_data_rows = (review_endline - 1) if review_endline else None
    literatures = []
    rows_seen = 0
    blank_rows, incomplete_rows = [], []
    with open(filepath, encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader, None) or []
        col = _resolve_reference_columns(header)
        for i, row in enumerate(reader):
            if max_data_rows is not None and i >= max_data_rows:
                break
            rows_seen += 1
            lit_id = _safe_get(row, col["literature_id"])
            if not lit_id:
                _classify_skipped_row(row, i + 2, blank_rows, incomplete_rows)
                continue
            literatures.append(LiteratureData(
                literature_id=lit_id,
                doi=_blank_if_placeholder(_safe_get(row, col["doi"])),
                alt_url=_blank_if_placeholder(_safe_get(row, col["alt_url"])),
                literature_type=_blank_if_placeholder(_safe_get(row, col["literature_type"])),
                bibtex=_safe_get(row, col["bibtex"]) or None,
                # v3.9: 従来まったく取り込まれていなかった書誌情報
                title=_blank_if_placeholder(_safe_get(row, col["title"])),
                authors=_blank_if_placeholder(_safe_get(row, col["authors"])),
                journal_name=_blank_if_placeholder(_safe_get(row, col["journal_name"])),
                contributor=contributor,
                sheet_contributor=_safe_get(row, col["contributor"]) or None,
                sheet_project_id=_safe_get(row, col["project_id"]) or None,
                extra=_extra_from_row(row, header, set(col.values())),
                source_row_no=i + 1,
            ))
    if review_endline:
        logger.info(f"Referencesシート: {len(literatures)}件 (Review End Line={review_endline})")
    else:
        logger.info(f"Referencesシート: {len(literatures)}件")
    _report_sheet_rows("References", "Literature ID", review_endline, len(literatures),
                       rows_seen, blank_rows, incomplete_rows)
    return literatures


def _split_region_layer(circuit_id: str, id_format: str) -> tuple:
    """Circuit IDから (region, layer) を導出する。

    id_format:
      "layer_first" : "<層>.<領野>" 形式（例: L3.A8m_L → region=A8m_L, layer=L3）
      "none"        : 導出しない（region=circuit_id, layer=None）

    層プレフィックスは将来変更されうる（L5 → L5IT 等）ため、
    値の集合や書式を一切仮定せず、最初のドットで分割するだけにとどめる。
    また Circuit ID のドットは体系によって意味が異なる（例: Cx.L2IT は
    "<名前空間>.<層>" 順）ため、導出は id_format の明示指定時のみ行う。
    """
    if id_format != "layer_first" or "." not in circuit_id:
        return circuit_id, None
    layer, _, region = circuit_id.partition(".")
    return (region or circuit_id), (layer or None)


def _load_circuits_csv(filepath: str, project_id: str, review_endline: Optional[int] = None,
                       id_format: str = "none") -> list:
    """
    Circuitsシートを読み込みLocalCircuitDataのリストを返す。
    v3.0: 全回路を候補として読み込む（Local/BIFの振り分けは実在照合 classify_circuits で後段決定）。

    review_endline: シート上の絶対行番号（1-indexed・ヘッダー込み）。
                    指定された場合、シート上の review_endline 行までを取り込み対象とする。
                    None の場合は全行を読み込む。
    """
    max_data_rows = (review_endline - 1) if review_endline else None
    local_circuits = []
    rows_seen = 0
    blank_rows, incomplete_rows = [], []
    with open(filepath, encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader, None) or []
        col = _resolve_circuit_columns(header)
        for i, row in enumerate(reader):
            if max_data_rows is not None and i >= max_data_rows:
                break
            rows_seen += 1
            circuit_id = _safe_get(row, col["circuit_id"])
            if not circuit_id:
                _classify_skipped_row(row, i + 2, blank_rows, incomplete_rows)
                continue
            # v3.0: Source of IDによる弾きを撤廃（原因①）。全回路を候補として読み込み、
            #       Local/BIF は後段の実在照合（classify_circuits）で決める。生値のまま保持。
            source_of_id = _safe_get(row, col["source_of_id"], "").strip()

            uniform_val = _safe_get(row, col["uniform"], "").lower()
            is_uniform = uniform_val in ("1", "1.0", "true", "yes")

            sub_str = _safe_get(row, col["sub_circuits"], "")
            sub_circuit_ids = _split_enumerated(sub_str) or None

            graph_order_str = _safe_get(row, col["graph_order"], "")
            try:
                graph_order = float(graph_order_str) if graph_order_str.strip() else None
            except ValueError:
                _agg_warn("graph_orderを数値変換できずNoneとして扱った", f"{circuit_id}='{graph_order_str}'")
                graph_order = None

            region, layer = _split_region_layer(circuit_id, id_format)

            local_circuits.append(LocalCircuitData(
                circuit_id=circuit_id,
                source_of_id=source_of_id,
                region=region,
                layer=layer,
                extra=_extra_from_row(row, header, set(col.values())),
                source_row_no=i + 1,
                names=_safe_get(row, col["names"]) or None,
                graph_order=graph_order,
                is_uniform=is_uniform,
                transmitter=_blank_if_placeholder(_safe_get(row, col["transmitter"])),
                modulation_type=_blank_if_placeholder(_safe_get(row, col["modulation_type"])),
                # v3.9: DDL v4 に列があるのに取り込まれていなかった項目
                size=_blank_if_placeholder(_safe_get(row, col["size"])),
                output_semantics_0=_blank_if_placeholder(_safe_get(row, col["output_semantics_0"])),
                physiological_data=_blank_if_placeholder(_safe_get(row, col["physiological_data"])),
                comments=_blank_if_placeholder(_safe_get(row, col["comments"])),
                super_class=_safe_get(row, col["super_class"]) or None,
                sheet_project_id=_safe_get(row, col["project_id"]) or None,
                sub_circuit_ids=sub_circuit_ids,
                contributor=_safe_get(row, col["contributor"]) or None,
            ))
    if review_endline:
        logger.info(f"Circuitsシート（ローカル定義）: {len(local_circuits)}件 (Review End Line={review_endline})")
    else:
        logger.info(f"Circuitsシート（ローカル定義）: {len(local_circuits)}件")
    _report_sheet_rows("Circuits", "Circuit ID", review_endline, len(local_circuits),
                       rows_seen, blank_rows, incomplete_rows)
    return local_circuits


def _normalize_relation(raw: str) -> Optional[str]:
    """Relation記号を正規化する。スプレッドシート由来の先頭アポストロフィを除去する。"""
    s = (raw or "").strip().lstrip("'")
    return s or None


# スプレッドシート上でセルが空であることを表す定型句。データとしては空扱いにする。
_PLACEHOLDER_VALUES = {"(no description)", "n/a", "na", "-", "#error: reference id"}


def _blank_if_placeholder(raw: str) -> Optional[str]:
    """'(No description)' 等のプレースホルダ文字列を None に正規化する。"""
    s = (raw or "").strip()
    if not s or s.lower() in _PLACEHOLDER_VALUES:
        return None
    return s


_REGION_CATEGORY_CANONICAL = {
    "roi": "ROI",
    "inroi": "inROI",
    "outroi": "outROI",
    "input": "Input",
    "output": "Output",
    "input/output": "Input/Output",
}


def _normalize_region_category(raw: str) -> Optional[str]:
    """Region Category をDDL v4.6のCHECK制約に合う表記へ正規化する。"""
    s = _blank_if_placeholder(raw)
    if s is None:
        return None
    return _REGION_CATEGORY_CANONICAL.get(s.lower(), s)


def _derive_flow(comments: str) -> Optional[str]:
    """Comments列の自由記述から投射の向きを導出する。

    Feedforward / Feedback はオントロジー 4.2.2 の属性に含まれず、
    BIFのComments列に自由記述される運用のため、導出値であることを明示して
    別プロパティに保持する（原文は comments にそのまま残す）。
    """
    s = (comments or "").strip().lower()
    if not s:
        return None
    if "feedforward" in s:
        return "Feedforward"
    if "feedback" in s:
        return "Feedback"
    return None


_RESOLVE_CACHE: dict = {}

# v3.14: 行単位で大量に出る警告を種類ごとに集約する。
# WholeBIF（Connection 742件）では Relation未記載だけで1,420行出ており、
# ログが4,000行を超えて本当に見るべきエラーが埋もれていた。
# 行ごとの詳細は DEBUG レベルで出す（--verbose 相当で確認可能）。
_WARN_AGG: dict = {}


def _agg_warn(category: str, example: str) -> None:
    """警告を種類ごとに数え、例を数件だけ保持する。行ごとの詳細はDEBUGへ。"""
    entry = _WARN_AGG.setdefault(category, {"count": 0, "examples": []})
    entry["count"] += 1
    if len(entry["examples"]) < 5:
        entry["examples"].append(example)
    logger.debug(f"{category}: {example}")


def _flush_warnings(stage: str) -> None:
    """集約した警告を種類ごとに1行で出力する。"""
    for category, entry in _WARN_AGG.items():
        more = " …" if entry["count"] > len(entry["examples"]) else ""
        logger.warning(f"[{stage}] {category}: {entry['count']}件"
                       f"（例: {', '.join(entry['examples'])}{more}）")
    _WARN_AGG.clear()


def _resolve_columns(header: list, matchers: list, fallback: dict,
                     sheet: str, start_at: int = 0, log_keys: tuple = ()) -> dict:
    """（v3.13）同一シート・同一ヘッダーの再解決はキャッシュを返し、ログを重複させない。"""
    key = (sheet, tuple(header or ()))
    if key in _RESOLVE_CACHE:
        return dict(_RESOLVE_CACHE[key])
    resolved = _resolve_columns_uncached(header, matchers, fallback, sheet, start_at, log_keys)
    _RESOLVE_CACHE[key] = dict(resolved)
    return resolved


def _resolve_columns_uncached(header: list, matchers: list, fallback: dict,
                              sheet: str, start_at: int = 0, log_keys: tuple = ()) -> dict:
    """シートのヘッダーから各列の位置を解決する（全シート共通）。

    付録Eの列番号は実テンプレートと食い違うため（実測で Connections の relation が7列、
    Circuits の Transmitter が2列、References の DOI が2列ずれていた）、列名で照合する。

    相対順序を保つため「まだ割り当てていない最初の一致列」を採る。
    start_at は探索開始位置で、FRGシートのように前半にCircuit側の同名列が
    並ぶシートで誤照合を避けるために使う。
    ヘッダーが取得できない場合のみフォールバックの固定インデックスを用いる。
    """
    if not header:
        logger.warning(f"{sheet}シートのヘッダーを取得できません。フォールバック列位置を使用します")
        return dict(fallback)
    norm = [(c or "").strip().lower() for c in header]
    used, resolved, missing = set(), {}, []

    def _pick(needles, exact: bool):
        """未割当の列から探す。exact=True は完全一致、False は部分一致。"""
        for i in range(start_at, len(norm)):
            if i in used:
                continue
            name = norm[i]
            # [WS] は数式用の作業列で、本来の項目名を含むことがある
            # （例: "[WS] inROI (for Region Category)"）。照合対象から除く。
            if name.startswith("[ws]"):
                continue
            if (name in needles) if exact else any(nd in name for nd in needles):
                return i
        return None

    # v3.10: 完全一致を先に試す。部分一致だけだと、同じ語を含む
    # 派生列（"Requirements Realization by Interface Review (LLM)" 等）が
    # 本来の列より手前にあるため、そちらに当たってしまう。
    for key, needles in matchers:
        found = _pick(needles, exact=True)
        if found is None:
            found = _pick(needles, exact=False)
        if found is not None:
            resolved[key] = found
            used.add(found)
        else:
            resolved[key] = fallback[key]
            missing.append(key)
    if missing:
        logger.warning(
            f"{sheet}シートの列をヘッダーから特定できません: {', '.join(missing)}。"
            "フォールバック列位置を使用します"
        )
    keys = log_keys or tuple(k for k, _ in matchers)[:8]
    logger.info(f"{sheet}列マップ: "
                + ", ".join(f"{k}={resolved[k]}" for k in keys if k in resolved))
    return resolved


def _resolve_connection_columns(header: list) -> dict:
    return _resolve_columns(header, CON_COLUMN_MATCHERS, CON_FALLBACK, "Connections",
                            log_keys=("sender","s_relation","s_notation","receiver",
                                      "r_relation","r_notation","reference_id","comments"))


def _resolve_circuit_columns(header: list) -> dict:
    return _resolve_columns(header, CIR_COLUMN_MATCHERS, CIR_FALLBACK, "Circuits",
                            log_keys=("circuit_id","source_of_id","sub_circuits",
                                      "uniform","transmitter","modulation_type"))


def _resolve_reference_columns(header: list) -> dict:
    return _resolve_columns(header, REF_COLUMN_MATCHERS, REF_FALLBACK, "References",
                            log_keys=("literature_id","doi","literature_type",
                                      "alt_url","title","authors"))


def _resolve_frg_columns(header: list) -> dict:
    # FRGシートは前半(0-27)がCircuit側の転記列で、同名の列が並ぶ。
    # Node ID 以降のみを探索して誤照合を避ける。
    return _resolve_columns(header, FRG_COLUMN_MATCHERS, FRG_FALLBACK, "FRG",
                            start_at=FRG_BODY_START,
                            log_keys=("node_id","subnodes","circuit_id","projected",
                                      "region_category","interface","implementation",
                                      "capability"))


def _load_connections_csv(filepath: str, contributor: str,
                          review_endline: Optional[int] = None) -> list:
    """Connectionsシートを読み込みConnectionDataのリストを返す。

    列マッピング（付録E）:
      A(1):  Sender Circuit ID   ★
      D(4):  Receiver Circuit ID ★
      H(8):  Reference ID        ★
      I(9):  Sender Relation     ★（粒度関係。投射の向きではない）
      J(10): Receiver Relation   ★（同上）
      K(11): Taxon / L(12): Measurement method
      M(13): Pointers on literature / N(14): Pointers on figure
      AE(31): Contributor        ★
      Comments列は列位置未確定のためヘッダー名から解決する。
    """
    max_data_rows = (review_endline - 1) if review_endline else None
    connections = []
    rows_seen = 0
    blank_rows, incomplete_rows = [], []
    with open(filepath, encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        col = _resolve_connection_columns(header)
        for i, row in enumerate(reader):
            if max_data_rows is not None and i >= max_data_rows:
                break
            rows_seen += 1
            sender   = _safe_get(row, col["sender"]).strip()
            receiver = _safe_get(row, col["receiver"]).strip()
            if not sender or not receiver:
                _classify_skipped_row(row, i + 2, blank_rows, incomplete_rows)
                continue
            comments = _safe_get(row, col["comments"]) or None
            connections.append(ConnectionData(
                sender_circuit_id=sender,
                receiver_circuit_id=receiver,
                source_row_no=i + 1,
                reference_id=_blank_if_placeholder(_safe_get(row, col["reference_id"])),
                sender_relation=_normalize_relation(_safe_get(row, col["s_relation"])),
                receiver_relation=_normalize_relation(_safe_get(row, col["r_relation"])),
                sender_notation=_blank_if_placeholder(_safe_get(row, col["s_notation"])),
                receiver_notation=_blank_if_placeholder(_safe_get(row, col["r_notation"])),
                size=_blank_if_placeholder(_safe_get(row, col["size"])),
                in_depth_literature=_blank_if_placeholder(_safe_get(row, col["in_depth"])),
                taxon=_blank_if_placeholder(_safe_get(row, col["taxon"])),
                extra=_extra_from_row(row, header, set(col.values())),
                measurement_method=_safe_get(row, col["measurement"]) or None,
                pointers_on_literature=_safe_get(row, col["pointers_lit"]) or None,
                pointers_on_figure=_safe_get(row, col["pointers_fig"]) or None,
                comments=comments,
                derived_flow=_derive_flow(comments),
                contributor=_safe_get(row, col["contributor"]) or contributor,
                sheet_project_id=_safe_get(row, col["project_id"]) or None,
            ))
    logger.info(f"Connectionsシート: {len(connections)}件"
                + (f" (Review End Line={review_endline})" if review_endline else ""))
    _report_sheet_rows("Connections", "Sender / Receiver Circuit ID", review_endline,
                       len(connections), rows_seen, blank_rows, incomplete_rows)
    return connections


def _load_frg_csv(filepath: str, project_id: str, review_endline: Optional[int] = None) -> tuple:
    """
    FRGシートを読み込み（nodes, edges, bif_circuit_ids）を返す。

    列マッピング（付録E）:
      AC(29): Node ID          → node_id・node_role（プレフィックスで判定）
      AD(30): Subnodes         → SUBNODEエッジ
      AE(31): Circuit ID       → MAPS_TO_BIFエッジ（U.ノードのみ）
      AF(32): Projected Circuits → PROJECTS_TOエッジ
      BA(53): Capability&Mechanism → capability / implementation（区切り文字で分割）
      BI(61): Requirements     → requirements
      BK(63): Output Semantics → output_semantics
      BM(65): Comments         → comments

    review_endline: シート上の絶対行番号（1-indexed・ヘッダー込み）。
                    指定された場合、シート上の review_endline 行までを取り込み対象とする。
                    None の場合は全行を読み込む。
    """
    max_data_rows = (review_endline - 1) if review_endline else None
    nodes = []
    edges = []
    bif_circuit_ids_set = set()
    rows_seen = 0
    blank_rows, incomplete_rows = [], []

    with open(filepath, encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader, None) or []
        col = _resolve_frg_columns(header)
        for i, row in enumerate(reader):
            if max_data_rows is not None and i >= max_data_rows:
                break
            rows_seen += 1
            node_id = _safe_get(row, col["node_id"])
            if not node_id:
                # 前半(0-27)は Circuit 側の転記列のため、本体列のみで空行を判定する
                _classify_skipped_row(row[FRG_BODY_START:], i + 2, blank_rows, incomplete_rows)
                continue

            node_role = _detect_node_role(node_id)
            capability_mechanism = _safe_get(row, col["capability"], "")
            capability, mechanism = _split_capability_mechanism(capability_mechanism)
            subnode_ids = _split_enumerated(_safe_get(row, col["subnodes"], ""))
            projected_ids = _split_enumerated(_safe_get(row, col["projected"], ""))

            nodes.append(BRANode(
                node_id=node_id,
                project_id=project_id,
                node_role=node_role,
                capability=capability or None,
                requirements=_safe_get(row, col["requirements"]) or None,
                output_semantics=_safe_get(row, col["output_semantics"]) or None,
                # v3.9: Interface / Implementation / Region Category は
                # テンプレートに実列がある。従来 interface に Projected Circuits を
                # 代入し、implementation は Capability&Mechanism の分割で代用していた。
                # 分割後半は Mechanism であり、Implementation とは別概念
                # （BRA Data Review Manual 表8）。
                interface=_safe_get(row, col["interface"]) or None,
                implementation=_safe_get(row, col["implementation"]) or None,
                mechanism=mechanism,
                region_category=_normalize_region_category(_safe_get(row, col["region_category"])),
                comments=_safe_get(row, col["comments"]) or None,
                circuit_id=_safe_get(row, col["circuit_id"]) or None,
                subnodes=subnode_ids or None,
                projected_circuits=projected_ids or None,
                capability_mechanism=capability_mechanism or None,
                implementation_of_uniform_circuit=(
                    _safe_get(row, col["implementation_of_uniform_circuit"]) or None),
                requirements_realization_by_interface=(
                    _safe_get(row, col["requirements_realization_by_interface"]) or None),
                extra=_extra_from_row(row, header, set(col.values())),
                source_row_no=i + 1,
            ))

            # SUBNODEエッジ（AD列: Subnodes）
            for order_idx, sub_id in enumerate(subnode_ids):
                edges.append(BRAEdge(
                    edge_type="SUBNODE",
                    from_node_id=node_id,
                    to_node_id=sub_id,
                    order=order_idx + 1,
                ))

            # MAPS_TO_BIFエッジ（AE列: Circuit ID・U.ノードのみ）
            # オントロジー 7.3: bra:UniformNode のみが refersToCircuit を持つ（cardinality 1）。
            # 非U.ノードでのCircuit ID指定はオントロジー7.3違反（付録D 421は別の意味）。
            circuit_id = _safe_get(row, col["circuit_id"], "")
            if circuit_id and node_role == "Uniform":
                bif_circuit_ids_set.add(circuit_id)
                edges.append(BRAEdge(
                    edge_type="MAPS_TO_BIF",
                    from_node_id=node_id,
                    to_node_id=circuit_id,
                ))
            elif circuit_id:
                logger.warning(
                    f"ノード {node_id}（{node_role}）にCircuit IDが指定されていますが、"
                    "Circuit参照はU.（Uniform）ノードのみです（オントロジー7.3）。無視します"
                )

            # PROJECTS_TOエッジ（AF列: Projected Circuits）
            for target_id in projected_ids:
                edges.append(BRAEdge(
                    edge_type="PROJECTS_TO",
                    from_node_id=node_id,
                    to_node_id=target_id,
                ))

    if review_endline:
        logger.info(
            f"FRGシート: nodes={len(nodes)}, edges={len(edges)}, "
            f"bif_circuits={len(bif_circuit_ids_set)} (Review End Line={review_endline})"
        )
    else:
        logger.info(
            f"FRGシート: nodes={len(nodes)}, edges={len(edges)}, "
            f"bif_circuits={len(bif_circuit_ids_set)}"
        )
    _report_sheet_rows("FRG", "Node ID", review_endline, len(nodes),
                       rows_seen, blank_rows, incomplete_rows)
    return nodes, edges, list(bif_circuit_ids_set)


def _detect_node_role(node_id: str) -> str:
    """Node IDのプレフィックスからnode_roleを判定する（オントロジー文書 5.1節）"""
    for prefix, role in NODE_ROLE_MAP.items():
        if node_id.startswith(prefix):
            return role
    logger.warning(f"未知のNode IDプレフィックス: {node_id}。'Capability'として扱います")
    return "Capability"


def _split_capability_mechanism(raw: str) -> tuple:
    """
    Capability&Mechanismフィールドを区切り文字で分割し
    (capability, implementation)のタプルを返す。
    区切り文字: <<mechanism to realize the capability>>（オントロジー文書 5.6節）
    """
    if not raw or not raw.strip():
        return None, None
    if CAPABILITY_MECHANISM_DELIMITER not in raw:
        return raw.strip() or None, None
    head, _, rest = raw.partition(CAPABILITY_MECHANISM_DELIMITER)
    # 2つ目の区切り以降（粗い符号化スキームでの機構）は mechanism に含めない
    mech, sep, coding = rest.partition(CODING_SCHEME_DELIMITER)
    if sep and coding.strip():
        logger.debug("Capability&Mechanism: 符号化スキーム部を分離しました")
    return head.strip() or None, mech.strip() or None


def _safe_get(row: list, index: int, default: str = "") -> str:
    """リストのインデックス範囲外アクセスを安全に処理する"""
    try:
        return row[index].strip()
    except IndexError:
        return default


def load_from_sheets(source: str, project_id: str) -> ProjectBundle:
    """Google Sheets APIからProjectBundleを読み込む（Phase 2実装予定・スタブ）"""
    raise NotImplementedError(
        "Google Sheets API入力はPhase 2で実装予定です。"
        "現在はCSV/TSVファイルを使用してください。"
    )


# =============================================================================
# 2. バリデーション
# =============================================================================

VALID_NODE_ROLES   = {"Requirement", "Capability", "Uniform", "Assembly"}
VALID_EDGE_TYPES   = {"SUBNODE", "PROJECTS_TO", "MAPS_TO_BIF", "MAPS_TO_LOCAL",
                      "PROJECTS", "HAS_SUBCIRCUIT"}
# v3.1: BIF由来Circuitはオントロジー由来のIDを持つため値域を拡張
VALID_SOURCE_OF_ID = {"makeshift", "collection", "reference",
                      "dhba", "mba", "uberon", "bna"}
VALID_CULTIVATE    = {"HARVEST", "GRAFT", None}
# v3.0: 外部オントロジー（この由来はWholeBIFに載る前提＝BIF側）。分類には使わず整合性警告に使用。
ONTOLOGY_SOURCES   = {"dhba", "mba", "uberon", "bna"}


def validate(bundle: ProjectBundle) -> None:
    """ProjectBundleの整合性を検証する。問題があればValueErrorを送出する。"""
    errors = []
    p = bundle.project

    if not p.project_id:
        errors.append("project_idが空です")
    if not p.roi_circuit_id:
        errors.append("roi_circuit_idが空です")
    if p.project_kind not in ("bra", "bif"):
        errors.append(f"project_kindが不正: {p.project_kind}")
    # BIFのみを登録するプロジェクトはTLFを持たない（BRA駆動開発が認める形式）
    if p.project_kind == "bra" and not p.tlf_description:
        errors.append("tlf_descriptionが空です（project_kind='bra'では必須）")
    if not p.contributor:
        errors.append("contributorが空です")
    if p.cultivate_source not in VALID_CULTIVATE:
        errors.append(f"cultivate_sourceが不正: {p.cultivate_source}")

    node_ids = set()
    for i, node in enumerate(bundle.nodes):
        if not node.node_id:
            errors.append(f"nodes[{i}]: node_idが空です")
            continue
        if node.node_id in node_ids:
            errors.append(f"nodes[{i}]: node_id重複: {node.node_id}")
        node_ids.add(node.node_id)
        if node.node_role not in VALID_NODE_ROLES:
            errors.append(f"nodes[{i}] {node.node_id}: node_roleが不正: {node.node_role}")

    for i, edge in enumerate(bundle.edges):
        if edge.edge_type not in VALID_EDGE_TYPES:
            errors.append(f"edges[{i}]: edge_typeが不正: {edge.edge_type}")
        if edge.edge_type in ("SUBNODE", "PROJECTS_TO"):
            if edge.from_node_id not in node_ids:
                errors.append(f"edges[{i}]: from_node_id未定義: {edge.from_node_id}")

    for i, lc in enumerate(bundle.local_circuits):
        if lc.source_of_id not in VALID_SOURCE_OF_ID:
            errors.append(f"local_circuits[{i}]: source_of_idが不正: {lc.source_of_id}")
        if lc.circuit_kind not in ("local", "bif"):
            errors.append(f"local_circuits[{i}]: circuit_kindが不正: {lc.circuit_kind}")
        if not lc.is_uniform and not lc.sub_circuit_ids:
            # オントロジー 4.1.2: Collection CircuitはSub-Circuitsで構成要素を定義する
            _agg_warn("非UniformだがSub-Circuits未記載（エラー120相当）", lc.circuit_id)

    # Connection検証。
    # v3.13: 「SenderはUniform Circuitでなければならない（エラー203）」の検査を撤去した。
    # エラーコード203は廃止されており、Collection Circuit を投射の起点とする記述が
    # 実データで正当に使われている（例: LEC_s, LEC.L2fan）。
    # v3.15: 参照先Circuitの存在検査（エラー202 / 224 / 121）はここでは行わない。
    # 当プロジェクトのCircuitsシートだけを見ると、WholeBIF など事前登録済みの
    # Circuit への参照まで「未定義」と判定してしまうため。
    # DB上の全Circuitに照らした判定を write_to_age() で行う。
    for i, cn in enumerate(bundle.connections):
        if not cn.sender_circuit_id:
            errors.append(f"connections[{i}]: Sender Circuit IDが空です（エラー201相当）")
        if not cn.receiver_circuit_id:
            errors.append(f"connections[{i}]: Receiver Circuit IDが空です（エラー219相当）")
        for label, rel in (("Sender", cn.sender_relation), ("Receiver", cn.receiver_relation)):
            if rel is None:
                _agg_warn(f"{label} Relation未記載（必須項目）", f"[{i}]")
            elif rel not in VALID_RELATION_SYMBOLS:
                errors.append(f"connections[{i}]: {label} Relationが不正: {rel}")
        if not cn.reference_id:
            _agg_warn("Reference ID未記載（エラー252相当）", f"[{i}]")

    _flush_warnings("検証")

    if errors:
        raise ValueError("バリデーションエラー:\n" + "\n".join(f"  - {e}" for e in errors))

    logger.info(
        f"バリデーション通過: "
        f"{len(bundle.nodes)}ノード, {len(bundle.edges)}エッジ, "
        f"{len(bundle.local_circuits)}Circuit, {len(bundle.connections)}Connection, "
        f"{len(bundle.literatures)}文献"
    )


# =============================================================================
# 2.5 認可照合（承認済みBIFプロジェクト由来Circuitの実在確認）
# =============================================================================

def _normalize_source_of_id(raw: str) -> str:
    """source_of_id を bradb_local_circuits の値域へ正規化する。

    実データの「Source of ID」列は文献引用（例: [Amit, 1994]）を持つことがあり、
    これは §4.1.3 の [Reference ID]（文献ベース定義）カテゴリに対応するため 'reference' とする。

    v3.1: オントロジー由来（dhba/mba/uberon/bna）を値域に含め、そのまま保持する。
    BIF由来Circuitは本来オントロジー由来のIDを持つため、makeshiftへ潰すと出所が失われる。
    """
    s = (raw or "").strip()
    if re.match(r"^\[.*\]$", s):            # 文献引用 [...] → reference
        return "reference"
    low = s.lower()
    if low in VALID_SOURCE_OF_ID:
        return low
    # 由来不明・空・オントロジー由来（Local化は本来異常）→ 暫定的定義として makeshift
    return "makeshift"


def _register_as_bif_master(bundle: ProjectBundle) -> None:
    """project_kind='bif' のとき、Circuitsシートの全回路をBIF正本として登録する。

    照合は行わない。このプロジェクト自身がBIFの正本を定義するためで、
    認可の根拠として approval_source に自身の project_id（版数込み）を記録する。
    """
    p = bundle.project
    now = datetime.now().isoformat()
    for lc in bundle.local_circuits:
        lc.circuit_kind    = "bif"
        lc.approval_status = "approved"
        lc.approval_source = p.project_id
        lc.verified_at     = now
        lc.source_of_id    = _normalize_source_of_id(lc.source_of_id)
        if lc.contributor is None:
            lc.contributor = p.contributor
    for cn in bundle.connections:
        cn.approval_status = "approved"
        cn.approval_source = p.project_id
        cn.verified_at     = now
    bundle.bif_circuit_ids = []
    logger.info(
        f"BIF正本として登録します: Circuit={len(bundle.local_circuits)}件, "
        f"Connection={len(bundle.connections)}件, approval_source={p.project_id}"
    )


def classify_circuits(bundle: ProjectBundle, db_config: dict) -> None:
    """v3.1: 承認済みBIFプロジェクト由来のCircuitと照合し、回路をBIF/Localに分類する。

    判定軸（田和辻さんの確認により確定・v3.0から変更なし）:
      - Circuit ID がBIFの正本に実在する → BIFCircuit（ID参照）
      - 実在しない（作りかけ・審査前など） → LocalCircuit（本体に実体格納）
    Source of ID は分類には使わない（メタ情報。整合性警告にのみ ONTOLOGY_SOURCES を使用）。

    v3.1での変更:
      照合先を WholeBIF-RDB（外部DB）から BRA-DB 自身へ移した。BIFの正本は
      「BIFのみを登録するプロジェクト」としてBRA-DBに取り込まれるため、
      照合は bradb_local_circuits の circuit_kind='bif' かつ
      approval_status='approved' な行に対して行えばよく、外部接続が不要になる。
      これに伴い --wb_* は廃止した。

    本関数は bundle を破壊的に更新する:
      - bundle.bif_circuit_ids : BIFCircuit頂点を作る対象（実在かつFRG参照された回路）
      - bundle.local_circuits  : LocalCircuit頂点/行を作る対象（実在しない回路。source正規化済み）
      - bundle.edges           : MAPS_TO_BIF のうち Local に該当するものを MAPS_TO_LOCAL へ付け替え
    """
    if bundle.project.project_kind == "bif":
        _register_as_bif_master(bundle)
        return

    # FRGのU.ノードが参照する回路（暫定的にMAPS_TO_BIFとして読み込まれている）
    referenced_ids = set(bundle.bif_circuit_ids)
    # Circuitsシートに定義された回路（全件・生source）
    defs = {lc.circuit_id: lc for lc in bundle.local_circuits}
    all_ids = referenced_ids | set(defs.keys())

    if not all_ids:
        logger.info("照合対象のCircuitがありません")
        bundle.bif_circuit_ids = []
        bundle.local_circuits = []
        return

    logger.info(
        f"承認済みBIF Circuitに照合します: {len(all_ids)}件 "
        f"→ {db_config['host']}/{db_config['dbname']}"
    )
    try:
        wb_conn = psycopg2.connect(**db_config)
    except Exception as e:
        raise RuntimeError(f"BRA-DB接続に失敗しました（認可照合のため必須）: {e}") from e
    try:
        with wb_conn.cursor() as cur:
            cur.execute(
                """
                SELECT circuit_id FROM bradb_local_circuits
                WHERE circuit_id = ANY(%s)
                  AND circuit_kind = 'bif'
                  AND approval_status = 'approved'
                """,
                (list(all_ids),)
            )
            present = {row[0] for row in cur.fetchall()}
    except Exception as e:
        raise RuntimeError(f"認可照合クエリでエラー: {e}") from e
    finally:
        wb_conn.close()

    if not present:
        logger.warning(
            "承認済みBIF Circuitが1件も見つかりませんでした。"
            "BIFプロジェクトが未取り込みの可能性があります"
            "（全回路がLocalCircuitとして登録されます）"
        )

    bif_ids   = all_ids & present          # 実在 → BIF
    local_ids = all_ids - present          # 不在 → Local

    # BIFCircuit頂点は「FRGから参照され、かつ実在する」回路のみ作る（参照専用ノード）
    bundle.bif_circuit_ids = sorted(referenced_ids & bif_ids)

    # LocalCircuit（頂点/行）: 実在しない回路。Circuits定義があれば属性つき、無ければ最小。
    local_list = []
    for cid in sorted(local_ids):
        if cid in defs:
            lc = defs[cid]
            raw_src = lc.source_of_id
            if (raw_src or "").strip().lower() in ONTOLOGY_SOURCES:
                logger.warning(
                    f"回路 {cid} はオントロジー由来({raw_src})だが承認済みBIFに不在。"
                    "本来BIFのはずで要確認（暫定Localとして格納）。"
                )
            lc.source_of_id    = _normalize_source_of_id(raw_src)
            lc.circuit_kind    = "local"
            lc.approval_status = "unverified"
            if lc.contributor is None:
                lc.contributor = bundle.project.contributor
            local_list.append(lc)
        else:
            # FRGから参照されるがCircuitsシート未定義 → 最小情報でLocal登録
            local_list.append(LocalCircuitData(
                circuit_id=cid,
                source_of_id="makeshift",
                contributor=bundle.project.contributor,
            ))
    bundle.local_circuits = local_list

    # エッジ再分類: MAPS_TO_BIF のうち参照先がLocalなら MAPS_TO_LOCAL に付け替える
    reclassified = 0
    for edge in bundle.edges:
        if edge.edge_type == "MAPS_TO_BIF" and edge.to_node_id in local_ids:
            edge.edge_type = "MAPS_TO_LOCAL"
            reclassified += 1

    logger.info(
        f"分類完了: BIF={len(bundle.bif_circuit_ids)}件, Local={len(bundle.local_circuits)}件"
        f"（MAPS_TO_LOCALへ付け替え {reclassified}件）"
    )



def write_to_sql(cur, bundle: ProjectBundle) -> int:
    """bradb_projectsにINSERT し project_keyを返す。LocalCircuit・文献も書き込む。"""
    p = bundle.project
    logger.info(f"SQL層に書き込みます: project_id={p.project_id}")

    cur.execute("""
        INSERT INTO bradb_projects (
            project_id, project_kind, roi_circuit_id, roi_label,
            tlf_description, tlf_label,
            contributor, contributors, description,
            root_node_id, source_file,
            cobrac_generated, cultivate_source,
            sheet_headers, sheet_meta,
            bra_version, public_comment,
            import_status, version
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                  'imported', 1)
        ON CONFLICT (project_id) DO UPDATE SET
            project_kind     = EXCLUDED.project_kind,
            roi_circuit_id   = EXCLUDED.roi_circuit_id,
            roi_label        = EXCLUDED.roi_label,
            tlf_description  = EXCLUDED.tlf_description,
            tlf_label        = EXCLUDED.tlf_label,
            contributor      = EXCLUDED.contributor,
            contributors     = EXCLUDED.contributors,
            description      = EXCLUDED.description,
            root_node_id     = EXCLUDED.root_node_id,
            source_file      = EXCLUDED.source_file,
            cobrac_generated = EXCLUDED.cobrac_generated,
            cultivate_source = EXCLUDED.cultivate_source,
            sheet_headers    = EXCLUDED.sheet_headers,
            sheet_meta       = EXCLUDED.sheet_meta,
            bra_version      = EXCLUDED.bra_version,
            public_comment   = EXCLUDED.public_comment,
            import_status    = 'imported',
            version          = bradb_projects.version + 1,
            updated_at       = NOW()
        RETURNING project_key, version, (xmax = 0) AS was_inserted
    """, (
        p.project_id, p.project_kind, p.roi_circuit_id, p.roi_label,
        p.tlf_description, p.tlf_label,
        p.contributor, p.contributors, p.description,
        p.root_node_id, p.source_file,
        p.cobrac_generated, p.cultivate_source,
        json.dumps(bundle.sheet_headers, ensure_ascii=False) if bundle.sheet_headers else None,
        json.dumps(bundle.sheet_meta_rows, ensure_ascii=False) if bundle.sheet_meta_rows else None,
        p.bra_version, p.public_comment,
    ))
    # v3.16: --replace でもプロジェクト行を削除せず更新する（project_key を維持）。
    # Circuit の定義元（origin_project_key）がプロジェクト行を指しているため、
    # 行を作り直すと定義元が外れてしまう。
    row = cur.fetchone()
    project_key = row["project_key"]
    if row["was_inserted"]:
        logger.info(f"bradb_projects INSERT完了: project_key={project_key}")
    else:
        logger.info(f"bradb_projects 更新完了: project_key={project_key}（version {row['version']}）")

    # v3.3: 自プロジェクトが定義したCircuit（および定義元不明のもの）は更新する。
    # circuit_id はDB全体でUNIQUEな共有語彙のため、他プロジェクトが定義済みの
    # Circuitは書き換えず、警告のうえスキップする。
    n_inserted = n_updated = 0
    foreign_ids = []
    for lc in bundle.local_circuits:
        sub_json = json.dumps(lc.sub_circuit_ids, ensure_ascii=False) if lc.sub_circuit_ids else None
        cur.execute("""
            INSERT INTO bradb_local_circuits (
                circuit_id, circuit_kind, source_of_id, names, graph_order,
                is_uniform, transmitter, modulation_type, sub_circuit_ids, contributor,
                region, layer, approval_status, approval_source, verified_at,
                origin_project_key, extra, source_row_no,
                size, output_semantics_0, physiological_data, comments,
                super_class, sheet_project_id
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                      %s, %s, %s, %s, %s, %s)
            ON CONFLICT (circuit_id) DO UPDATE SET
                circuit_kind       = EXCLUDED.circuit_kind,
                source_of_id       = EXCLUDED.source_of_id,
                names              = EXCLUDED.names,
                graph_order        = EXCLUDED.graph_order,
                is_uniform         = EXCLUDED.is_uniform,
                transmitter        = EXCLUDED.transmitter,
                modulation_type    = EXCLUDED.modulation_type,
                sub_circuit_ids    = EXCLUDED.sub_circuit_ids,
                contributor        = EXCLUDED.contributor,
                region             = EXCLUDED.region,
                layer              = EXCLUDED.layer,
                approval_status    = EXCLUDED.approval_status,
                approval_source    = EXCLUDED.approval_source,
                verified_at        = EXCLUDED.verified_at,
                origin_project_key = EXCLUDED.origin_project_key,
                extra              = EXCLUDED.extra,
                source_row_no      = EXCLUDED.source_row_no,
                size               = EXCLUDED.size,
                output_semantics_0 = EXCLUDED.output_semantics_0,
                physiological_data = EXCLUDED.physiological_data,
                comments           = EXCLUDED.comments,
                super_class        = EXCLUDED.super_class,
                sheet_project_id   = EXCLUDED.sheet_project_id,
                updated_at         = NOW()
            WHERE bradb_local_circuits.origin_project_key IS NULL
               OR bradb_local_circuits.origin_project_key = EXCLUDED.origin_project_key
            RETURNING local_circuit_key, (xmax = 0) AS was_inserted
        """, (
            lc.circuit_id, lc.circuit_kind, lc.source_of_id, lc.names, lc.graph_order,
            lc.is_uniform, lc.transmitter, lc.modulation_type,
            sub_json, lc.contributor or p.contributor,
            lc.region, lc.layer, lc.approval_status, lc.approval_source, lc.verified_at,
            project_key,
            json.dumps(lc.extra, ensure_ascii=False) if lc.extra else None,
            lc.source_row_no,
            lc.size, lc.output_semantics_0, lc.physiological_data, lc.comments,
            lc.super_class, lc.sheet_project_id,
        ))
        row = cur.fetchone()
        if row is None:
            foreign_ids.append(lc.circuit_id)
        elif row["was_inserted"]:
            n_inserted += 1
        else:
            n_updated += 1
    logger.info(f"bradb_local_circuits 書き込み完了: 新規{n_inserted}件 / 更新{n_updated}件"
                + (f" / 他プロジェクト定義のためスキップ{len(foreign_ids)}件" if foreign_ids else ""))
    # v3.16: グラフ層でも書き換えないよう引き渡す（従来はAGE側だけ定義元を上書きしていた）
    bundle.foreign_circuit_ids = set(foreign_ids)
    if foreign_ids:
        logger.warning(
            f"他プロジェクトが定義済みのcircuit_idを{len(foreign_ids)}件スキップしました: "
            f"{', '.join(foreign_ids[:5])}"
            + (" ..." if len(foreign_ids) > 5 else "")
            + "。共有語彙のため定義元以外からは書き換えません"
        )

    n_lit_inserted = n_lit_updated = 0
    for lit in bundle.literatures:
        cur.execute("""
            INSERT INTO bradb_literature (
                literature_id, doi, url, literature_type, bibtex, contributor,
                title, authors, journal_name, extra, source_row_no,
                sheet_contributor, sheet_project_id
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (literature_id) DO UPDATE SET
                doi             = EXCLUDED.doi,
                url             = EXCLUDED.url,
                literature_type = EXCLUDED.literature_type,
                bibtex          = EXCLUDED.bibtex,
                title           = EXCLUDED.title,
                authors         = EXCLUDED.authors,
                journal_name    = EXCLUDED.journal_name,
                contributor     = EXCLUDED.contributor,
                extra           = EXCLUDED.extra,
                source_row_no   = EXCLUDED.source_row_no,
                sheet_contributor = EXCLUDED.sheet_contributor,
                sheet_project_id  = EXCLUDED.sheet_project_id,
                updated_at      = NOW()
            RETURNING (xmax = 0) AS was_inserted
        """, (
            lit.literature_id, lit.doi, lit.alt_url,
            lit.literature_type, lit.bibtex, lit.contributor,
            lit.title, lit.authors, lit.journal_name,
            json.dumps(lit.extra, ensure_ascii=False) if lit.extra else None,
            lit.source_row_no,
            lit.sheet_contributor, lit.sheet_project_id,
        ))
        row = cur.fetchone()
        if row and row["was_inserted"]:
            n_lit_inserted += 1
        else:
            n_lit_updated += 1
        cur.execute("""
            INSERT INTO bradb_project_literature (project_key, literature_key, contributor)
            SELECT %s, literature_key, %s
            FROM bradb_literature WHERE literature_id = %s
            ON CONFLICT DO NOTHING
        """, (project_key, p.contributor, lit.literature_id))
    logger.info(f"bradb_literature 書き込み完了: 新規{n_lit_inserted}件 / 更新{n_lit_updated}件"
                "（文献はDOI単位の共有マスタのため --replace では削除しない）")

    # --- v3.4: BRANodeの現在状態（SQL層が属性の正） ---
    for nd in bundle.nodes:
        cur.execute("""
            INSERT INTO bradb_bra_nodes (
                project_key, node_id, source_row_no, node_role,
                capability, requirements, output_semantics, interface,
                implementation, mechanism, region_category, circuit_id, comments,
                subnodes, projected_circuits, capability_mechanism,
                implementation_of_uniform_circuit, requirements_realization_by_interface,
                extra, contributor
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                      %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (project_key, node_id) DO UPDATE SET
                source_row_no    = EXCLUDED.source_row_no,
                node_role        = EXCLUDED.node_role,
                capability       = EXCLUDED.capability,
                requirements     = EXCLUDED.requirements,
                output_semantics = EXCLUDED.output_semantics,
                interface        = EXCLUDED.interface,
                implementation   = EXCLUDED.implementation,
                mechanism        = EXCLUDED.mechanism,
                region_category  = EXCLUDED.region_category,
                circuit_id       = EXCLUDED.circuit_id,
                comments         = EXCLUDED.comments,
                subnodes         = EXCLUDED.subnodes,
                projected_circuits   = EXCLUDED.projected_circuits,
                capability_mechanism = EXCLUDED.capability_mechanism,
                implementation_of_uniform_circuit =
                    EXCLUDED.implementation_of_uniform_circuit,
                requirements_realization_by_interface =
                    EXCLUDED.requirements_realization_by_interface,
                extra            = EXCLUDED.extra,
                current_version  = bradb_bra_nodes.current_version + 1,
                updated_at       = NOW()
        """, (
            project_key, nd.node_id, nd.source_row_no, nd.node_role,
            nd.capability, nd.requirements, nd.output_semantics, nd.interface,
            nd.implementation, nd.mechanism, nd.region_category, nd.circuit_id, nd.comments,
            json.dumps(nd.subnodes, ensure_ascii=False) if nd.subnodes else None,
            json.dumps(nd.projected_circuits, ensure_ascii=False)
            if nd.projected_circuits else None,
            nd.capability_mechanism,
            nd.implementation_of_uniform_circuit, nd.requirements_realization_by_interface,
            json.dumps(nd.extra, ensure_ascii=False) if nd.extra else None,
            p.contributor,
        ))
    if bundle.nodes:
        n_extra = sum(1 for n in bundle.nodes if n.extra)
        logger.info(f"bradb_bra_nodes 書き込み完了: {len(bundle.nodes)}件"
                    f"（解釈外の列を保持 {n_extra}件）")

    # --- v3.2: Connection の属性（SQL層が属性の正） ---
    for cn in bundle.connections:
        cur.execute("""
            INSERT INTO bradb_connections (
                project_key, source_row_no,
                sender_circuit_id, receiver_circuit_id,
                sender_relation, receiver_relation,
                sender_notation, receiver_notation,
                reference_id, taxon, measurement_method,
                pointers_on_literature, pointers_on_figure, in_depth_literature,
                size, comments, derived_flow,
                approval_status, approval_source, verified_at, contributor,
                sheet_project_id, extra
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                      %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING connection_key
        """, (
            project_key, cn.source_row_no,
            cn.sender_circuit_id, cn.receiver_circuit_id,
            cn.sender_relation, cn.receiver_relation,
            cn.sender_notation, cn.receiver_notation,
            cn.reference_id, cn.taxon, cn.measurement_method,
            cn.pointers_on_literature, cn.pointers_on_figure, cn.in_depth_literature,
            cn.size, cn.comments, cn.derived_flow,
            cn.approval_status, cn.approval_source, cn.verified_at,
            cn.contributor or p.contributor,
            cn.sheet_project_id,
            json.dumps(cn.extra, ensure_ascii=False) if cn.extra else None,
        ))
        cn.connection_key = cur.fetchone()["connection_key"]
    if bundle.connections:
        n_notation = sum(1 for c in bundle.connections if c.sender_notation)
        logger.info(f"bradb_connections INSERT完了: {len(bundle.connections)}件"
                    f"（論文表記あり {n_notation}件）")

    return project_key


# =============================================================================
# 4. AGEグラフ層への書き込み
# =============================================================================

# AGE の cypher('graph', $$ ... $$) の dollar-quoted 文字列の中では、
# psycopg2 の %s パラメータバインディングが機能しない。
# また AGE の Cypher 構文ではノード/リレーションのプロパティをマップリテラル
#   {key: value, ...}
# として記述する必要がある（キーは識別子、値だけが型ごとに適切なリテラル）。
# このため、Python の値を Cypher リテラルへ変換するヘルパーを用意し、
# 呼び出し側で f-string により Cypher クエリを組み立てる。

def _cypher_string_literal(s: str) -> str:
    """Pythonの文字列を、Cypherのシングルクォート文字列リテラルに変換する。

    Cypherインジェクション対策として、バックスラッシュ・シングルクォート・
    制御文字（改行・キャリッジリターン・タブ）をエスケープする。
    バックスラッシュは他のエスケープを行う前に処理する必要があるため最初に置換する。
    """
    out = s.replace("\\", "\\\\")
    out = out.replace("'", "\\'")
    out = out.replace("\n", "\\n")
    out = out.replace("\r", "\\r")
    out = out.replace("\t", "\\t")
    return "'" + out + "'"


def _agtype_str(v) -> str:
    """AGEが返す agtype の文字列値（例: '"ITc_ex"'）を Python の str に戻す。"""
    if v is None:
        return ""
    t = str(v)
    if len(t) >= 2 and t[0] == '"' and t[-1] == '"':
        try:
            return json.loads(t)
        except ValueError:
            return t[1:-1]
    return t


def _cypher_value(v) -> str:
    """Pythonの値を Cypher リテラル表記へ変換する。

    対応する型:
      - None        → null
      - bool        → true / false
      - int / float → 数値リテラル
      - list        → [v1, v2, ...]
      - その他      → 文字列としてシングルクォートで囲み、必要なエスケープを行う
    """
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, list):
        return "[" + ", ".join(_cypher_value(x) for x in v) + "]"
    return _cypher_string_literal(str(v))


def _cypher_props(d: dict) -> str:
    """dict を Cypher マップリテラル {key: value, ...} に変換する。

    キーは Cypher の識別子として扱われるためクォートしない。
    値は型ごとに _cypher_value で適切なリテラル表記に変換される。
    """
    items = [f"{k}: {_cypher_value(v)}" for k, v in d.items()]
    return "{" + ", ".join(items) + "}"


def write_to_age(cur, bundle: ProjectBundle) -> None:
    """BRANode・BIFCircuit・LocalCircuitノードとエッジをAGEに書き込む。

    AGE の cypher('graph', $$ ... $$) の dollar-quoted 文字列内では psycopg2 の
    %s バインディングが効かないため、各値は _cypher_value/_cypher_props で
    Cypher リテラルへ変換し、f-string で SQL を組み立てる。
    文字列値のエスケープは _cypher_string_literal が担当する。
    """
    logger.info("AGEグラフ層に書き込みます")
    now = datetime.now().isoformat()

    for node in bundle.nodes:
        # v3.4: 属性は bradb_bra_nodes（SQL層）が正。
        # AGE層は構造探索の起点として、node_id / project_id / node_role のみを持つ。
        # Circuit と同じ「構造はAGE、属性はSQL」の分担に揃える。
        props = _cypher_props({
            "node_id":    node.node_id,
            "project_id": node.project_id,
            "node_role":  node.node_role,
        })
        cur.execute(f"""
            SELECT * FROM cypher('bradb_graph', $$
                CREATE (n:BRANode {props}) RETURN n
            $$) AS (n agtype)
        """)
    logger.info(f"BRANode {len(bundle.nodes)}件 INSERT完了")

    n_merged = 0
    for lc in bundle.local_circuits:
        # v3.16: 他プロジェクトが定義済みのCircuitは、SQL層と同じくグラフ層でも書き換えない。
        # 従来はAGE側だけ origin_project_id 等を上書きしており、定義元が食い違っていた。
        if lc.circuit_id in bundle.foreign_circuit_ids:
            continue
        n_merged += 1
        # AGE は MERGE の ON CREATE SET / ON MATCH SET 副句を未サポート
        # （`ON` の位置で syntax error になる）。このため
        #   1) MERGE でノードを作成 or 一致（プロパティは付けない）
        #   2) MATCH + SET でプロパティを代入
        # の 2 つの cypher() 呼び出しに分割する。どちらも AGE が確実に解釈できる句のみ。
        # SET は作成時・一致時の双方で実行されるため、同一 circuit_id の再取り込み時は
        # 最新値で更新される挙動になる（インポート文脈では許容）。
        key   = _cypher_value(lc.circuit_id)
        # v3.1: ラベルを circuit_kind で切り替える。BIF正本のCircuitはBIFCircuitとして
        # 実体（属性つき）で登録する。従来はIDのみの参照ノードだった。
        label = "BIFCircuit" if lc.circuit_kind == "bif" else "LocalCircuit"
        # v3.1: names / region / layer を追加。可視化がグラフ層だけで完結するようにする。
        sets  = ", ".join([
            f"lc.origin_project_id = {_cypher_value(bundle.project.project_id)}",
            f"lc.names = {_cypher_value(lc.names)}",
            f"lc.region = {_cypher_value(lc.region)}",
            f"lc.layer = {_cypher_value(lc.layer)}",
            f"lc.circuit_kind = {_cypher_value(lc.circuit_kind)}",
            f"lc.source_of_id = {_cypher_value(lc.source_of_id)}",
            f"lc.is_uniform = {_cypher_value(lc.is_uniform)}",
            f"lc.transmitter = {_cypher_value(lc.transmitter)}",
            f"lc.approval_status = {_cypher_value(lc.approval_status)}",
            f"lc.approval_source = {_cypher_value(lc.approval_source)}",
        ])
        cur.execute(f"""
            SELECT * FROM cypher('bradb_graph', $$
                MERGE (lc:{label} {{circuit_id: {key}}})
                RETURN lc
            $$) AS (lc agtype)
        """)
        cur.execute(f"""
            SELECT * FROM cypher('bradb_graph', $$
                MATCH (lc:{label} {{circuit_id: {key}}})
                SET {sets}
                RETURN lc
            $$) AS (lc agtype)
        """)
    logger.info(f"Circuit {n_merged}件 MERGE完了"
                + (f"（他プロジェクト定義のため書き換えず {len(bundle.foreign_circuit_ids)}件）"
                   if bundle.foreign_circuit_ids else ""))

    for circuit_id in bundle.bif_circuit_ids:
        key = _cypher_value(circuit_id)
        cur.execute(f"""
            SELECT * FROM cypher('bradb_graph', $$
                MERGE (b:BIFCircuit {{circuit_id: {key}}}) RETURN b
            $$) AS (b agtype)
        """)
    logger.info(f"BIFCircuit {len(bundle.bif_circuit_ids)}件 MERGE完了")

    # v3.8: Circuit の包含関係（Sub-Circuits）を HAS_SUBCIRCUIT エッジにする。
    # 従来はSQL層のJSONB配列だけで、グラフ層に包含関係が存在しなかった。
    # 包含は木ではなくDAG（同一Circuitが複数の親に属しうる）ため、
    # 親子の組ごとに独立したエッジを張る。
    # v3.14: 参照先Circuitの存在をAGE層で先に確認し、
    #   ・参照先が無い（データ欠落）       → 作成を試みず、警告に集約する
    #   ・参照先はあるのに作成できない     → 実装上の不具合としてエラーにする
    # を区別する。従来はどちらも同じ「作成できず」で、整合性チェックが
    # データ欠落だけで失敗していた（WholeBIF: Sub-Circuit 269件 / Connection 32件）。
    # 参照先は当該シートに限らず、DBに既に存在するCircuit（他プロジェクト定義分）も含む。
    # v3.15: 定義元プロジェクト（origin_project_id）もあわせて取得し、
    # 他プロジェクト定義のCircuitへの参照を定義元ごとに集計できるようにする。
    cur.execute("""
        SELECT * FROM cypher('bradb_graph', $$
            MATCH (c) WHERE c.circuit_id IS NOT NULL
            RETURN c.circuit_id, c.origin_project_id
        $$) AS (cid agtype, origin agtype)
    """)
    origin_of: dict = {}
    for r in cur.fetchall():
        cid = _agtype_str(r["cid"])
        origin = _agtype_str(r["origin"])
        # 同一circuit_idに参照専用ノード（定義元なし）が併存しうるため、定義元ありを優先
        if origin or cid not in origin_of:
            origin_of[cid] = origin
    existing = set(origin_of)

    # v3.15: 当プロジェクト外で定義されたCircuitへの参照を、DB上で解決できたか否かで分けて報告する。
    #   ・解決できた（WholeBIF など事前登録済みのCircuit） → 正常。定義元ごとの件数をINFOで出す
    #   ・解決できない                                     → データ欠落。エラー121/202/224相当として警告
    # v3.14までは validate() で当プロジェクトのCircuitsシートだけを見ていたため、
    # 前者まで「未定義」と警告していた（小野寺さん報告: YS24 で 202/224/121 が計26件）。
    own_ids = {lc.circuit_id for lc in bundle.local_circuits} - bundle.foreign_circuit_ids
    ext_refs: dict = {}   # circuit_id -> {"Connection": n, "Sub-Circuit": n}
    for cn in bundle.connections:
        for cid in (cn.sender_circuit_id, cn.receiver_circuit_id):
            if cid and cid not in own_ids:
                ext_refs.setdefault(cid, collections.Counter())["Connection"] += 1
    for lc in bundle.local_circuits:
        if lc.circuit_id in bundle.foreign_circuit_ids:
            continue
        for cid in (lc.sub_circuit_ids or []):
            if cid not in own_ids:
                ext_refs.setdefault(cid, collections.Counter())["Sub-Circuit"] += 1
    if ext_refs:
        resolved = sorted(c for c in ext_refs if c in existing)
        missing = sorted(c for c in ext_refs if c not in existing)
        by_origin = collections.Counter(origin_of[c] or "定義元不明" for c in resolved)
        n_con = sum(ext_refs[c]["Connection"] for c in resolved)
        n_sub = sum(ext_refs[c]["Sub-Circuit"] for c in resolved)
        msg = f"他プロジェクト定義のCircuitを参照: {len(ext_refs)}種 → DB上で解決 {len(resolved)}種"
        if resolved:
            origins = ", ".join(f"{o}={n}種" for o, n in by_origin.most_common())
            msg += f"（Connection {n_con}件, Sub-Circuit {n_sub}件; 定義元 {origins}）"
        if missing:
            # 未登録分の内訳（エラー121/202/224相当）は、エッジ作成後に警告として集約して出す
            msg += f" / DBに未登録 {len(missing)}種"
        logger.info(msg)

    def _create_edge(cypher: str) -> bool:
        cur.execute(f"""
            SELECT * FROM cypher('bradb_graph', $$
                {cypher}
            $$) AS (e agtype)
        """)
        return bool(cur.fetchall())

    # v3.8: Circuit の包含関係（Sub-Circuits）を HAS_SUBCIRCUIT エッジにする。
    # 包含は木ではなくDAG（同一Circuitが複数の親に属しうる）ため、
    # 親子の組ごとに独立したエッジを張る。
    sub = {"attempted": 0, "created": 0, "unresolved": [], "failed": []}
    for lc in bundle.local_circuits:
        # v3.16: 他プロジェクト定義のCircuitの構成（Sub-Circuits）は定義元に従う
        if lc.circuit_id in bundle.foreign_circuit_ids:
            continue
        for order_idx, child_id in enumerate(lc.sub_circuit_ids or [], start=1):
            if lc.circuit_id not in existing or child_id not in existing:
                sub["unresolved"].append(f"{lc.circuit_id}->{child_id}")
                continue
            sub["attempted"] += 1
            props = _cypher_props({"order": order_idx})
            if _create_edge(f"""MATCH (p {{circuit_id: {_cypher_value(lc.circuit_id)}}}),
                                      (c {{circuit_id: {_cypher_value(child_id)}}})
                                CREATE (p)-[e:HAS_SUBCIRCUIT {props}]->(c)
                                RETURN e"""):
                sub["created"] += 1
            else:
                sub["failed"].append(f"{lc.circuit_id}->{child_id}")
    logger.info(f"HAS_SUBCIRCUIT {sub['created']}/{sub['attempted']}件 INSERT完了"
                + (f"（参照先なしで省略 {len(sub['unresolved'])}件）" if sub["unresolved"] else ""))
    for x in sub["unresolved"]:
        _agg_warn("Sub-CircuitがDBに未登録のためエッジを省略（エラー121相当）", x)

    # v3.1: Connectionsシート由来の投射を PROJECTS エッジとして書き込む。
    # Circuit → Circuit の関係であり、FRGの PROJECTS_TO（BRANode間）とは別種。
    con = {"attempted": 0, "created": 0, "unresolved": [], "failed": []}
    for i, cn in enumerate(bundle.connections):
        if cn.sender_circuit_id not in existing or cn.receiver_circuit_id not in existing:
            con["unresolved"].append(f"[{i}]{cn.sender_circuit_id}->{cn.receiver_circuit_id}")
            continue
        con["attempted"] += 1
        # v3.2: 属性は bradb_connections（SQL層）が正。
        # AGE層は構造と、描画・探索に要る最小限のみを持つ。
        props = _cypher_props({
            "project_id":      bundle.project.project_id,  # スコープ絞り込み・削除範囲
            "connection_key":  cn.connection_key,          # bradb_connections への結合キー
            "derived_flow":    cn.derived_flow,            # 可視化のFF/FB色分け
            "approval_status": cn.approval_status,         # グラフ探索時の絞り込み
        })
        if _create_edge(f"""MATCH (s {{circuit_id: {_cypher_value(cn.sender_circuit_id)}}}),
                                  (r {{circuit_id: {_cypher_value(cn.receiver_circuit_id)}}})
                            CREATE (s)-[e:PROJECTS {props}]->(r)
                            RETURN e"""):
            con["created"] += 1
        else:
            con["failed"].append(f"[{i}]{cn.sender_circuit_id}->{cn.receiver_circuit_id}")
    logger.info(f"PROJECTS（Connection） {con['created']}/{con['attempted']}件 INSERT完了"
                + (f"（参照先なしで省略 {len(con['unresolved'])}件）" if con["unresolved"] else ""))
    # v3.15: Sender / Receiver のどちらが欠けているかで分けて集計する（エラー202 / 224相当）
    for i, cn in enumerate(bundle.connections):
        if cn.sender_circuit_id not in existing:
            _agg_warn("SenderがDBに未登録のためエッジを省略（エラー202相当）",
                      f"[{i}]{cn.sender_circuit_id}")
        if cn.receiver_circuit_id not in existing:
            _agg_warn("ReceiverがDBに未登録のためエッジを省略（エラー224相当）",
                      f"[{i}]{cn.receiver_circuit_id}")

    _flush_warnings("グラフ書き込み")
    for label, st in (("HAS_SUBCIRCUIT", sub), ("PROJECTS", con)):
        for x in st["failed"]:
            logger.error(f"{label}: 参照先は存在するがエッジを作成できませんでした: {x}")
    bundle.edge_stats = {"HAS_SUBCIRCUIT": sub, "PROJECTS": con}

    # v3.6: 種別ごとの内訳と、作成できなかったエッジを明示する。
    # 従来は合計件数だけを出しており、1本も作成されていなくても気づけなかった。
    created, failed = collections.Counter(), collections.Counter()
    for edge in bundle.edges:
        if _write_edge(cur, edge, bundle.project.project_id):
            created[edge.edge_type] += 1
        else:
            failed[edge.edge_type] += 1
    total = sum(created.values())
    detail = ", ".join(f"{k}={v}" for k, v in sorted(created.items())) or "なし"
    logger.info(f"エッジ {total}/{len(bundle.edges)}件 INSERT完了（{detail}）")
    if failed:
        logger.error(
            "エッジを作成できませんでした（"
            + ", ".join(f"{k}={v}" for k, v in sorted(failed.items()))
            + "）。始点・終端のノード／Circuitが未作成の可能性があります"
        )
        for e in bundle.edges:
            if failed.get(e.edge_type):
                logger.error(f"  例: {e.edge_type} {e.from_node_id} -> {e.to_node_id}")
                failed[e.edge_type] = 0


def _write_edge(cur, edge: BRAEdge, project_id: str) -> str:
    """エッジ種別に応じてAGEにエッジを書き込む。作成できた場合は種別、できなければ None を返す。

    マッチキー（node_id・circuit_id）とエッジプロパティはすべて Cypher リテラルとして
    Python 側で組み立てる（write_to_age と同じ理由）。

    v3.6 での修正:
      - MATCH を2つ並べる書き方をやめ、カンマ区切りの単一 MATCH にした。
        この環境のAGEでは複数MATCH句が期待どおり動作せず、エッジが1本も
        作成されていなかった（PROJECTS エッジだけが動いていたのは、
        そちらがカンマ形式だったため）。
      - PROJECTS_TO の終端は FRG「Projected Circuits」列由来の Circuit ID であり、
        node_id ではない。circuit_id で照合し、見つからない場合のみ node_id を試す。
      - node_id はプロジェクト内でのみ一意のため、project_id で絞り込む。
        従来は他プロジェクトの同名ノードに接続しうる状態だった。
      - 作成結果を返し、呼び出し側で種別ごとの件数を集計できるようにした。
    """
    from_id = _cypher_value(edge.from_node_id)
    to_id   = _cypher_value(edge.to_node_id)
    pid     = _cypher_value(project_id)

    def _run(cypher: str) -> int:
        cur.execute(f"""
            SELECT * FROM cypher('bradb_graph', $$
                {cypher}
            $$) AS (e agtype)
        """)
        return len(cur.fetchall())

    if edge.edge_type == "SUBNODE":
        props = _cypher_props({"order": edge.order})
        n = _run(f"""MATCH (a:BRANode {{node_id: {from_id}, project_id: {pid}}}),
                           (b:BRANode {{node_id: {to_id}, project_id: {pid}}})
                     CREATE (a)-[e:SUBNODE {props}]->(b)
                     RETURN e""")

    elif edge.edge_type == "PROJECTS_TO":
        # 終端はCircuit（Projected Circuits列）。見つからない場合のみBRANodeを試す。
        n = _run(f"""MATCH (a:BRANode {{node_id: {from_id}, project_id: {pid}}}),
                           (b {{circuit_id: {to_id}}})
                     CREATE (a)-[e:PROJECTS_TO]->(b)
                     RETURN e""")
        if n == 0:
            n = _run(f"""MATCH (a:BRANode {{node_id: {from_id}, project_id: {pid}}}),
                               (b:BRANode {{node_id: {to_id}, project_id: {pid}}})
                         CREATE (a)-[e:PROJECTS_TO]->(b)
                         RETURN e""")

    elif edge.edge_type == "MAPS_TO_BIF":
        n = _run(f"""MATCH (a:BRANode {{node_id: {from_id}, project_id: {pid}}}),
                           (b:BIFCircuit {{circuit_id: {to_id}}})
                     CREATE (a)-[e:MAPS_TO_BIF]->(b)
                     RETURN e""")

    elif edge.edge_type == "MAPS_TO_LOCAL":
        # v3.0: U.ノードが参照する回路が承認済みBIFに未登録（Local）の場合の対応関係
        n = _run(f"""MATCH (a:BRANode {{node_id: {from_id}, project_id: {pid}}}),
                           (b:LocalCircuit {{circuit_id: {to_id}}})
                     CREATE (a)-[e:MAPS_TO_LOCAL]->(b)
                     RETURN e""")
    else:
        return None

    return edge.edge_type if n else None


# =============================================================================
# 5. 履歴記録
# =============================================================================

def write_history(cur, bundle: ProjectBundle, project_key: int) -> None:
    """bradb_bra_node_historyに全ノードの初期バージョンを記録する"""
    logger.info("bradb_bra_node_historyに履歴を記録します")
    for node in bundle.nodes:
        cur.execute("""
            INSERT INTO bradb_bra_node_history (
                node_id, project_key, version,
                node_role, capability, requirements,
                output_semantics, interface, implementation,
                region_category, change_type, changed_by, change_note
            ) VALUES (%s, %s, 1, %s, %s, %s, %s, %s, %s, %s, 'import', %s, 'Initial import')
        """, (
            node.node_id, project_key,
            node.node_role, node.capability, node.requirements,
            node.output_semantics, node.interface, node.implementation,
            node.region_category, bundle.project.contributor,
        ))
    logger.info(f"履歴記録完了: {len(bundle.nodes)}件")


# =============================================================================
# 6. インポートログ記録
# =============================================================================

def _import_log_notes(bundle: ProjectBundle, replaced: bool) -> str:
    """bradb_import_log.notes の文字列を組み立てる。

    例: Imported via import_bra_project.py v3.18 (project_kind=bif, replace=yes);
        sheets: References loaded=12 skipped=0,
        Circuits loaded=3517 skipped=1, Connections loaded=742 skipped=4
    取り込み時刻は imported_at 列に記録されるため notes には含めない。
    """
    notes = (
        f"Imported via import_bra_project.py {SCRIPT_VERSION} "
        f"(project_kind={bundle.project.project_kind}, replace={'yes' if replaced else 'no'})"
    )
    if bundle.sheet_stats:
        notes += "; sheets: " + ", ".join(
            f"{sheet} loaded={s['loaded']} skipped={s['skipped']}"
            for sheet, s in bundle.sheet_stats.items()
        )
    return notes


def write_import_log(cur, bundle: ProjectBundle, project_key: int,
                     source_path: str, records_inserted: int,
                     replaced: bool = False) -> None:
    cur.execute("""
        INSERT INTO bradb_import_log (
            project_key, import_type, agent,
            source_path, records_inserted, records_skipped, notes
        ) VALUES (%s, 'manual', %s, %s, %s, 0, %s)
    """, (
        project_key, bundle.project.contributor, source_path, records_inserted,
        _import_log_notes(bundle, replaced),
    ))
    logger.info("import_log記録完了")


# =============================================================================
# 7. 整合性チェック
# =============================================================================

def _existing_project_key(cur, project_id: str):
    """同じ project_id が既に取り込まれていれば project_key を返す。なければ None。"""
    cur.execute("SELECT project_key FROM bradb_projects WHERE project_id = %s", (project_id,))
    row = cur.fetchone()
    return row["project_key"] if row else None


def _count_existing(cur, project_id: str) -> tuple:
    """このプロジェクト由来として既に格納されているCircuit数・Connection数を返す。"""
    cur.execute("""
        SELECT COUNT(*) AS cnt FROM bradb_local_circuits c
        WHERE c.approval_source = %s
           OR c.origin_project_key = (SELECT project_key FROM bradb_projects
                                      WHERE project_id = %s)
    """, (project_id, project_id))
    n_circuits = cur.fetchone()["cnt"]
    # v3.2: Connectionの正はSQL層（bradb_connections）
    cur.execute("""
        SELECT COUNT(*) AS cnt FROM bradb_connections c
        JOIN bradb_projects p USING (project_key)
        WHERE p.project_id = %s
    """, (project_id,))
    n_conn = cur.fetchone()["cnt"]
    return n_circuits, n_conn


def replace_project_data(cur, bundle: "ProjectBundle", allow_shrink: bool = False) -> None:
    """同じ project_id の既存データを入れ替えられる状態にする（--replace）。

    v3.16: Circuit は入れ替えず更新（UPSERT）する（小野寺さん提案）。
      Circuit は他プロジェクトから circuit_id で参照される共有語彙であり、
      文献（DOI単位の共有マスタ）と同じ扱いにする。従来の総入れ替えでは、
      WholeBIF を入れ替えるたびに、それを参照する全プロジェクトのエッジが外れ、
      再取り込みが必要になっていた。
      削除して入れ直すのは、このプロジェクトに閉じたデータのみ:
        Connection（SQL行・PROJECTSエッジ）、FRG（BRANode・SQL行）、
        このプロジェクトが張った HAS_SUBCIRCUIT、文献との対応、履歴。
      bradb_import_log は削除せず、取り込みごとに追記する。
      プロジェクト行（bradb_projects）も削除せず更新し、project_key を維持する。

    シートから外れたCircuit（ID変更・削除）の扱い:
      承認済みのまま残すと、旧IDがBIFとして照合され続ける。そこで
        ・他プロジェクトから参照されていない → 削除する
        ・参照されている                     → 定義元と承認を外して残し、警告する
                                               （参照側のエッジを壊さないため）
      とする。従来の総入れ替えの目的（旧IDを孤児として残さない）はこれで保つ。

    安全装置（従来どおり）:
      BIFは加算的に育つ前提のため、投入データが既存より少ない場合は
      部分エクスポートの誤投入を疑って中止する（--allow_shrink で解除）。
      Human-on-the-Loopのレビューコメントが残っている場合も中止する。
    """
    pid = bundle.project.project_id
    project_key = _existing_project_key(cur, pid)
    if project_key is None:
        logger.info(f"既存データなし（新規取り込み）: project_id={pid}")
        return

    old_circuits, old_conn = _count_existing(cur, pid)
    new_circuits, new_conn = len(bundle.local_circuits), len(bundle.connections)
    logger.info(
        f"既存データを入れ替えます: project_id={pid} "
        f"Circuit {old_circuits}→{new_circuits}, Connection {old_conn}→{new_conn}"
    )
    if not allow_shrink and (new_circuits < old_circuits or new_conn < old_conn):
        raise RuntimeError(
            f"投入データが既存より少ないため中止しました "
            f"(Circuit {old_circuits}→{new_circuits}, Connection {old_conn}→{new_conn})。"
            "部分的なエクスポートを誤って投入していないか確認してください。"
            "意図した縮小であれば --allow_shrink を付けてください"
        )

    cur.execute(
        "SELECT COUNT(*) AS cnt FROM bradb_review_comments WHERE project_key = %s",
        (project_key,)
    )
    n_comments = cur.fetchone()["cnt"]
    if n_comments:
        raise RuntimeError(
            f"レビューコメントが{n_comments}件あります。--replace では失われるため中止しました。"
            "必要な内容を退避し、コメントを削除してから再実行してください"
        )

    pid_lit = _cypher_value(pid)

    # --- AGE層: このプロジェクトが張ったエッジとBRANodeを外す（Circuit頂点は残す）---
    cur.execute(f"""
        SELECT * FROM cypher('bradb_graph', $$
            MATCH ()-[e:PROJECTS]->()
            WHERE e.project_id = {pid_lit}
            DELETE e
        $$) AS (result agtype)
    """)
    cur.execute(f"""
        SELECT * FROM cypher('bradb_graph', $$
            MATCH (p)-[e:HAS_SUBCIRCUIT]->()
            WHERE p.origin_project_id = {pid_lit}
            DELETE e
        $$) AS (result agtype)
    """)
    cur.execute(f"""
        SELECT * FROM cypher('bradb_graph', $$
            MATCH (n:BRANode {{project_id: {pid_lit}}})
            DETACH DELETE n
        $$) AS (result agtype)
    """)

    # --- SQL層: このプロジェクトに閉じた子テーブル（Circuit・プロジェクト行は残す）---
    # bradb_import_log は取り込みの履歴であり、--replace でも削除せず常に追記する。
    for table in ("bradb_bra_node_history", "bradb_project_literature",
                  "bradb_connections", "bradb_bra_nodes"):
        cur.execute(f"DELETE FROM {table} WHERE project_key = %s", (project_key,))

    # --- Circuit: シートから外れたもの・種別が変わったものを処理する ---
    cur.execute("""
        SELECT circuit_id, circuit_kind FROM bradb_local_circuits
        WHERE origin_project_key = %s OR approval_source = %s
    """, (project_key, pid))
    old_kind = {r["circuit_id"]: r["circuit_kind"] for r in cur.fetchall()}
    new_kind = {lc.circuit_id: lc.circuit_kind for lc in bundle.local_circuits}
    dropped = sorted(set(old_kind) - set(new_kind))
    # AGEのラベル（BIFCircuit / LocalCircuit）は書き換えられないため、種別が変わった
    # Circuitは頂点を作り直す（参照側のエッジは外れるので警告する）。通常は起きない。
    relabeled = sorted(c for c in old_kind
                       if c in new_kind and old_kind[c] != new_kind[c])

    # シート上にあるが他プロジェクトが定義済みのCircuit（書き換えない。新規に数えない）
    cur.execute("""
        SELECT circuit_id FROM bradb_local_circuits
        WHERE circuit_id = ANY(%s)
          AND origin_project_key IS NOT NULL AND origin_project_key <> %s
    """, (list(new_kind), project_key))
    foreign_now = {r["circuit_id"] for r in cur.fetchall()}

    refs = _circuit_references(cur, dropped + relabeled)
    unreferenced = [c for c in dropped if not refs.get(c)]
    retained = [c for c in dropped if refs.get(c)]

    if unreferenced:
        cur.execute("DELETE FROM bradb_local_circuits WHERE circuit_id = ANY(%s)",
                    (unreferenced,))
        _detach_delete_circuits(cur, unreferenced)
    if retained:
        cur.execute("""
            UPDATE bradb_local_circuits
            SET origin_project_key = NULL, approval_status = 'unverified',
                approval_source = NULL, verified_at = NULL, updated_at = NOW()
            WHERE circuit_id = ANY(%s)
        """, (retained,))
        ids_lit = ", ".join(_cypher_value(c) for c in retained)
        cur.execute(f"""
            SELECT * FROM cypher('bradb_graph', $$
                MATCH (c) WHERE c.circuit_id IN [{ids_lit}]
                SET c.origin_project_id = NULL, c.approval_source = NULL,
                    c.approval_status = 'unverified'
                RETURN c
            $$) AS (c agtype)
        """)
    if relabeled:
        _detach_delete_circuits(cur, relabeled)

    logger.info(
        f"Circuitは更新で入れ替えます（参照を保つため削除しない）: "
        f"継続 {len(set(old_kind) & set(new_kind))}件 / "
        f"新規 {len(set(new_kind) - set(old_kind) - foreign_now)}件"
        + (f" / シートから外れて削除 {len(unreferenced)}件" if unreferenced else "")
        + (f" / シートから外れたが参照ありのため保持 {len(retained)}件" if retained else "")
    )
    if retained:
        logger.warning(
            f"シートから外れたCircuitのうち{len(retained)}件は他プロジェクトが参照しているため、"
            "定義元と承認を外して残しました（approval_status=unverified）。"
            "参照側のプロジェクトでIDを付け替えてください: "
            + _format_refs(retained, refs)
        )
    if relabeled:
        lost = [c for c in relabeled if refs.get(c)]
        logger.warning(
            f"Circuit種別（bif/local）が変わったため{len(relabeled)}件の頂点を作り直します"
            + (f"。参照側のエッジが外れるため再取り込みが必要です: {_format_refs(lost, refs)}"
               if lost else "")
        )
    logger.info(f"既存データの削除完了: project_id={pid}")


def _circuit_references(cur, circuit_ids: list) -> dict:
    """（v3.16）各Circuitに接続する残りのエッジから、参照しているプロジェクトを返す。

    自プロジェクトのエッジは呼び出し前に外してあるため、残っているのは
    他プロジェクトからの参照（PROJECTS / HAS_SUBCIRCUIT / FRGのエッジ）である。
    """
    refs: dict = {}
    if not circuit_ids:
        return refs
    ids_lit = ", ".join(_cypher_value(c) for c in circuit_ids)
    for pattern in ("(c)<-[e]-(x)", "(c)-[e]->(x)"):
        cur.execute(f"""
            SELECT * FROM cypher('bradb_graph', $$
                MATCH {pattern} WHERE c.circuit_id IN [{ids_lit}]
                RETURN c.circuit_id, coalesce(e.project_id, x.origin_project_id, x.project_id)
            $$) AS (cid agtype, ref agtype)
        """)
        for r in cur.fetchall():
            refs.setdefault(_agtype_str(r["cid"]), set()).add(_agtype_str(r["ref"]) or "不明")
    return refs


def _detach_delete_circuits(cur, circuit_ids: list) -> None:
    ids_lit = ", ".join(_cypher_value(c) for c in circuit_ids)
    cur.execute(f"""
        SELECT * FROM cypher('bradb_graph', $$
            MATCH (c) WHERE c.circuit_id IN [{ids_lit}]
            DETACH DELETE c
        $$) AS (result agtype)
    """)


def _format_refs(circuit_ids: list, refs: dict, limit: int = 5) -> str:
    items = [f"{c}（参照元: {', '.join(sorted(refs.get(c, ())))}）" for c in circuit_ids[:limit]]
    return ", ".join(items) + (" …" if len(circuit_ids) > limit else "")


def check_integrity(cur, project_id: str, bundle: "ProjectBundle" = None) -> bool:
    """SQL層とAGE層の整合性チェック。不整合があればFalseを返す。

    v3.1: BRANodeの件数照合だけでは、BIFのみプロジェクト（FRGが空）で
    0 == 0 となり素通りしてしまう。CircuitとConnectionの件数照合を追加した。

    この環境のAGEには3引数版 cypher()（パラメータ渡し）が存在しないため、
    2引数版 cypher() を使い、project_id は Python 側で Cypher リテラルとして埋め込む。
    また cypher() を外側SQLの相関サブクエリに置くと外側の列を参照できないため、
    AGE側のノード件数とSQL側の履歴件数をそれぞれ取得して Python で突き合わせる。
    """
    pid_literal = _cypher_value(project_id)

    # AGE層: この project_id を持つ BRANode の件数
    # agtype の数値は ::text::int を経由して確実に int 化する
    cur.execute(f"""
        SELECT cnt::text::int AS cnt
        FROM cypher('bradb_graph', $$
            MATCH (n:BRANode {{project_id: {pid_literal}}})
            RETURN count(n)
        $$) AS (cnt agtype)
    """)
    age_count = cur.fetchone()["cnt"]

    # SQL層: 同じ project_id の最新バージョンノード件数（履歴テーブルから）
    cur.execute("""
        SELECT COUNT(DISTINCT h.node_id) AS cnt
        FROM bradb_bra_node_history h
        JOIN bradb_projects p ON p.project_key = h.project_key
        WHERE p.project_id = %s
    """, (project_id,))
    sql_count = cur.fetchone()["cnt"]

    ok = (age_count == sql_count)
    if not ok:
        logger.error(
            f"整合性チェック失敗（BRANode）: project_id={project_id} "
            f"(AGE={age_count}, SQL history={sql_count})"
        )
    logger.info(f"BRANode照合: AGE={age_count}, SQL history={sql_count}")

    if bundle is None:
        return ok

    # --- Circuit: SQL層の件数とAGE層の頂点数を突き合わせる ---
    # approval_source にこのプロジェクトのIDが入った行が対象（BIF正本の場合）。
    # 通常のBRAプロジェクトでは Local 側が対象になるため、bundle の件数を期待値とする。
    expected_circuits = len(bundle.local_circuits)
    if expected_circuits:
        ids_literal = ", ".join(_cypher_value(lc.circuit_id) for lc in bundle.local_circuits)
        cur.execute(f"""
            SELECT cnt::text::int AS cnt
            FROM cypher('bradb_graph', $$
                MATCH (c) WHERE c.circuit_id IN [{ids_literal}]
                RETURN count(c)
            $$) AS (cnt agtype)
        """)
        age_circuits = cur.fetchone()["cnt"]
        cur.execute("""
            SELECT COUNT(*) AS cnt FROM bradb_local_circuits
            WHERE circuit_id = ANY(%s)
        """, ([lc.circuit_id for lc in bundle.local_circuits],))
        sql_circuits = cur.fetchone()["cnt"]
        logger.info(
            f"Circuit照合: 期待={expected_circuits}, AGE={age_circuits}, SQL={sql_circuits}"
        )
        if age_circuits < expected_circuits or sql_circuits < expected_circuits:
            logger.error(
                f"整合性チェック失敗（Circuit）: 期待={expected_circuits}, "
                f"AGE={age_circuits}, SQL={sql_circuits}"
            )
            ok = False

    # --- Connection: AGE層の PROJECTS エッジ数を突き合わせる ---
    expected_conn = len(bundle.connections)
    if expected_conn:
        pid_literal = _cypher_value(bundle.project.project_id)
        cur.execute(f"""
            SELECT cnt::text::int AS cnt
            FROM cypher('bradb_graph', $$
                MATCH ()-[e:PROJECTS]->()
                WHERE e.project_id = {pid_literal}
                RETURN count(e)
            $$) AS (cnt agtype)
        """)
        age_conn = cur.fetchone()["cnt"]
        cur.execute("""
            SELECT COUNT(*) AS cnt FROM bradb_connections c
            JOIN bradb_projects p USING (project_key)
            WHERE p.project_id = %s
        """, (bundle.project.project_id,))
        sql_conn = cur.fetchone()["cnt"]
        attempted_conn = (bundle.edge_stats.get("PROJECTS") or {}).get("attempted", expected_conn)
        logger.info(f"Connection照合: 期待={expected_conn}, "
                    f"SQL={sql_conn}, AGE PROJECTS={age_conn}")
        if sql_conn != expected_conn:
            logger.error(
                f"整合性チェック失敗（Connection/SQL）: 期待={expected_conn}, SQL={sql_conn}"
            )
            ok = False
        # v3.14: AGE側は「参照先が存在し作成を試みた件数」と照合する。
        # 参照先なしで省略したものは警告済みのため、ここでは失敗扱いにしない。
        if age_conn != attempted_conn:
            logger.error(
                f"整合性チェック失敗（Connection/AGE）: 作成対象={attempted_conn}, AGE={age_conn}。"
                "Sender/ReceiverのCircuit頂点が未作成だとエッジが作られません"
            )
            ok = False

    # --- FRGエッジ: AGE層の実件数と照合する ---
    # v3.6: 従来はエッジ本数を検査しておらず、1本も作成されていなくても通過していた。
    if bundle.edges:
        expected_edges = collections.Counter(e.edge_type for e in bundle.edges)
        pid_lit = _cypher_value(bundle.project.project_id)
        for etype, expected in sorted(expected_edges.items()):
            cur.execute(f"""
                SELECT cnt::text::int AS cnt
                FROM cypher('bradb_graph', $$
                    MATCH (a:BRANode {{project_id: {pid_lit}}})-[e:{etype}]->()
                    RETURN count(e)
                $$) AS (cnt agtype)
            """)
            actual = cur.fetchone()["cnt"]
            logger.info(f"エッジ照合 {etype}: 期待={expected}, AGE={actual}")
            if actual != expected:
                logger.error(
                    f"整合性チェック失敗（{etype}）: 期待={expected}, AGE={actual}"
                )
                ok = False

    # --- HAS_SUBCIRCUIT: Circuit包含関係の本数を照合する ---
    expected_sub = (bundle.edge_stats.get("HAS_SUBCIRCUIT") or {}).get(
        "attempted", sum(len(lc.sub_circuit_ids or []) for lc in bundle.local_circuits))
    if expected_sub:
        cur.execute(f"""
            SELECT cnt::text::int AS cnt
            FROM cypher('bradb_graph', $$
                MATCH (p)-[e:HAS_SUBCIRCUIT]->()
                WHERE p.origin_project_id = {_cypher_value(bundle.project.project_id)}
                RETURN count(e)
            $$) AS (cnt agtype)
        """)
        actual_sub = cur.fetchone()["cnt"]
        logger.info(f"エッジ照合 HAS_SUBCIRCUIT: 作成対象={expected_sub}, AGE={actual_sub}")
        if actual_sub != expected_sub:
            logger.error(
                f"整合性チェック失敗（HAS_SUBCIRCUIT）: 期待={expected_sub}, AGE={actual_sub}。"
                "Sub-Circuitの参照先Circuitが未作成の可能性があります"
            )
            ok = False

    # --- BRANode: SQL層（属性の正）との照合 ---
    if bundle.nodes:
        cur.execute("""
            SELECT COUNT(*) AS cnt FROM bradb_bra_nodes n
            JOIN bradb_projects p USING (project_key)
            WHERE p.project_id = %s
        """, (bundle.project.project_id,))
        sql_nodes = cur.fetchone()["cnt"]
        logger.info(f"BRANode(SQL)照合: 期待={len(bundle.nodes)}, SQL={sql_nodes}")
        if sql_nodes != len(bundle.nodes):
            logger.error(
                f"整合性チェック失敗（BRANode/SQL）: 期待={len(bundle.nodes)}, SQL={sql_nodes}"
            )
            ok = False

    if ok:
        logger.info(f"整合性チェック通過: project_id={project_id}")
    return ok


# =============================================================================
# メイン処理
# =============================================================================

def import_project(args, db_config: dict) -> dict:
    """1プロジェクト分のインポートをトランザクションで実行する。

    args.dry_run が真のときは、書き込みと整合性チェックまで行ったうえで ROLLBACK する
    （DBは変わらない）。戻り値は取り込み件数などの要約。
    """
    dry_run = bool(getattr(args, "dry_run", False))
    bundle = load_project_data(
        source=args.dir,
        project_id=args.project_id,
        roi_circuit_id=args.roi_circuit_id,
        tlf_description=args.tlf,
        contributor=args.contributor,
        roi_label=getattr(args, "roi_label", None),
        tlf_label=getattr(args, "tlf_label", None),
        cobrac_generated=getattr(args, "cobrac_generated", False),
        cultivate_source=getattr(args, "cultivate_source", None),
        project_kind=getattr(args, "project_kind", "bra"),
        id_format=getattr(args, "id_format", "none"),
    )
    # 一時ディレクトリから取り込む場合（API経由など）は、記録用の入力元を別に指定できる
    source_label = getattr(args, "source_label", None) or args.dir
    bundle.project.source_file = source_label
    # v3.1: 認可照合はBRA-DB自身に対して行う（トランザクション外・読み取り専用の別接続）
    classify_circuits(bundle, db_config)   # BIF/Localの分類とMAPS_TO_*の解決を確定
    validate(bundle)                        # 分類確定後に検証

    conn = psycopg2.connect(**db_config)
    replaced = bool(getattr(args, "replace", False))
    try:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                ## cur.execute("LOAD 'age'")
                cur.execute("SET search_path = ag_catalog, \"$user\", public")
                if getattr(args, "replace", False):
                    replace_project_data(cur, bundle,
                                         allow_shrink=getattr(args, "allow_shrink", False))
                elif _existing_project_key(cur, bundle.project.project_id) is not None:
                    raise RuntimeError(
                        f"project_id={bundle.project.project_id} は既に取り込まれています。"
                        "同じIDで入れ直すには --replace を付けてください"
                    )
                project_key = write_to_sql(cur, bundle)
                write_to_age(cur, bundle)
                write_history(cur, bundle, project_key)
                write_import_log(cur, bundle, project_key,
                                 source_path=source_label,
                                 records_inserted=len(bundle.nodes),
                                 replaced=bool(getattr(args, "replace", False)))
                if not check_integrity(cur, bundle.project.project_id, bundle):
                    raise RuntimeError("整合性チェック失敗のためROLLBACKします")
        except BaseException:
            conn.rollback()
            raise
        if dry_run:
            conn.rollback()
            logger.info(f"検証のみ（ROLLBACK済み・DBは変更なし）: project_id={bundle.project.project_id}")
        else:
            conn.commit()
            logger.info(f"インポート完了: project_id={bundle.project.project_id}")
        return {
            "project_id": bundle.project.project_id,
            "project_kind": bundle.project.project_kind,
            "dry_run": dry_run,
            "replaced": replaced,
            "counts": {
                "nodes": len(bundle.nodes),
                "edges": len(bundle.edges),
                "circuits": len(bundle.local_circuits),
                "bif_circuits": len(bundle.bif_circuit_ids),
                "connections": len(bundle.connections),
                "references": len(bundle.literatures),
            },
        }
    except Exception as e:
        logger.error(f"インポート失敗（ROLLBACK）: {e}")
        raise
    finally:
        conn.close()


# =============================================================================
# CLIエントリーポイント
# =============================================================================

def main():
    parser = argparse.ArgumentParser(
        description=f"BRA-DB インポートスクリプト {SCRIPT_VERSION}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
使用例1: BIFのみのプロジェクト（新皮質BIFの正本を登録する）
  python import_bra_project.py \\
    --dir ./csv \\
    --project_kind bif \\
    --project_id YT26NeocortexBIF \\
    --roi_circuit_id Neocortex \\
    --id_format layer_first \\
    --contributor "Yoshimasa Tawatsuji" \\
    --host localhost --dbname bradb --user onodera --password xxxxxxxx

使用例2: 通常のBRAプロジェクト（TLF必須・認可済みBIFと照合）
  python import_bra_project.py \\
    --dir ./csv \\
    --project_id YT25ITcAssociativeMemory \\
    --roi_circuit_id ITC \\
    --tlf "連合記憶を実現する" \\
    --contributor "Yoshimasa Tawatsuji" \\
    --host localhost --dbname bradb --user onodera --password xxxxxxxx

【v3.1】--wb_*（WholeBIF-RDB接続）は廃止しました。認可照合はBRA-DB自身に対して行います。
BIFの正本は project_kind=bif のプロジェクトとしてBRA-DBに取り込んでください。
各シートの読み取り範囲は {project_id}_Project.csv の Review End Line で制御します。
        """
    )
    # BRA-DB接続（必須）
    parser.add_argument("--dir",             required=True,  help="CSVファイルが格納されたディレクトリ")
    parser.add_argument("--project_id",      required=True,  help="プロジェクトID")
    parser.add_argument("--roi_circuit_id",  required=True,  help="対象脳領域のCircuit ID")
    parser.add_argument("--tlf",             default=None,
                        help="TLFの説明（project_kind=bra では必須、bif では省略可）")
    parser.add_argument("--project_kind",    default="bra", choices=["bra", "bif"],
                        help="プロジェクト種別。bif はBIFのみを登録するプロジェクト")
    parser.add_argument("--replace",         action="store_true",
                        help="同じproject_idのデータを入れ替える。Connection・FRGは入れ直し、"
                             "Circuitは更新する（他プロジェクトからの参照を保つ）")
    parser.add_argument("--allow_shrink",    action="store_true",
                        help="--replace 時、投入データが既存より少なくても続行する")
    parser.add_argument("--dry_run",         action="store_true",
                        help="書き込みと整合性チェックまで行ったあと ROLLBACK する（DBは変更しない）")
    parser.add_argument("--id_format",       default="none", choices=["none", "layer_first"],
                        help="Circuit IDの書式。layer_first は '<層>.<領野>'（例: L3.A8m_L）")
    parser.add_argument("--contributor",     required=True,  help="作成者名")
    parser.add_argument("--roi_label",       default=None,   help="ROIの人間可読ラベル（省略可）")
    parser.add_argument("--tlf_label",       default=None,   help="TLFの短縮ラベル（省略可）")
    parser.add_argument("--cobrac_generated", action="store_true", help="CoBRAC自動生成の場合に指定")
    parser.add_argument("--cultivate_source", default=None, choices=["HARVEST", "GRAFT"])
    parser.add_argument("--host",     default="localhost", help="BRA-DB ホスト（デフォルト: localhost）")
    parser.add_argument("--port",     default=5432, type=int, help="BRA-DB ポート（デフォルト: 5432）")
    parser.add_argument("--dbname",   default="bradb",      help="BRA-DB DB名（デフォルト: bradb）")
    parser.add_argument("--user",     required=True,        help="BRA-DB ユーザー名")
    parser.add_argument("--password", required=True,        help="BRA-DB パスワード")
    args = parser.parse_args()

    # project_kind='bra' では TLF が必須（BIFのみプロジェクトは持たない）
    if args.project_kind == "bra" and not args.tlf:
        parser.error("--project_kind bra では --tlf が必須です")

    import_project(args, {
        "host": args.host, "port": args.port,
        "dbname": args.dbname, "user": args.user, "password": args.password,
    })


if __name__ == "__main__":
    main()
