> **Note:** This is the Japanese translation of README.md.
> The English version is the authoritative document.
> 本文書は README.md の日本語訳です。正式な文書は英語版です。

# Rhymion App Generator — スキーマ駆動型 Web アプリケーションジェネレーター

YAML スキーマ定義から本番対応の Web アプリケーションを生成します。データモデルと画面レイアウトを一度記述するだけで、完全な Next.js アプリケーション（CRUD ページ一式、REST API、ロールベースアクセス制御、テナント対応バックエンド、多言語対応）が生成されます。

[Next.js](https://nextjs.org/)、[Prisma](https://www.prisma.io/)、[MUI](https://mui.com/) で構築されています。

> **旧バージョンからのアップグレードをお考えですか？** 3.0 の破壊的変更と移行手順は [docs/UPGRADE-3.0.md](docs/UPGRADE-3.0.md) を参照してください。以降のリリースの破壊的変更と移行手順は [CHANGELOG.md](CHANGELOG.md) に記載しています。

---

## 機能

### コード生成

- **スキーマ駆動生成** — YAML スキーマ (`code_generator/json_schema.yaml`) + Prisma スキーマ → Python パイプラインによる TypeScript、React、Cypress ファイルの生成
- **フレームワーク非依存の UI フック** — 各エンティティのフォーム状態・送信処理・エラーメッセージ変換・権限に基づく表示制御・承認連携を、Next.js・`next-intl`・DOM・UI ライブラリに依存しない `lib/{entity}/use_entity_*.ts` として生成し、Web 以外のクライアントからも再利用可能 — [`docs/knowledge/shared-ui-hooks.md`](docs/knowledge/shared-ui-hooks.md) 参照
- **CRUD ページ一式** — エンティティごとに一覧、詳細、作成、編集、削除ページを生成
- **ガントチャートビュー** — エンティティ単位でオプトインできるガントチャートページ
- **REST API** — エンティティごとに API キー認証付き JSON エンドポイントを生成。加えて、その行について現在許される操作・書き込み・遷移を返す行単位の `GET /api/{entity}/[id]/capabilities` エンドポイントを生成。リレーション項目で選択できるレコードを検索・ID 参照する `GET /api/{entity}/options` エンドポイントも生成（Web のピッカーの REST 版で、権限と組織の範囲は同一）。コメントスレッドを持つエンティティには、コメントの追加・編集・削除の `POST` / `PATCH` / `DELETE` ルートと、`@` メンション候補を検索する `GET /api/mention/users` も生成（コメント欄の REST 版で、同じアクションを実行）— 詳細は [`docs/knowledge/comment-and-mention-rest-routes.md`](docs/knowledge/comment-and-mention-rest-routes.md) を参照
- **API 冪等性キー + API キー単位の流量制限** — 単一レコード作成エンドポイントで任意の `Idempotency-Key` ヘッダーを送ると、`POST` の再送が安全になる（同じキー＋同じ本文なら元の結果を再送、同じキー＋異なる本文なら競合として拒否）。保持期間1日のDBテーブルに、対象レコードと同一トランザクションで書き込む。加えて `authenticateApiKey()` のみで認証する REST route はすべて、呼び出し元ごとの `api:read`/`api:write` 流量制限（いずれも環境変数で上書き可）を強制する — 詳細は [`docs/knowledge/api-idempotency-and-rate-limiting.md`](docs/knowledge/api-idempotency-and-rate-limiting.md) を参照
- **セルフ登録のメール確認**（`x-generator.email-verification.enabled`、オプトイン、既定はオフ）— `/register` はメールアドレスだけを受け付け、1回限り・24時間有効の登録用リンクをメールで送る。アカウントはリンクを開いた時点で作成され、登録APIの応答はアドレスが登録済みかどうかに関係なく同じになる。メールは SMTP（`SMTP_URL`）で送信し、本番以外ではローカルの送信箱に書き出す — 詳細は [`docs/knowledge/authentication.md`](docs/knowledge/authentication.md)（"Self-registration"）を参照
- **メールによるパスワード再設定**（メール確認がオンの場合のみ）— `/forgot-password` から1回限り・1時間有効の再設定リンクをメールで送り、応答はどのアドレスでも同じ。MFA を使うユーザーは TOTP またはリカバリーコードも必要。**登録ドメインの許可リスト** — `siteConfig.auth.registrationAllowedDomains` または環境変数 `REGISTRATION_ALLOWED_DOMAINS`（カンマ区切り、空なら誰でも可）でセルフ登録を指定のメールドメインに限定する — 詳細は [`docs/knowledge/authentication.md`](docs/knowledge/authentication.md)（"Password reset"、"Registration domain allow-list"）を参照
- **API キーの有効期限** — キーごとの任意設定のnullable列 `api_key.expires_at`（`null` は無期限、既存の全キーの挙動を変えない。キーの持ち主がアカウント設定画面で選び、新規キーの既定は90日で `siteConfig.auth.apiKeyDefaultExpiryDays` で変更できる）を、唯一の共通検証点 `authenticateApiKey()` でチェックする。期限切れのキーによるリクエストは `401 API key expired.` で拒否される — 詳細は [`docs/knowledge/api-key-expiry.md`](docs/knowledge/api-key-expiry.md) を参照
- **ユーザごとに複数の API キー、ロールによる制限** — ユーザは名前付きのキー（`api_key` 行、上限は `siteConfig.auth.apiKeyMaxPerUser`、既定 10）を複数持ち、アカウント設定画面で発行・制限・有効期限の設定・失効ができる。キーはユーザの全権限を使う（あとのロール変更にも追従する）か、選んだロール（Creator / Assignee を含む）だけを使う。ユーザからロールが外されたりロールが削除されたりするとキーからも外れ、ロールが残らない制限付きキーは一切の権限を持たない。無効化されたユーザのキーは使えなくなり、監査ログの各行にリクエストが使ったキーが記録される — 詳細は [`docs/knowledge/api-key-scope.md`](docs/knowledge/api-key-scope.md)
- **生成ドキュメント + OpenAPI 3.1 仕様** — エンティティごとの人間可読ドキュメント（`docs/generated/{entity}.md`、`/en/docs` 配下にも反映）。承認フロー・書き込みロックを持つエンティティには「Constraints」節を含む。加えて機械可読な統合仕様 `docs/generated/openapi.json` をビルド成果物として生成し、`GET /api/openapi.json`（APIキーまたはセッション必須、全環境）で配信。`SWAGGER_UI_ENABLED` で有効化する対話的な `/swagger` 画面も用意（開発・ステージング限定、本番では有効化しない）— 詳細は [`docs/knowledge/generated-documentation-and-openapi-spec.md`](docs/knowledge/generated-documentation-and-openapi-spec.md) を参照
- **エンティティごとに `properties:` 一つ** — スカラー列とリレーションオブジェクトを JSON Schema 標準の `properties:` にまとめて書きます。ビルダーが各エントリを、Prisma上でその名前が何であるかで振り分けます。モデル上のプロキシビューは `allOf` ラッパーではなく `x-view-of: <model>` で書きます。エンティティ直下の `fields:` キーが残る旧スキーマは `code_generator/migrate_fields_into_properties.py` で書き換えます — [`docs/knowledge/schema-yaml-configuration.md`](docs/knowledge/schema-yaml-configuration.md) を参照
- **Cypress テスト生成** — アプリケーションコードと並行して UI および API テストスイートを生成
- **ダッシュボードチャート** (`x-display.dashboard: true`) — カラム・バー・ライン・パイチャートのレンダリングを生成；スタッキングモード・タイムスタンプバケット（タイムゾーン選択可）・エンティティ一覧と同じ条件で絞り込めるウィジェットフィルター（一覧で絞り込める列・参照のラベル・日付の範囲）・CSV エクスポート・スキーマ全体で一つの REST アグリゲートエンドポイント（`POST /api/dashboard/aggregate`）を生成。[`docs/knowledge/dashboard-guide.md`](docs/knowledge/dashboard-guide.md) を参照
- **インベントリ予約** (`x-reservation`) — 容量・在庫管理のためのスキーマレベルのオプトイン；`count` モードは数値カウンターカラムを条件付き UPDATE で予約し、`item` モードは `inventory_allocation` ブリッジテーブルで行ロックを実施
- **ラッパーコンポーネントアーキテクチャ** — エンティティごとに生成されたコンポーネントが `components/_standard/` の共有ラッパーを使用（静的提供；`generate-code` 再実行で上書きされない）、生成コンポーネントは `@mui/*` の代わりに `components/ui/` の共有 `App*` ラッパーを import するため、自動生成コードが MUI に直接依存しなくなりました（プロバイダー設定を除く）
- **エンティティ横断全文検索** (`x-generate.search: true`) — 検索可能なエンティティが存在する場合に `GET /api/search` REST エンドポイントとグローバル検索 UI ページ（`app/[locale]/search/page.tsx`）を生成；オプトインしたエンティティ全体への UNION ALL クエリで、エンティティごとにテナント・権限フィルターを適用；pg_bigm による日本語 2-gram 検索；ファセット（エンティティタイプ別ヒット件数）と XSS セーフなスニペットハイライト
- **`x-ui.rows`** — スキーマの `x-ui: { rows: N }` で任意の文字列フィールドのテキストエリア行数を制御
- **FK スカラーの自動推論** — FK スカラーカラム（例: `organization_id`）を `code_generator/json_schema.yaml` に明示宣言する必要がなくなり、Prisma のリレーション定義から自動導出
- **FK オートコンプリートのカスタムフィルターフック**（`autocomplete_filter_stub.ts.jinja2`） — 組み込みの権限フィルターを超えてオートコンプリート・一覧結果を絞り込むためのエンティティごとのワンスタブ

### リレーションシップ

- 多対1、多対多、1対1、自己参照リレーションシップ
- インライン DataGrid による子エンティティと埋め込みリスト
- 独立した子エンティティ（専用ページ付き）
- **参照先レコードをその場で作成**（多対1の FK フィールドに `x-create-inline: true`） — フィールドのオートコンプリートに「新規作成」が加わり、参照先エンティティ自身の生成済みフォームをダイアログで開いて、保存したレコードを選択状態にします。先に別画面で作成する必要がなくなり、参照先の権限・バリデーション・組織スコープはそのまま適用されます。[`docs/knowledge/create-fk-record-in-place.md`](docs/knowledge/create-fk-record-in-place.md) を参照
- **ブリッジパターンの汎用化** — 実 1対1・ポリモーフィックリレーションを内部スルーテーブル（`<model>able`）で実現する再利用可能なスキーマレベルのブリッジ。親に余分な FK カラムを追加せず親オートコンプリートも維持、内部ブリッジテーブルは JSON スキーマ出力から除外

### 認証・認可

- メール/パスワード認証
- Google SSO（Auth.js v5）
- アカウントリンク（ユーザーごとに複数の OAuth プロバイダー）
- ロールベースアクセス制御（モデルごとの CRUD 権限）
- 作成者/担当者ベースのアクセス制御
- `x-self-only` — 権限設定に依存しないユーザー単位のデータ分離。作成者/担当者スコープ(権限付与で緩められる設定値)と異なり、`x-self-only` を宣言したエンティティは常に自分が作成した行のみへアクセス可能で、`admin_bypass: true` により特権ロールへ監査付きの例外アクセスを許可できます。詳細は [`docs/knowledge/self-only-entity.md`](docs/knowledge/self-only-entity.md) を参照してください
- `x-filter-values` — ビュー単位の行制限: `{ field: [許可される値, ...], ... }` （フィールド間はAND条件、各フィールド内はIN条件）。ビューの対象となる行を、基となるモデルの行のサブセットに制限します。この制限は、リスト・詳細・エクスポート・検索などの読み取り操作や、更新・削除などの書き込み操作において無条件に適用されます（更新・削除時は変更前の状態で判定されるため、フィルタリングされたビューの範囲外へ移行する正当な操作は成功します）。詳細は [`docs/knowledge/filter-values-row-scope.md`](docs/knowledge/filter-values-row-scope.md) を参照してください。
- 組織スコープフィルタリング — organization_id を持つエンティティは、ユーザーが所属する組織に自動的にフィルタリングされます。CSV インポートのドット付き自然キー FK 解決（例: `role.name`）も、参照先エンティティ自体が組織スコープを持つ場合は同様にフィルタリングされます。詳細は [`docs/knowledge/csv-import-dotted-fk-org-filter.md`](docs/knowledge/csv-import-dotted-fk-org-filter.md) を参照してください。`organization` リレーション自体を必須ではなく任意（`required` から除外）として宣言することも可能です。詳細は [`docs/knowledge/org-optional-entity-support.md`](docs/knowledge/org-optional-entity-support.md) を参照してください
- 表示ラベルが複合または複数階層（ドット区切り）のFK列に対するCSVインポート — 事前構築したルックアップマップに対しレンダリング済みラベル全文を照合して解決します（行単位の `NOT_FOUND`/`MULTI_MATCH` エラー、組織分離対応）。詳細は [`docs/knowledge/csv-import-composite-labelfield.md`](docs/knowledge/csv-import-composite-labelfield.md) を参照してください
- FK 参照先の閲覧権限が不足している場合のグレースフルデグラデーション — あるロールがエンティティの作成・編集はできても、その FK 参照先の閲覧権限がない場合（例: `approval_flow` は管理できるが `role` は閲覧できない）、該当フィールドはページをクラッシュさせず無効化表示になります。権限付与の際は [`docs/knowledge/fk-read-permission-graceful-degradation.md`](docs/knowledge/fk-read-permission-graceful-degradation.md) を参照してください
- `x-server-value` — 常にサーバー側で計算される値を持つフィールド（現状は `source: actor`、認証済みユーザーのID）で、クライアントからは書き込み不可、かつ自動的に読み取り専用になります。dict形式では委任機能を追加できます: `{source: actor, override_permission: <Operation>}` により、その権限を持つ actor は作成時に明示的な値を指定でき（例: 管理者が他者の代わりに申請する場合）、権限を持たぬ actor が値を送った場合はリクエスト失敗ではなく自分自身のIDへ静かに置き換えられ、この置き換えの有無はレスポンスの `_server_value_overrides` フラグで判別できます。委任を伴わぬ通常の `x-readonly`/`x-readonly-fields` フィールドは、作成時にクライアントが何らかの値を送ると即座に拒否されます — CREATE には PUT と異なり比較対象となる既存行が無いため、更新時の不一致と違い妥当な代替値が存在しないためです。詳細は [`docs/knowledge/x-server-value-actor-delegation.md`](docs/knowledge/x-server-value-actor-delegation.md) を参照してください

### 組み込みシステム

- **コメントスレッド** — ポリモーフィックブリッジパターンにより、任意のエンティティにコメントスレッドを付与。リアクションボタン対応（トグルエンドポイント・バッチ集計・親オーナー read 認可）
- **添付ファイル管理** — ポリモーフィックブリッジ経由のファイル・画像アップロード；画像・ファイルのプレビューはエンティティごとに個別にオプトアウト可能（`AttachmentSection` の `showImages`/`showFiles` props、両方デフォルト `true`）。すべてのアップロードは任意のマルウェアスキャンフック（`lib/upload-scan.ts`、`prj/` で差し替え、既定はすべて許可）を通る — [`docs/knowledge/upload-limits-and-malicious-file-handling.md`](docs/knowledge/upload-limits-and-malicious-file-handling.md) を参照
- **インベントリ予約** — スキーマレベルの `x-reservation` による容量・在庫管理（count モードと item モード）；予約元エンティティのライフサイクル遷移は独自の予約ライフサイクル機構ではなく承認フローシステムの承認/（terminal）却下を経由
- **インベントリ台帳**（`x-ledger-source`） — スキーマにledgerトップレベル宣言がある場合に生成される `inventory_transaction` 台帳エンティティと `transactionable` ブリッジ；入荷伝票や請求明細エンティティに `x-ledger-source` を付与すると write/adjust/move のスタブテンプレートを生成
- **分割アクション**（`x-splittable`） — エンティティに付与すると、一覧・編集ページからロット単位の分割操作を行う分割アクション UI セクションと API ルートを生成
- **ダッシュボードチャート** — スキーマから生成されるエンティティごとのチャートウィジェット（カラム・バー・ライン・パイ）；スタッキング・時間バケット（タイムゾーン選択可）・エンティティ一覧の絞り込みを使うウィジェットフィルター・CSV エクスポート・スキーマ全体で一つの REST アグリゲートエンドポイント
- **エンティティ横断検索** — オプトインしたエンティティへの UNION ALL による `GET /api/search`；ファセット・ハイライト・日本語 pg_bigm 対応；ヘッダー検索アイコンと検索ページを生成
- **承認後イベント発火** — `x-approval.on_approved.set_fields`（フィールド更新）および `x-approval.on_approved.emit_hook`（生成 `service_after_approve.ts` による カスタムロジック）；`approvable.approved_at` による冪等性保証。`x-approval-lines` は承認明細エンティティをインベントリ台帳操作に接続する作成前後のヘルパーを生成
- **宣言的な書き込みロック値**（`x-write-locked-values`） — エンティティに `{field_name: [value, ...]}` 形式で注釈すると、通常の作成・更新がその値を直接書き込もうとした際に拒否される（画面・REST API・Server Action・CSV インポートすべてで強制）。値自体は選択肢として表示されたまま選択不可（disabled）になり、非表示にはならない；`x-approval` 由来のロック値との和集合として合成されるため、両方の仕組みが依存関係なく同一フィールドを同時に保護できる。詳細は [`docs/knowledge/x-write-locked-values-field-lockdown.md`](docs/knowledge/x-write-locked-values-field-lockdown.md) を参照してください
- **版管理された履歴**（`x-version-of`、オプトイン） — 識別エンティティと `x-approval` を持つ版エンティティの組の版側に宣言する。版番号は承認時に採番（識別ごとに一意）、識別ごとの未決の下書きは最大1件、識別の `current_version_id` は承認ごとに更新、終端却下された版は閉じた記録として残り次の版を妨げない、`terminal` 無しで却下された下書きと取下げられた下書きは未決のまま残り修正して再提出できる、新版は初期値入りの新規作成画面で開く（保存するまで何も書き込まない）、承認済みの版を持つ識別は削除不可。詳細は [`docs/knowledge/schema-yaml-configuration.md`](docs/knowledge/schema-yaml-configuration.md) の 7.8 節を参照してください
- **終端却下**（`x-readonly-fields`） — エンティティが終端の却下状態に達した後にフィールドをロックするための注釈；却下時は `on_rejected_dispatch` 経由でワンスタブ（`service_after_reject_stub.ts`）を発火し、通知や在庫調整などのカスタムロジックに対応
- **Stripe 決済**（`x-payment`、オプトイン） — エンティティへ `x-payment: true` を宣言すると、新規レコードは Stripe Checkout の支払いが確認されるまで仮の状態になり(フォームまたは REST API で作成、Webhook が確定または削除)、課金は Stripe Price(`stripe_price_id`。エンティティ自身または関連エンティティが持つ)とサーバー側で決める数量で行い、プロモーションコードに対応；あわせて write-once の Stripe スタブと戻り先ページ `/payment/success`・`/payment/cancel` を生成、鍵未設定時は fail-closed；対応は一回払いのみ — 詳細は後述の[決済](#決済stripeオプトイン)を参照

### パフォーマンス

- 高速 TTFB のためのストリーミング Suspense
- ローディング中のスケルトン画面
- データと権限の並列フェッチ
- 直結接続パスにおけるクエリタイムアウトの設定（`STATEMENT_TIMEOUT_MS`、デフォルト30秒、`0` で無効化）
- FK インデックスの自動網羅と、検索用の pg_trgm GIN インデックス自動生成
- 検索の `COUNT(*)` オプトアウト（`SearchOpts.count: false`）で大量結果時に2本のCOUNTクエリをスキップ

### セキュリティ

- レート制限（Redis、インメモリフォールバック付き）
- CSRF 保護
- Prisma によるパラメータ化クエリ

### デプロイメント

- **GCP Cloud Run**（`x-cloud` アノテーション、オプトイン） — マルチステージ `Dockerfile`、GCS バックエンドのアップロード（Signed URL アップロード + プロキシルート）、冪等な環境自動化スクリプト（`gcp-env.sh`、`gcp-setup.sh`、`gcp-deploy.sh`、`gcp-seed.sh`、`gcp-teardown.sh`）；`x-cloud` 未指定時は Vercel がデフォルトのまま

- **スケジュールタスク**（`x-scheduled-task` / `x-scheduled-tasks`） — 任意の `depends_on` による実行順序、日次の完了記録、実行状況の確認と再実行・解決済み・スキップのための管理画面（`/scheduled_task_run`）と REST ルート（`/api/scheduled-task-runs`）、データベースに対して直接実行する `npm run task:run` / `task:run-all`（`gcp-task-runner.sh` による夜間 Cloud Run Job + Cloud Scheduler のプロビジョニング）；[docs/knowledge/scheduled-task-operations.md](docs/knowledge/scheduled-task-operations.md) を参照

### 監査・コンプライアンス

- **監査ログ** — `x-audit: true` を宣言したエンティティについて記録された作成・更新・削除操作を表示する、スキーマ非依存の read-only ビューア（`app/[locale]/audit_log/page.tsx`）。テーブルは追記専用で、改ざん検知用に日次ダイジェストを連鎖させる。各行には書き込んだリクエストのサーバー生成 ID（`request_id`）を記録する（[`docs/knowledge/audit-log-append-only.md`](docs/knowledge/audit-log-append-only.md) を参照）
- **GDPR / データ保護** — `x-pii` フィールド分類（`direct`/`sensitive`/`indirect`）、`anonymizeUser()` 消去関数、`x-gdpr-mode` によるデータ主体区分の分類（`internal`/`consumer`/`both`。スキーマ検証のみで生成コードへの影響なし）、添付ファイル名の AES-256-GCM 暗号化（データベース内）、コメント内の `x-mention` ユーザーメンション解析
- **利用規約 / プライバシーポリシー**（`/[locale]/legal/terms`、`/[locale]/legal/privacy`）— 登録画面から導線を張ったMarkdown雛形文書。文書の言語追加は `content/legal/<doc>.<locale>.md` ファイルを追加するのみで、サイトUIの言語一覧とは独立（詳細は `docs/knowledge/legal-documents.md`）

### その他

- 国際化（英語・日本語、next-intl v4）
- ダークモード（システム連動、SSR セーフ）
- スキーマで `x-generator.mobile.enabled: true` を設定したときに `mobile/` へ生成される Expo（React Native）モバイルアプリ（既定は無効）。デスクトップのサイドバーと同じ `x-nav` / `x-nav-groups` からフッターのタブと下位階層の一覧を構成。外部キー・1対1セレクタ・多対多・1対多リストにはネイティブのピッカーを、直接添付フィールドにはファイル入力を、`attachable` ブリッジを持つエンティティには添付ファイル一覧（追加・削除・並べ替え）を、エンティティ選択フィールドにはチップを、編集可能な1対多の子コレクションには行エディタを（参照先レコードのその場作成と決済チェックアウトにも対応）、承認対象のエンティティには承認・却下・取り下げのボタンと分割操作を、コメント可能なエンティティにはコメントスレッド・リアクション・コメント欄（`@` メンション候補検索付き）・コメントの編集と削除を備え、手書きのネイティブコンポーネント（`x-custom-components`・`x-custom-component`）の差し込み口（スタブは一度だけ生成され、何も描画しない）を備え、フォーム・検証・権限のロジックを Web 画面と共有するネイティブの一覧（並べ替え・絞り込み・検索・一括削除）・詳細・フォーム画面を生成。読み取り専用の監査ログの一覧・詳細と、定期タスクの管理画面も生成。未対応のままのエンティティは理由付きで生成ログと `mobile/MOBILE_ENTITIES.md` に列挙
- 生成コードを上書きせずにカスタマイズできる 5 つの拡張ポイント

---

## ロードマップ

これらの機能は部分的に実装されており、現在も開発中です。

### マルチテナント（テナントレベルの分離）
**動作するもの:** `tenant` モデルが name、slug、status フィールドとともに存在します（Phase 1.1）。すべてのユーザーは `tenant_id` でテナントに紐付けられています（Phase 1.2）。組織スコープフィルタリング（独立した動作中の機能）がサブテナントのデータグループ化を提供します。

**未実装のもの:** 生成コードは `tenant_id` によるフィルタリングを行いません。マルチテナントロードマップの Phase 1.3〜4.3 はまだ実装されていません: 認証セッションでのテナント解決、テナント対応コード生成テンプレート、クロステナント分離テスト、招待制サインアップ。現在、同一デプロイメントの異なるテナントのユーザーはお互いのデータにアクセスできます。詳細な段階的計画はplanning docとしてcommit b11269bで削除済み。`git show b11269b^:docs/multi-tenancy.md` で復元可能。

### MFA / 二要素認証

**動作するもの:** TOTP 認証ロジック、暗号化シークレットストレージ（AES-256-GCM）、リカバリーコード（登録ごとに 8 件、bcrypt ハッシュ化）が `lib/mfa/` に実装されています。セルフサービスによる登録と無効化は `/setting/mfa` で利用できます。`MFA_REQUIRED_ROLES`（`*` またはロール名のカンマ区切り）を設定すると、該当ユーザーの登録が必須になり、登録が終わるまで `/setting/mfa` しか使えません（[`docs/knowledge/authentication.md`](docs/knowledge/authentication.md) の "Required MFA" を参照）。

**注:** リカバリコードはログイン時の標準 MFA コード入力欄に入力できます。
専用のリカバリコード専用フォームはなく、TOTP コードとリカバリコードの両方を
同一フィールドで受け付けます。

### 承認フロー

**動作するもの:** 設定可能なフロー（`approval_flow`）、ステータス管理（`pending`/`approved`/`rejected`/`terminal_rejected`）、監査証跡（`approval_history`）、ロールベースの承認・却下権限を備えた完全な承認ワークフローが実装されています。また、承認後イベント発火（`x-approval.on_approved.set_fields` によるフィールド更新、`x-approval.on_approved.emit_hook` による生成 `service_after_approve.ts` カスタムロジック）と却下イベント発火（`on_rejected_dispatch`、生成 `service_after_reject_stub.ts` とペア）もサポートしています。`x-readonly-fields` はエンティティが終端の却下状態に達した後、指定フィールドをロックします。

**未実装のもの:** 複雑なマルチステップオーケストレーション（例：承認を外部ワークフローにチェーン、予約変更の自動起動）はカスタムロジックを各ワンスタブに実装する必要があります。

---

## アーキテクチャ概要

このプロジェクトのコアは Python コード生成パイプラインです。単一の YAML スキーマファイルがジェネレーターを駆動し、TypeScript、React、Cypress ファイルを出力します。

```
code_generator/json_schema.yaml
        │
        ▼  npm run generate-code
        │
        ├── generate_types.py    — エンティティ抽出
        ├── build_context.py     — ベースコンテキストビルダー
        ├── generators.py        — ページ/サービス/列定義/チャートコンテキスト
        ├── generators_i18n.py   — i18n メッセージキー + next-intl 設定
        ├── generators_test.py   — Cypress ヘルパー/スペック/API スペックコンテキスト
        ├── generators_doc.py    — ドキュメントエンティティ/インデックスページ
        ├── validate.py          — スキーマ + Prisma インデックス検証
        └── templates/*.jinja2   — Jinja2 テンプレート（出力ファイルタイプごと）
```

`code_generator/json_schema.yaml` で定義された各エンティティに対して、パイプラインは CRUD ページ、サービス/ゲッターモジュール、API ルート、Cypress テストスペック、エンティティドキュメントを生成します。生成されたファイルは毎回の実行で上書きされます — カスタマイズは指定の拡張ポイント（`lib/{entity}/service_validation.ts`、`components/_standard/`、`custom/`）に配置してください。

パイプライン全体のリファレンスおよび生成コードと手書きコードの境界については [docs/knowledge/architecture-overview.md](docs/knowledge/architecture-overview.md) を参照してください。

---

## はじめに

### 前提条件

| ツール | 用途 | 最低バージョン |
|------|---------|----------------|
| [Git](https://git-scm.com/downloads) | リポジトリのクローン | 任意 |
| [Node.js](https://nodejs.org/) | Next.js アプリケーションの実行 | 22.12（CI は 24） |
| [npm](https://docs.npmjs.com/downloading-and-installing-node-js-and-npm) | JavaScript 依存パッケージのインストール | 11.16（`package.json` の `engines`） |
| [Python 3](https://www.python.org/downloads/) | コードジェネレーターの実行 | 3.12（CI と `requirements.txt`） |
| [pip](https://pip.pypa.io/en/stable/installation/) | Python 依存パッケージのインストール | 任意 |
| [Docker](https://docs.docker.com/get-docker/) | PostgreSQL・Redis コンテナの実行 | 任意 |

### インストール

```bash
git clone git@github.com:rhymion/app-generator.git
cd app-generator

# JavaScript 依存パッケージ
npm install

# Python 依存パッケージ
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### ローカル env ファイルの設定（必須）

シークレットとマシン固有の設定は gitignore 済みの `.local` ファイルに書き、コミット済みの `.env.development` /
`.env.test` には書きません。チェックアウトごとに一度作成してください（worktree ごとに個別に必要です）:

```bash
# 開発: npm run dev, dev:full, docker:up:dev
echo "AUTH_SECRET=$(openssl rand -base64 32)" >> .env.development.local
echo "COMPOSE_PROJECT_NAME=my-next-dev" >> .env.development.local   # チェックアウトごとに一意な値

# テスト: npm run test:e2e:*、完了ゲート（CI が書き込むのと同じ行）
echo "AUTH_SECRET=$(openssl rand -base64 32)" >> .env.test.local
echo "MOCK_GOOGLE_OAUTH_TEST=true" >> .env.test.local
```

| 変数 | ファイル | 理由 |
|------|----------|------|
| `AUTH_SECRET` | `.env.development.local`、`.env.test.local` | 必須。未設定の場合、Auth.js が `MissingSecret` エラーで失敗し、E2E スイートはサインインできません。 |
| `COMPOSE_PROJECT_NAME` | `.env.development.local`（`.env.test` には設定済み。`.env.test.local` で上書き） | 未設定の場合 `docker:up:*` / `docker:down:*` は実行を拒否します。2 つのチェックアウトが同じ Docker Compose プロジェクトを共有しないためです（CI は対象外）。[`docs/knowledge/env-file-loading-and-local-overrides.md`](docs/knowledge/env-file-loading-and-local-overrides.md) を参照。 |
| `MOCK_GOOGLE_OAUTH_TEST=true` | `.env.test.local` | `cypress/e2e/auth/mfa.cy.ts` が使うテスト専用の Google サインインプロバイダーを登録します。未設定の場合、UI スイートの SSO / MFA スペックが失敗します。`test:e2e:build` / `test:e2e:cy:start` が書き込むセンチネルファイルがあるときだけ有効になるため、デプロイ環境でプロバイダーが有効になることはありません。 |

Orca のワークツリーでは、`orca.yaml` のセットアップがテスト環境についてこれを行います。メインのチェックアウトから
`.env.test.local` をコピーし（`.worktreeinclude`）、`scripts/worktree-setup.js` がワークツリー固有のポート、URL、
`COMPOSE_PROJECT_NAME` を書き込むため、複数のワークツリーで同時にゲートを実行できます。
[`docs/knowledge/orca-worktree-setup.md`](docs/knowledge/orca-worktree-setup.md) を参照。

本番環境では `AUTH_SECRET` を Vercel ダッシュボードで設定します。

`AUTH_SECRET` は MFA シークレットと添付ファイル名の暗号化にも使われます。これらを失わずに値を変更するには、旧い値を `AUTH_SECRET_PREVIOUS` に残したまま `npm run secrets:reencrypt` を実行してください（[`docs/knowledge/authentication.md`](docs/knowledge/authentication.md) の "Rotating `AUTH_SECRET`" を参照）。`BCRYPT_COST`（10〜15、既定値 10）はパスワードハッシュのコストを設定します。

### クイックスタート（コマンド一発）

依存パッケージのインストールと上記のローカル env ファイルの作成の後、一つのコマンドでデータベースの起動、コード生成、マイグレーション実行、シーディング、開発サーバー起動まで完了します:

```bash
npm run dev:full
```

`dev:full` の実行順序: `docker:up:dev` → `generate-code` → `migrate:dev` → `db:generate` → `db:seed-baseline` → `dev`

本番ビルドの場合:

```bash
npm run build:full
```

`build:full` の実行順序: `docker:up:prod` → `generate-code` → `migrate:deploy` → `db:generate` → `db:seed-baseline` → `build`

> **重要**: `build:full` を初めて実行する前に、`dev:full` を少なくとも一度実行してください。`dev:full` は `migrate:dev` を使用して Prisma マイグレーションファイルを作成します。`build:full` が使用する `migrate:deploy` は既存のマイグレーションファイルを適用するだけです。

または、以下の手順に従って段階的に実行することもできます。

### 開発用データベースの起動

```bash
npm run docker:up:dev    # postgres-dev を起動（ポート 5433、DB: my_next_dev）
```

### コード生成・スキーマ反映・シーディング

```bash
npm run setup            # generate-code → db:push → db:generate → db:seed-baseline
```

### 開発サーバーの起動

```bash
npm run dev              # ポート 3001 で Next.js 開発サーバーを起動
```

[http://localhost:3001](http://localhost:3001) を開いてアプリケーションを確認してください。サーバー起動後、[http://localhost:3001/docs](http://localhost:3001/docs) で生成されたエンティティドキュメントを閲覧できます（現在英語のみ）。

```bash
npm run docker:down:dev  # 作業終了時にデータベースを停止
```

---

## ベースプロジェクトとしての使い方

このジェネレーターをご自身のアプリケーションの基盤として利用したい場合は [app-template](https://github.com/rhymion/app-template) を参照してください。app-template は app-generator を submodule として取り込む thin wrapper で、プロジェクト固有のスキーマ定義とカスタムコードをその上に追加する構成になっています。

---

## 組み込みシステム

### 承認フロー

ステータス管理（`pending`/`approved`/`rejected`/`terminal_rejected`）と完全な監査証跡を備えた、マルチステップかつロールベースの承認ワークフローです。承認・終端却下のいずれも、フィールド更新や在庫調整などのダウンストリーム処理のためのワンスタブフック（`x-approval.on_approved`、`on_rejected_dispatch`）を発火します。`x-readonly-fields` は終端却下後にフィールドをロックします。未実装の部分（マルチステップのクロスワークフローオーケストレーション）はロードマップセクションを参照してください。

[docs/knowledge/appendix/approval-flow.md](docs/knowledge/appendix/approval-flow.md) を参照してください。

### コメントスレッド

ポリモーフィックブリッジパターンにより、各エンティティのスキーマを変更することなく任意のエンティティにコメントスレッドを付与できます。コメントは詳細ページにインラインで表示され、各コメントにはリアクションボタンを付与できます（コメントごとのトグルエンドポイント・バッチ集計・親オーナー read 認可）。

`x-mention: true` を付与したコメントフィールドには `@mention` 機能も付与されます: 所属組織で絞り込んだ候補検索（`MentionInput`）、GDPR安全なIDベースの保存形式（`@[user_id:<id>]`）、閲覧権限に応じたプロフィールリンク表示（`MentionText`）、新規メンション相手への通知（自己メンションは除外・編集時は新たに追加されたメンションのみ通知）。他の任意エンティティのフィールドに `x-mention: true` を付与した場合も、編集フォームに `MentionInput` ピッカーが付与されます。

[docs/knowledge/appendix/comment-bridge.md](docs/knowledge/appendix/comment-bridge.md) および [docs/knowledge/mention-system.md](docs/knowledge/mention-system.md) を参照してください。

### 添付ファイル管理

デフォルトでは Vercel Blob をバックエンドとした、ポリモーフィックブリッジ経由のファイル・画像アップロードです（`x-cloud` による GCP デプロイ有効時は GCS バックエンド — [デプロイメント](#デプロイメント)を参照）。オプトインしたエンティティの詳細ページにはファイル添付パネルが表示されます。画像・ファイルのプレビューはエンティティごとに個別に非表示にできます（`AttachmentSection` の `showImages`/`showFiles` props、両方デフォルト `true`）。

`format: uri` の列（`x-uri-kind: image`・`link`・`file`）は URL を貼り付ける項目です。利用者が URL を入力または貼り付け、その列にファイルはアップロードされません。アップロードが必要なファイルは、添付レコードを参照する直接添付フィールド（`x-relationship: { target: attachment, type: direct }`）で保存します。

### インベントリ予約・分割・入荷

任意のエンティティがオプトインできる汎用プリミティブ — `x-reservation`、`x-splittable`、`x-ledger-source` — であり、在庫専用の機構ではありません。`x-reservation` は2つの役割に限定されます: インベントリ割当（`count` モード、数値プールから数量を予約）と特定リソースの予約（`item` モード、例：ホテルの部屋の予約）。`x-splittable` はライン明細を複数パートに分割し、各パートは明示指定または自動割当されたプール行から引き当てます。`x-ledger-source` は入荷伝票・請求明細エンティティ向けに `inventory_transaction` 台帳エンティティと write/adjust/move のスタブテンプレートを生成します。予約元エンティティの承認・却下は、独自の予約ライフサイクルではなく上記の承認フローシステムを経由します。

[docs/knowledge/appendix/inventory-reservation-split.md](docs/knowledge/appendix/inventory-reservation-split.md) を参照してください。

---

## セキュリティ

**レート制限**は API ミドルウェアの `getRateLimiter()` で処理されます。開発環境（`REDIS_URL` 未設定時）は自動的にインメモリリミッターにフォールバックします。テスト・本番環境では Redis を使用します。

**CSRF 保護**はすべての状態変更 API ルートに適用されます。

**組織スコープフィルタリング**はクエリレイヤーで適用されます: すべてのリストクエリに自動的な `organization_id` フィルターが適用され、データを認証済みユーザーの組織にスコープします。組織スコープエンティティの更新系操作（update/delete/CSV インポートによる更新）も、ID指定での組織跨ぎアクセスを拒否します — 他組織のレコードを対象としたリクエストは、`creator_id`/`assignee_id` の権限だけでは成功せず拒否されます（API ルートは `404`、セッションアクションはサイレントに no-op）。組織スコープエンティティ自身の `organization` リレーションが任意（optional）として宣言されている場合、組織を持たない行は不可視ではなく未割当として扱われます — あらゆる読み取り/書き込みスコープフィルターにおいて、ユーザー自身の所属組織と並んで許可対象に含まれる（除外されない）ため、組織なしで作成された瞬間に孤立することなく、該当権限を持つ認証済みアクターなら誰でも到達可能なままです。テナントレベルの分離（クロステナントのデータ分離）はまだ実装されていません — ロードマップセクションを参照してください。

**ロールベースアクセス制御**はスキーマでモデルごとに定義されます。`authz.ts` モジュールがすべてのリクエストに対してモデルごとの CRUD 権限を強制します。

**デフォルト拒否**: 新規ユーザーは権限ゼロで開始します。Administrator が明示的にロールを割り当てることで初めてアクセスが許可されます。`seed-baseline.ts` によってシードされる `Administrator` ロールはすべてのエンティティに対して完全な CRUD 権限を付与します。詳細は [docs/knowledge/authorization-default-deny.md](docs/knowledge/authorization-default-deny.md) を参照してください。

**未認証のページリクエスト**は、ページが描画される前に `proxy.ts` によって `/login` へリダイレクトされ、サインイン後は元のページへ戻ります(オープンリダイレクト対策済み — サイト外の `redirect` 値は拒否されます)。API ルートは影響を受けず、従来どおり JSON の `401`/`404` を返します。詳細は [docs/knowledge/unauthenticated-page-redirect.md](docs/knowledge/unauthenticated-page-redirect.md) を参照してください。

**生成される権限 E2E テスト**には、エンティティごとの権限拒否テスト(GET/POST/PUT/DELETE/export/import、4xx)と、組織境界をまたぐ作成・更新・参照を拒否するクロス組織分離テストが `cypress/e2e/api/<entity>.cy.ts` に含まれます。詳細は [docs/knowledge/permission-e2e-test-design.md](docs/knowledge/permission-e2e-test-design.md) を参照してください。

[docs/knowledge/multi-tenancy-and-permissions.md](docs/knowledge/multi-tenancy-and-permissions.md) を参照してください。

---

## 監査・コンプライアンス

**監査ログ** — `audit_log` モデル上に構築された、スキーマ非依存の read-only ビューア（`app/[locale]/audit_log/page.tsx`）で、スキーマで `x-audit: true` を宣言したエンティティについて記録された作成・更新・削除操作を表示します（宣言のないエンティティは記録されません）。`lib/audit_log/getters.ts` が FK JOIN でアクター（実行ユーザー）を解決し、`CardListPagination` でページネーションします。生JSONの `metadata` は admin 専用の詳細ページでのみ表示されます。`audit_log` モデルのカラム自体は2.0.0以前から存在しますが、JOIN先である `actor_user` リレーション（`onDelete: Restrict` の外部キー制約含む）は3.0の新規追加です — 詳細は [docs/UPGRADE-3.0.md](docs/UPGRADE-3.0.md) を参照。 テーブルは追記専用（クライアントガード・行トリガー・権限を絞ったアプリ用ロール）で、改ざん検知用にダイジェストを連鎖させます — [docs/knowledge/audit-log-append-only.md](docs/knowledge/audit-log-append-only.md) を参照（アプリケーションを制限付きデータベースロールへ切り替える手順を含む）。利用側の配備手順書は `docs/knowledge/audit-log-operations.md` に置く。

**GDPR / データ保護**:
- `x-pii` フィールド分類（`direct`/`sensitive`/`indirect`）が、消去（GDPR第17条・忘れられる権利）時に `anonymizeUser()` がスクラブするフィールドを決定します（対象は `user` エンティティのフィールドのみ）。このスクラブはトランザクション内で不可逆的に実行され、参照整合性を保つためユーザー行自体は削除せず、`user` モデルに `anonymized_at` を記録します。実行契機は可逆な無効化ではなく `user` の `invalidate` アクションです。詳細は [docs/knowledge/x-pii.md](docs/knowledge/x-pii.md) を参照。
- `x-gdpr-mode`（`internal`/`consumer`/`both`）はモデル/フィールド単位のデータ主体区分（対象が従業員データか一般消費者データか）を分類するラベルです。`code_generator/validate.py` でスキーマ検証はされますが、コード生成テンプレートは参照しないため、生成コードへの影響はありません。`x-retention` も参照されません。 詳細は [docs/knowledge/x-gdpr-mode.md](docs/knowledge/x-gdpr-mode.md) を参照。
- 添付ファイル名はデータベース内で AES-256-GCM により暗号化されます（`lib/compliance/attachment_name_crypto.ts`）。ファイルの内容そのものはアプリケーションでは暗号化しません。ファイルはプライベートなストレージにランダムなキーで保存され、所有レコードの読み取り権限と組織の範囲を適用する認可付きルートからのみ配信されます。詳細は [docs/knowledge/attachment-storage.md](docs/knowledge/attachment-storage.md) を参照してください。
- `x-mention` によりコメント内で `@[user_id:uuid]` メンション構文が有効になり、メンションパーサーが生成されます。

---

## 決済（Stripe、オプトイン）

既定スキーマの機能ではありません。エンティティへ `x-payment: true` を宣言すると、
そのレコードの作成が Stripe Checkout の支払いに結び付きます。レコードを作成する
(フォームまたは `POST /api/{entity}`)と、レコードは仮の状態で保存され、Checkout
Session が開かれます。フォームは購入者を Stripe のホスト画面へ遷移させ、API は
`{ "record": ..., "checkoutUrl": ... }` を返します。その後、署名検証済みの Webhook が、
支払い成功でレコードを確定し、セッション期限切れ・支払い失敗でレコードを削除します。
複数のエンティティが `x-payment` を宣言でき、Webhook は 1 本で全てを受けます。
課金対象は作成済みの Stripe Price で、必須の `stripe_price_id` フィールドからサーバー側で
決まります。エンティティ自身が持つ場合(`default:` で固定、クライアント入力は不可)と、
それを宣言している関連エンティティがちょうど 1 つある場合(例: `room_reservation` は
`room` の Price で課金)があり、無い場合や複数ある場合は `generate-code` が失敗します。
数量は write-once のフック `lib/payment/<entity>_quantity.ts`(既定は `1`)で決まり、
Checkout では Stripe のプロモーションコードを入力できます。生成器は `prisma/schema.prisma` へ
`payable` モデルを追加します。マイグレーションは配備時に書いてください。

`generate-code` は初回実行時に 4 本の write-once スタブファイルも書き込みます
(`lib/<parent>/invalidate_handler.ts` と同じ規約 — 編集内容は再生成後も保持されます):
`lib/stripe.ts`(SDK 初期化、`STRIPE_SECRET_KEY` 未設定時は fail-closed)、
`app/[locale]/payment/success/page.tsx` と
`app/[locale]/payment/cancel/page.tsx`(Checkout からの戻り先)、
`app/api/webhooks/stripe/route.ts`(Webhook 受信、署名検証あり、
`STRIPE_WEBHOOK_SECRET` 未設定時は fail-closed)。`x-payment` エンティティの生成 spec は
Stripe 鍵なしで通ります(`test:e2e:cy:*` スクリプトが `PAYMENT_FAKE_STRIPE=1` を立て、メモリ上の偽
client に差し替えます。本番相当の環境では決して有効にならず、変数が無ければ実 client を使います)。対応範囲は一回払いのみ
(Checkout Session `mode: payment`)で、サブスクリプションは対象外(必要であれば自前で追加)です。
詳細は
[docs/knowledge/stripe-payment-integration.md](docs/knowledge/stripe-payment-integration.md)
を参照してください。

---

## パフォーマンス

- **ストリーミング Suspense**: ページが即座にブラウザへ HTML をストリームし、TTFB を削減します。データは Suspense 境界内で非同期に読み込まれます。
- **スケルトン画面**: 生成されたすべてのリスト・詳細ページは、データ読み込み中にスケルトンを表示してレイアウトシフトを防ぎます。
- **並列フェッチ**: データと権限チェックを `Promise.all` で並列フェッチし、サーバーへのラウンドトリップを最小化します。
- **クエリタイムアウト**（`lib/prisma.ts`）: 直結接続（PrismaPg）パスにはデフォルト30秒の `statement_timeout` が適用されます。`STATEMENT_TIMEOUT_MS` で設定変更可能（`0` で無効化）。この直結パスが全環境のデフォルトです — Accelerate（`PRISMA_DATABASE_URL`）はオプトインでデフォルト無効、有効化した場合は `statement_timeout` を転送しないため対象外です。
- **FK インデックス網羅**: `scripts/add_required_indexes.py` が `@relation` の FK カラムを自動検出し `@@index` を追加します（ジェネレーターのデモスキーマは18本から36本へ増加）。
- **検索用 pg_trgm + tsvector GIN インデックス**: `generate-code` が `instrumentation.ts` を生成し、サーバーのcold start毎（Vercel・GCP/Cloud Run いずれも）に `lib/db-init.ts` の `ensureSearchIndexes()` を呼んで自動作成します。`scripts/create-gin-indexes.sql` は手動/migration時のfallbackであり、アプリが制限ロール（テーブル非所有者）で接続する場合の作成手段でもあります（切替後と、検索可能な項目を追加するdeployの後に、テーブル所有者として実行します。`ensureSearchIndexes()` は不足しているindexだけを作成し、ロールに作成権限がないindexについては警告を1回出します）— `gin_trgm_ops` による `prisma migrate dev` のドリフトループを避けるため `prisma/schema.prisma` の外に置いています。
- **一覧の検索ボックス**: 横断検索の対象エンティティは、一覧にtrigram検索列を対象とする検索ボックスを持ち、検索と同じGINインデックスを共有します。列単位の `x-trigram-filter: true` / `false`（列の `properties:` エントリ上）で列を追加・除外できます — [`docs/knowledge/list-panel-trigram-filter.md`](docs/knowledge/list-panel-trigram-filter.md) を参照。
- **検索の `COUNT(*)` オプトアウト**: `SearchOpts.count: false` でエンティティ横断検索の2本の `COUNT(*)` クエリをスキップできます（`total: -1` を返却）。

[docs/knowledge/performance-improvements.md](docs/knowledge/performance-improvements.md) を参照してください。

---

## テストの実行

### ユニットテスト（Vitest）

```bash
npm run test
```

新しいチェックアウトでは先に `npm run db:generate` を実行してください。テストは Prisma クライアントを import し、それはこのコマンドで生成されます。

### Python ジェネレーターテスト（pytest）

```bash
npm run test:pytest
```

### リント

```bash
npm run lint
```

### E2E テスト — フルパイプライン

```bash
npm run test:e2e:build   # docker:up:test は自動起動; generate-code + db:push + db:generate + db:seed-baseline + build
npm run test:e2e:cy:api  # API のみの Cypress スペック
npm run test:e2e         # Cypress フルスイート（build + start + run）
npm run docker:down:test # テスト終了後にテスト用データベースを停止
```

### E2E テスト — ホットリロードモード

```bash
npm run test:e2e:dev     # docker:up:test は自動起動; 開発サーバーモード（ビルド不要）
npm run docker:down:test # テスト終了後にテスト用データベースを停止
```

`NODE_ENV=test` はすべての `test:e2e` スクリプトで自動的に設定されます — 手動での環境切り替えは不要です。

Cypress のパターンと CI/CD 設定については [docs/knowledge/testing-cypress.md](docs/knowledge/testing-cypress.md) を参照してください。

---

## 環境設定

Next.js は `NODE_ENV` に基づいて環境ファイルを自動的に読み込みます:

| ファイル | 環境 | 備考 |
|------|------------|-------|
| `.env` | 全環境 | 共通ベースライン（コミット済み） |
| `.env.development` | 開発 | コミット済み: PORT 3001、postgres-dev（ポート 5433） |
| `.env.development.local` | 開発 | gitignore 済み: `AUTH_SECRET`、`COMPOSE_PROJECT_NAME`、ローカルでの上書き |
| `.env.test` | テスト/E2E | コミット済み: テスト用ポート、`COMPOSE_PROJECT_NAME`、テスト専用の設定 |
| `.env.test.local` | テスト/E2E | gitignore 済み: `AUTH_SECRET`、`MOCK_GOOGLE_OAUTH_TEST`、ローカルでの上書き |
| `.env.local` | 開発、本番 | gitignore 済み。`NODE_ENV=test` のときは読み込まれません |
| `.env.production`、`.env.production.local` | 本番 | gitignore 済み。Vercel ではダッシュボードで変数を設定 |

`.local` ファイルはコミット済みの対応ファイルより優先されます。`docker:up:*` / `docker:down:*` も同じ組
（`.env.<env>`、次に `.env.<env>.local`）を読み込みます。

主要な変数:

| 変数 | 開発 | テスト | 本番 |
|----------|------------|------|-----------|
| `PORT` | 3001 | `.env.test` の `PORT` | Vercel が割り当て |
| `DATABASE_URL` | `postgresql://…@localhost:5433/my_next_dev` | `postgresql://…@localhost:<POSTGRES_PORT>/my_next_test` | Vercel 環境変数 |
| `REDIS_URL` | 未設定（インメモリフォールバック） | `redis://localhost:<REDIS_PORT>` | マネージド |
| `AUTH_SECRET` | `.env.development.local` で設定 | `.env.test.local` で設定 | Vercel で設定 |
| `NEXTAUTH_URL` | `http://localhost:3001` | `http://localhost:<PORT>` | 本番 URL |

テスト用ポートは `.env.test` の `PORT`、`POSTGRES_PORT`、`REDIS_PORT` です。`docker-compose.test.yml` はこれらが未設定の
ときだけ 5432 / 6379 を使います。手動での環境切り替えやシンボリックリンクは不要です。

### ポート番号の変更

ポートが他のアプリケーションや別のチェックアウトと競合する場合は、`.local` ファイルで上書きしてください —
`docker-compose.*.yml` の編集は不要です。コミット済みファイルの URL にはポート番号が直接書かれているため、一緒に変更します:

- 開発（`.env.development.local`）: `PORT` と `NEXTAUTH_URL`、`POSTGRES_PORT` と `DATABASE_URL`
- テスト（`.env.test.local`）: `PORT` と `NEXTAUTH_URL`、`POSTGRES_PORT` と `DATABASE_URL`、`REDIS_PORT` と `REDIS_URL`、
  およびそのチェックアウト専用の `COMPOSE_PROJECT_NAME`

### ローカルでの本番ビルド

`build:full` をローカルで実行するには `.env.production` と `.env.production.local`（いずれも gitignore 済み）が必要です。ローカルで本番コードパスをテストする場合は、既存のテスト用コンテナを再利用できる `.env.test` + `docker-compose.test.yml` の組み合わせが手軽な代替手段です。

---

## デプロイメント

**Vercel** がデフォルトのデプロイ先です — 設定不要です。

**検索エンジンへのインデックスはデフォルトでブロックされます。** 生成される
アプリは主に社内向けツールであり、Vercel の *production* デプロイは
preview デプロイと異なり自動的なクローラー保護を受けません。
`lib/site-config.ts` の `seo.noindex` はデフォルトで `true` です。
インデックスを許可するには `false` に設定してください。詳細は
[docs/knowledge/noindex-default-and-branding-env-vars.md](docs/knowledge/noindex-default-and-branding-env-vars.md)
を参照。

**GCP Cloud Run** は `code_generator/json_schema.yaml` の `x-cloud` アノテーションによるオプトインです（デフォルトでコメントアウト）。`enabled: true` と `provider: gcp` の両方を明示指定した場合のみ有効化され、未指定であれば生成物に影響はありません。

有効化すると、`generate-code` は追加で以下を生成します:
- `HEALTHCHECK` 付きのマルチステージ・non-root `Dockerfile` および `.dockerignore`
- `output: 'standalone'` を設定した `next.config.ts`
- プライベートな GCS バケットに保存する添付ファイル。認可付きの添付ルートがストリーム配信します（アップロードルートはどのストレージでも共通です）
- Cloud Run 内部ポート `:8080` がリダイレクトの `Location` ヘッダーに漏出しないようにする `proxy.ts` のヘッダー書き換え

`scripts/` 配下の冪等な自動化スクリプトが GCP 側を駆動します。実行順は
`x-cloud` 有効化 → `generate-code` → `gcp-setup.sh` → `gcp-deploy.sh` →
（必要なら）`gcp-seed.sh` です:

| スクリプト | 用途 |
|---|---|
| `gcp-env.sh` | 環境変数の読み込み；シークレットの一度きり生成・永続化 |
| `gcp-setup.sh` | GCP インフラ（Cloud SQL、サービスアカウント、Upstash、Secret Manager、GCS）の冪等プロビジョニング |
| `gcp-deploy.sh` | イメージビルド・マイグレーション実行・Cloud Run へのデプロイ |
| `gcp-seed.sh` | データベースのシード |
| `gcp-teardown.sh` | GCP リソースの削除（2段階確認付き） |
| `gcp-task-runner.sh` | `task:run-all` を実行する夜間 Cloud Run Job + Cloud Scheduler ジョブのプロビジョニング（`DRY_RUN=true` でプレビュー） |
| `gcp-task-runner-teardown.sh` | `gcp-task-runner.sh` が作成したリソースのみを削除（プロジェクトは削除しない）。監査ログ用バケットは `DELETE_AUDIT_LOG_BUCKET=true` の場合のみ（`DRY_RUN=true` でプレビュー）。`docs/knowledge/gcp-task-runner-operations.md` を参照 |

`gcp-deploy.sh` は `generate-code` が生成する `Dockerfile` を要します —
`x-cloud` を有効化した**後**に `generate-code` を実行し、`gcp-deploy.sh`
より前に済ませてください。`gcp-setup.sh` にはこの依存はなく、
`generate-code` の前後どちらでも実行できます。順序が重要な理由と実測結果
は [docs/knowledge/gcp-automation-design.md](docs/knowledge/gcp-automation-design.md)
のランブックを参照してください。

GCP はデータベースに直結します（`DATABASE_URL`、`PrismaPg`、pooler 無し、`STATEMENT_TIMEOUT_MS` 適用）。Accelerate（`PRISMA_DATABASE_URL`）は全環境（本番含む）でデフォルト無効です — 詳細は `docs/knowledge/architecture-overview.md` の「Environment configuration」節と `lib/prisma.ts` のコメントを参照してください。

---

## プロジェクト構成

```
app-generator/
├── app/                      Next.js App Router
│   ├── [locale]/             すべてのユーザー向けページ（ロケールプレフィックス付き URL）
│   │   ├── {entity}/         エンティティごとに生成された CRUD ページ
│   │   ├── docs/             自動生成されたエンティティドキュメント（MDX）
│   │   ├── login/            認証ページ（手書き）
│   │   ├── register/         登録ページ、register/complete を含む（手書き）
│   │   └── setting/          ユーザー設定: MFA、アカウントリンク（手書き）
│   ├── api/
│   │   ├── {entity}/         生成された REST エンドポイント（api: true の場合）
│   │   └── auth/             Auth.js v5 ルートハンドラー（手書き）
│   └── generated/            プレースホルダーディレクトリ
├── code_generator/           Python コード生成パイプライン
│   ├── json_schema.yaml      唯一の情報源: エンティティ定義
│   ├── generate.py           メインオーケストレーター
│   ├── generators*.py        出力タイプごとのコンテキストビルダー
│   ├── templates/            Jinja2 テンプレート（*.jinja2）
│   └── tests/                ジェネレーター用 pytest ユニットテスト
├── components/               React コンポーネント
│   ├── _standard/            共有 UI（ListWrapper、FormSkeleton — 手書き）
│   └── {entity}/             エンティティごとに生成されたコンポーネント
├── lib/                      ビジネスロジックとユーティリティ
│   ├── {entity}/             エンティティごとに生成されたサービス/アクション/タイプ/ゲッター
│   ├── auth/                 認証ヘルパー（手書き）
│   ├── mfa/                  TOTP/MFA ロジック（手書き）
│   ├── account-link/         OAuth アカウントリンク（手書き）
│   ├── authz.ts              認可の強制（手書き）
│   └── prisma.ts             Prisma クライアントシングルトン
├── prisma/                   データベーススキーマとマイグレーション
│   ├── schema.prisma         正式な DB スキーマ（手書き）
│   └── migrations/           Prisma マイグレーション履歴
├── scripts/                  ユーティリティスクリプト
│   ├── seed-baseline.ts      ベースラインデータのシーディング
│   └── run-next-dev.js       開発サーバー起動スクリプト
├── cypress/                  E2E テスト
│   ├── e2e/                  エンティティごとに生成されたスペック + 手書きフローテスト
│   └── support/              エンティティごとに生成されたヘルパー + フィクスチャ
├── docs/
│   ├── generated/            自動生成されたエンティティリファレンスドキュメント
│   └── knowledge/            手書きのアーキテクチャナレッジドキュメント
├── messages/                 i18n 翻訳ファイル（en、ja）
├── mobile/                   生成される Expo アプリ（x-generator.mobile.enabled が true の場合のみ）
├── auth.ts                   Auth.js v5 設定（手書き）
├── proxy.ts                  Next.js ミドルウェア（手書き）
└── docker-compose.*.yml      環境ごとの DB + Redis コンテナ
```

---

## ドキュメント

アーキテクチャ関連のドキュメントはすべて `docs/knowledge/` に格納されています:

| ファイル | 内容 |
|------|---------|
| [architecture-overview.md](docs/knowledge/architecture-overview.md) | コード生成パイプライン、プロジェクト構成、生成コードと手書きコードの境界、技術スタック、環境設定 |
| [schema-yaml-configuration.md](docs/knowledge/schema-yaml-configuration.md) | `code_generator/json_schema.yaml` の全リファレンス |
| [dashboard-guide.md](docs/knowledge/dashboard-guide.md) | ダッシュボードの使い方：エンティティの登録、ウィジェットエディタ、エラーメッセージ、利用者向け設定、`POST /api/dashboard/aggregate` |
| [prisma-schema-conventions.md](docs/knowledge/prisma-schema-conventions.md) | Prisma モデルの命名、インデックス、リレーション規約 |
| [code-generation-custom-extensions.md](docs/knowledge/code-generation-custom-extensions.md) | 拡張ポイント: 生成ファイルを上書きせずにカスタムコードを追加する場所 |
| [testing-cypress.md](docs/knowledge/testing-cypress.md) | 生成された Cypress パターン、MUI インタラクションヘルパー、CI/CD 設定 |
| [multi-tenancy-and-permissions.md](docs/knowledge/multi-tenancy-and-permissions.md) | テナント分離、RBAC、作成者/担当者アクセス制御 |
| [authentication.md](docs/knowledge/authentication.md) | Auth.js v5 セットアップ、Google SSO、MFA/TOTP、アカウントリンク |
| [performance-improvements.md](docs/knowledge/performance-improvements.md) | ストリーミング Suspense、スケルトン画面、並列フェッチ |
| [troubleshooting.md](docs/knowledge/troubleshooting.md) | ビルド、テスト、コード生成、データベースの一般的な障害パターンと段階的な修正手順 |
| [i18n-locale-routing.md](docs/knowledge/i18n-locale-routing.md) | next-intl v4 セットアップ、ロケールルーティング、翻訳ファイル規約 |
| [dark-mode-and-hydration.md](docs/knowledge/dark-mode-and-hydration.md) | システム連動ダークモード、SSR セーフなテーマ初期化 |
| [timezone-handling.md](docs/knowledge/timezone-handling.md) | サーバー/クライアントのタイムゾーン規約、`app_setting.timezone` の `Timezone` enum |
| [child-datagrid-reference-columns.md](docs/knowledge/child-datagrid-reference-columns.md) | インライン DataGrid 子エンティティ、参照列のレンダリング |
| [mobile-responsive-layout.md](docs/knowledge/mobile-responsive-layout.md) | レスポンシブレイアウト規約、検索ヘッダーアイコン、モバイルアカウントセクション |
| [relation-picker-rest-route.md](docs/knowledge/relation-picker-rest-route.md) | `GET /api/{entity}/options`：リレーションピッカー用の REST 検索と ID 参照。Web のオートコンプリートと同じ関数を実行し、認証・権限・組織分離を共有 |
| [comment-and-mention-rest-routes.md](docs/knowledge/comment-and-mention-rest-routes.md) | コメントの追加・編集・削除と `@` メンション候補検索の REST ルート。編集フォームと同じアクションを認証済み呼び出し元として実行。アクセス検査・入力検証・テスト |
| [x-autocomplete-context.md](docs/knowledge/x-autocomplete-context.md) | FK フィールドの `x-autocomplete-context`：対象の `autocomplete_filter.ts` に渡るフォーム値、生成されるフォームと分割アクションの経路、検証 |
| [mobile-app.md](docs/knowledge/mobile-app.md) | 生成される Expo モバイルアプリ：`x-nav` からのフッタータブと下位階層、エンティティ画面、ヘッダー、トークン認証、Playwright 検証 |
| [list-search-panel.md](docs/knowledge/list-search-panel.md) | デスクトップ／モバイル Web の一覧の検索ボックス・複数列ソート・複数項目フィルタ：一覧ページが渡す仕様、Expo 一覧と共有するロジック（`lib/_list_query.ts`）、グリッド自身のヘッダ操作との併用、テスト |
| [search.md](docs/knowledge/search.md) | エンティティ横断全文検索：スキーマオプトイン・pg_bigm・認可・生成 API と UI |
| [appendix/approval-flow.md](docs/knowledge/appendix/approval-flow.md) | 承認フローシステムの詳細、承認後イベント発火（`on_approved`） |
| [appendix/comment-bridge.md](docs/knowledge/appendix/comment-bridge.md) | コメントブリッジシステムの詳細 |
| [appendix/inventory-reservation-split.md](docs/knowledge/appendix/inventory-reservation-split.md) | インベントリ予約（`x-reservation`）、分割（`x-splittable`）、入荷（`x-ledger-source`）の汎用プリミティブ — 現在の挙動 |
| [cleanup.md](docs/knowledge/cleanup.md) | 生成ファイルの削除: デフォルトクリーンアップ、マニフェスト vs スキーマ駆動、`--prune-orphans`、孤児ファイル処理 |
| [gcp-automation-design.md](docs/knowledge/gcp-automation-design.md) | GCP Cloud Run デプロイ: `x-cloud` オプトイン、Dockerfile、GCS アップロード、環境自動化スクリプト |
| [claude-code-settings-consumer-side.md](docs/knowledge/claude-code-settings-consumer-side.md) | `.claude/settings.json` の読み込みルール、OS非依存な権限記法、複合コマンドのマッチングの罠、設定ファイルが実際に読み込まれたかの確認方法 — 本リポジトリまたは `app-template` の `.claude/settings.json` を編集する前に読むこと |
| [legal-documents.md](docs/knowledge/legal-documents.md) | 利用規約・プライバシーポリシー画面: 文書の言語がサイトUIの言語一覧から独立している理由、Markdown採用（JSON/MDX不採用）の理由、文書の言語追加手順 |
| [generated-documentation-and-openapi-spec.md](docs/knowledge/generated-documentation-and-openapi-spec.md) | 生成される各エンティティのドキュメントの「Constraints」節（承認フロー・書き込みロック）と `docs/generated/openapi.json`（OpenAPI 3.1 ビルド成果物）— 一覧クエリパラメータ、`readOnly`、bulkのrequestBody、操作別4xx応答、import/exportパス。加えて `GET /api/openapi.json`（認証付き配信route、全環境）と `SWAGGER_UI_ENABLED` で有効化する `/swagger` 画面（開発・ステージング限定） |
| [api-idempotency-and-rate-limiting.md](docs/knowledge/api-idempotency-and-rate-limiting.md) | 単一レコード作成エンドポイントの `Idempotency-Key` 対応（対象レコードと同一トランザクションのDBテーブル・保持期間1日）と `api:read`/`api:write` の API キー単位流量制限 |
| [mobile-executable.md](docs/knowledge/mobile-executable.md) | 生成される Expo アプリを開発用・リリース用にビルドする手順：目的ごとの経路（Expo Go・デバッグ APK・development build・リリース APK・EAS の内部配布ビルド・ストア公開）、ホストの準備（JDK・Android SDK・WSL2 上のエミュレータ）、iOS の経路、接続先サーバーの設定、`x-generator.mobile` のリリース設定（アプリケーション ID・アイコン・スプラッシュ・EAS プロジェクト・アップデート・ビルドプロファイル別の API URL） |
| [scheduled-task-operations.md](docs/knowledge/scheduled-task-operations.md) | 定期タスク：`depends_on` による順序、実行ガードと業務日付、管理画面、`task:run-all`、GCP での実行 |
| [audit-log-append-only.md](docs/knowledge/audit-log-append-only.md) | 追記専用の `audit_log`：クライアントガード、行トリガー、月次パーティション、連鎖ダイジェスト、書き込み一回限りのストレージ、制限付きデータベースロールへの切り替え |
| [logging.md](docs/knowledge/logging.md) | `lib/logger.ts`：値を伏せて出力するロガー（認証情報らしいキー、メールアドレス、Error オブジェクト）、ルールの拡張、`no-console` lint ルールとその許可リスト |
| [list-panel-trigram-filter.md](docs/knowledge/list-panel-trigram-filter.md) | トライグラム列に対する一覧の検索ボックスと、列単位の `x-trigram-filter` |
| [api-key-hashing.md](docs/knowledge/api-key-hashing.md) | API キーは SHA-256 ハッシュ (`api_key.key_hash`) のみを保存し、アカウント設定画面で発行した時に一度だけ表示。移行 SQL の雛形と消費者側の手順 |
| [api-key-expiry.md](docs/knowledge/api-key-expiry.md) | `authenticateApiKey()` でチェックする任意設定の `api_key.expires_at`。`null` は無期限、期限切れは `401 API key expired.` で拒否 |
| [api-key-scope.md](docs/knowledge/api-key-scope.md) | ユーザごとに複数の API キー。各キーは全権限またはロールに限定。ロールのキーからの除去、無効化されたユーザ、permission 行による `audit_log` の読み取り、`audit_log.api_key_id`。移行 SQL の雛形と消費者側の手順 |

---

## 現在の状況・ロードマップ

### 実装済み

| 機能 | ステータス |
|---------|--------|
| スキーマ駆動 CRUD 生成 | ✅ 実装済み |
| API キー認証付き REST API | ✅ 実装済み |
| ガントチャートビュー | ✅ 実装済み |
| 生成された Cypress テスト | ✅ 実装済み |
| メール/パスワード認証 | ✅ 実装済み |
| Google SSO（Auth.js v5） | ✅ 実装済み |
| アカウントリンク | ✅ 実装済み |
| ロールベースアクセス制御 | ✅ 実装済み |
| コメントスレッド | ✅ 実装済み |
| 添付ファイル管理 | ✅ 実装済み |
| 国際化（en/ja） | ✅ 実装済み |
| ダークモード | ✅ 実装済み |
| レート制限 | ✅ 実装済み |
| ストリーミング Suspense / スケルトン画面 | ✅ 実装済み |
| ダッシュボードチャート（x-display.dashboard） | ✅ 実装済み |
| インベントリ予約（x-reservation） | ✅ 実装済み |
| インベントリ台帳（x-ledger-source） | ✅ 実装済み |
| 分割アクション（x-splittable） | ✅ 実装済み |
| 承認明細ヘルパー（x-approval-lines） | ✅ 実装済み |
| 終端却下（x-readonly-fields）/ 却下イベント発火（on_rejected_dispatch） | ✅ 実装済み |
| 整数 enum | ✅ 実装済み |
| nativeEnum 型安全性（6フィールド昇格） | ✅ 実装済み |
| FK スカラー自動推論 | ✅ 実装済み |
| FK オートコンプリートカスタムフィルターフック | ✅ 実装済み |
| 組織アイソレーション強制（組織跨ぎ更新系操作の拒否） | ✅ 実装済み |
| ラッパーコンポーネントアーキテクチャ | ✅ 実装済み |
| MUI 非依存の生成コード（ラッパー第2弾） | ✅ 実装済み |
| コメントリアクション | ✅ 実装済み |
| ブリッジパターンの汎用化 | ✅ 実装済み |
| エンティティ横断全文検索（x-generate.search） | ✅ 実装済み |
| 承認後イベント発火（on_approved） | ✅ 実装済み |
| モバイルヘッダー / サイドバーアカウントセクション | ✅ 実装済み |
| スキーマ駆動テキストエリア行数（x-ui.rows） | ✅ 実装済み |
| GCP Cloud Run デプロイ（x-cloud） | ✅ 実装済み |
| 監査ログビューア | ✅ 実装済み |
| GDPR / データ保護（x-pii, anonymizeUser） | ✅ 実装済み |
| `x-gdpr-mode`・`x-retention` 注釈 | スキーマ検証のみのラベル。生成物への効果なし |
| 添付ファイル表示オプトアウト（showImages/showFiles） | ✅ 実装済み |
| 性能ハードニング（statement_timeout, FK インデックス, GIN インデックス, COUNT オプトアウト） | ✅ 実装済み |
| 宣言的な書き込みロック値（x-write-locked-values） | ✅ 実装済み |
| Stripe 決済（x-payment） | ✅ 実装済み |
| 版管理された履歴（x-version-of） | ✅ 実装済み |
| 定期タスク（x-scheduled-task、実行ガード、管理画面、GCP タスクランナー） | ✅ 実装済み |
| OpenAPI ドキュメント、行単位の capabilities、冪等キー、API キー有効期限 | ✅ 実装済み |
| Expo モバイルアプリ（オプトイン、x-generator.mobile.enabled） | ✅ 実装済み |

> **後方互換（v1.4 → v1.5）**: 非破壊的変更。既存のスキーマはそのまま動作します。エンティティ横断検索はエンティティごとのオプトイン（`x-generate.search: true`）です。承認後イベント発火はスキーマに `x-approval.on_approved` を設定した場合のみ有効になります。

> **後方互換（v2.0 → v3.0）**: 8領域で**破壊的変更**あり — デフォルト `statement_timeout`（30秒、直結接続パス）、`pageSize > 200` は切り詰めではなく `400` を返すように変更、組織スコープの更新系操作がID指定での組織跨ぎアクセスを拒否するように変更、新規 `user.anonymized_at` カラム、新規 `audit_log.actor_user` 外部キー制約、6件の旧`Int`フィールドの`nativeEnum`化、新規 `notification` テーブル、`nativeEnum` メンバー名の小文字スネークケースへの正規化。後五者は既存データベースで `prisma db push`/`migrate deploy` および/またはデータ移行が必要（`nativeEnum` 化フィールドはデータ損失を避けるため事前に明示的な `ALTER TABLE ... USING` が必要・外部キーは事前に孤立行の掃除が必要な場合あり・メンバー名の正規化は [docs/knowledge/enum-member-naming.md](docs/knowledge/enum-member-naming.md) の移行 SQL が必要）。GCP デプロイ・添付ファイル表示オプトアウトは非破壊的です。詳細は [docs/UPGRADE-3.0.md](docs/UPGRADE-3.0.md) を参照してください。

### 開発中

部分的に実装された機能については [ロードマップ](#ロードマップ) セクションを参照してください。

### 計画中

- 大規模データセット（10 万行以上）のパフォーマンス改善
- ホスト型ノーコードスキーマエディター

---

## ライセンス

このプロジェクトは **Business Source License 1.1（BUSL-1.1）** の下でライセンスされています。

### できること

ジェネレーターを使用したアプリケーションの構築・商用化・配布、および内部利用のためのジェネレーター改変が許可されています。

- ✅ Use the generator to build and commercialize web applications
- ✅ Modify the application framework, generated code, and configuration
  files freely — these modifications do not need to be shared publicly
- ✅ Distribute your customized application (framework + generated code)
  without sharing modifications publicly
- ✅ Modify the generator for internal use

### 改変の共有について

公開共有の要件は `code_generator/` 内のジェネレーターソースコード（`.py`、`.jinja2` 等）の改変にのみ適用されます。生成コード、フレームワークコード、設定ファイルは非公開にできます。

The public sharing requirement applies only to modifications of
**generator source code** — source files (`.py`, `.jinja2`, and similar
programming language files) within the `code_generator/` directory.

Schema definitions (`.yaml`, `.json`) and all files outside
`code_generator/` — including generated code, framework code,
components, and configuration — may be kept private.

> **Example**: If you improve the Python code generator, share those
> improvements. If you customize your authentication flow, form
> components, or API routes, those are yours to keep private.

### できないこと

競合する商用コード生成サービスの運営は禁止されています。

- ❌ Use the generator to operate a competing commercial code generation
  service (Competing Use)

### MIT への移行

このバージョンの最初の公開リリースから 4 周年の日に、ライセンスは自動的に MIT ライセンスに転換されます。

On the fourth anniversary of the first public release of this version, the license automatically converts to the **MIT License**.

### 商用ライセンス

BUSL-1.1 の許諾範囲外での利用には商用ライセンスが必要です。

If you need to use this software in a way not permitted by BUSL-1.1, contact [contact@rhymion.com](mailto:contact@rhymion.com).

See [LICENSE](./LICENSE) for the full license text.

法的効力は英語版（LICENSE）が優先されます。

---

## コントリビューション

コントリビューションを歓迎します。プルリクエストを提出することで、あなたのコントリビューションがこのプロジェクトと同じ条件でライセンスされることに同意したものとみなします。

大規模な作業を始める前に、アプローチについて話し合うために Issue を開いてください。

---

## このプロジェクトについて

このアプリケーションは [Rhymion Labs](https://rhymion.com) によって開発されています（2026 年創業）。

私たちは、組織がコアビジネスからエンジニアリングリソースを転用することなく、必要な社内ツールを構築できるよう支援することに注力しています。

- ウェブサイト: [rhymion.com](https://rhymion.com)
- GitHub: [github.com/rhymion](https://github.com/rhymion)
- LinkedIn: [linkedin.com/company/rhymion](https://linkedin.com/company/rhymion)
- お問い合わせ: [contact@rhymion.com](mailto:contact@rhymion.com)
