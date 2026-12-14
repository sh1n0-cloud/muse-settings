# ポーリングゲート

更新日 2026-12-14（設定 `unified-gate/v1`、状態シグネチャ `v2`）

Muse のフックが短い間隔で実行する小さな決定的スクリプトが、見守りの条件を自分で確認する。確認するものは、Space の SQLite データベースの行（読み取り専用で開く）、JSON の状態ファイル、SSH 越しに見る別ホストのディレクトリ一覧などである。注意が要るものが何もなければ、スクリプトは SILENT と出力し、トークンは一切消費されない。条件が成立したときだけエージェントを起こし、エージェントが通知や判断の作業を行う。抽出元の運用では、測定した1週間で定期実行の 89.7% が報告なしで、全入力トークンの 80.8% を消費していた。トークンの節約は、この空振りを止めることで生まれる。

## 仕組み

- 1つのフック定義が `unified-gate.sh` を短い間隔でポーリングする。ラッパーはそのフックの ID でエンジンを実行し、エンジンはそのフックに登録された設定項目だけを評価する。
- 取得元は3種類ある。`remote_files` は SSH ホスト上のディレクトリを一覧する（接続は1回、find を使う固定の読み取り方式で、名前・サイズ・更新時刻だけを取得する）。`local_sqlite` はデータベースを読み取り専用で開き、テーブルまたは単一の SELECT 文を読む。`local_json` は JSON ファイルを読み、その中のリストを選択する。
- 各項目は `where` 条件（eq、ne、in、not_in、exists、regex）で任意のフィールドについてレコードを絞り込み、キーフィールドで一致を識別する。
- トリガは2方式。レベルトリガ（既定）は、いずれかの項目で1件以上が一致している間、`interval_min` で発火間隔を制限しながら繰り返し発火する。変化ベース（`on_change_safetynet_min` がゼロより大きい）は、一致したキーの集合や件数が変化したときに発火する。集合が空になったときや、取得元がエラーになったり復旧したりしたときも含む。評価の失敗もシグネチャを変えるためである。加えて、セーフティネットの間隔が過ぎたときに発火し、初回はベースラインだけを記録する。
- 状態、ロック、フックごとの JSONL ログは `~/hooks/state/unified/` と `~/hooks/logs/unified/` にあり、`GATE_STATE_DIR`、`GATE_LOCK_DIR`、`GATE_LOG_DIR` 環境変数で場所を変更できる。`GATE_SSH_COMMAND` はリモートの取得元で使う SSH コマンドを上書きする。

### `gate.json` の項目

スキーマは `unified-gate/v1`。エンジンは設定を読み込むときに検証器を通す。検証器を通ることと、取得元から実際に読めることは別。

| エンジンが使う項目 | 内容 |
| --- | --- |
| `hooks` のキー | フック ID。フック定義の `id` とそろえる。 |
| `hooks` の `mode` | 評価・発火のモード。下記参照。 |
| `hooks` の `interval_min` | 前回の発火から次の発火までの間隔を制限する（分）。ポーリング自体の間隔ではない。 |
| `hooks` の `on_change_safetynet_min` | `0` ならレベルトリガ。正の値なら変化ベースに切り替わり、変化がなくてもこの分数が経つと発火の候補になる。 |
| `hosts` | `remote_files` が参照するホスト名ごとに、SSH コマンドを引数の配列で `ssh` に、タイムアウトを秒で `timeout_sec` に書く。1つのフックが参照できるリモートホストは1つまで。 |
| `items` の `id`、`hook`、`source` | 順に、設定内で重複しない項目 ID、所属するフック ID、取得元の種類と設定。取得元ごとの書き方は `gate.example.json` を参照。 |
| `items` の `where`、`key`、`select` | 順に、絞り込み条件（省略可）、一致を識別するレコードのフィールド、JSON からレコードを取り出すパス。JSON 以外では `select` は `$` 固定。 |
| `items` の `expect` | 取得元に期待する形。`source_present: true` は検証器が必須とする。評価時は `require` で JSON のルートに必要なキー、`columns` で SQLite に必要な列、`record_keys` で各レコードに必要なキーを確認する。 |

次の `hooks` 項目は運用の記録用。検証器はこれらを必須とするが、エンジンは評価や発火には使わない。

| 項目 | 記録する内容 |
| --- | --- |
| `prompt_ref` | プロンプトファイルの参照先。例の `prompts/` は同梱していないので、自分の見守りに合うファイルを用意する。エンジンがファイルを読み込むわけではない。 |
| `ledger` | 処理済みと分かる記録や状態。 |
| `safety_net` | 見逃しに備えて別に動かす確認処理。これを書くだけでは処理は登録されない。 |
| `status` | 移行時の区分。`candidate` または `equivalent-reference`。後者は `mode: "stopped"` の場合だけ検証を通る。 |
| `target_chat` | 通知先の控え。実際の宛先はフック定義の `delivery.to` で指定する。 |
| `origin` | 置き換え元のジョブやフック、Space など。 |

### `mode` の違い

- `live`: 取得元を評価し、トリガと間隔の条件を満たせば発火する。
- `shadow` は毎回評価し、エージェントを起こさず、ベースラインも更新しない。変化ベースの発火候補は各項目の `digest`、件数、評価結果を時系列で比較し、発火間隔とセーフティネットを適用して再現する。`sig_changed` は保存済み状態との比較なので、前回のポーリングとの差を表さない。
- `stopped`: 通常の実行では取得元を評価せず、`SILENT` を返す。下記の dry-run では評価できる。

## 状態の移行と再試行

- `interval_min: 5` は前回の発火判定に使ったポーリング開始から300秒以上経過した最初のポーリングで発火可能になる。変化ベースの初回は基準を記録し、その時刻から間隔を測る。
- 一致した全レコードの `key` は文字列または整数が必要。欠落、真偽値、その他の型は評価エラーになる。文字列と整数を区別して全キーを並べ替え、重複を含めて SHA-256 で比較する。取得順の違いは無視する。
- 旧状態のキーは先頭500件で切れている可能性がある。旧シグネチャは変化として扱うため、更新後に間隔を満たすと、対象が同じでも一度起動し得る。状態ファイルの手動削除は不要。
- Python、検証器、シェルを一緒に更新する。シェル経由では `--dispatch` によりロック中に状態を一時ファイルへ準備し、`wake` が終了コード0を返してから状態を置換する。失敗時は以前の状態で次回再評価する。対象が消えた場合の再送や、チャットへの配達完了までは保証しない。起動成功後、状態確定前に停止すると重複し得るため、処理済みの確認は配達側でも行う。
- Python を直接、通常モードで実行すると従来どおり状態を更新して FIRE / SILENT を返す。動作確認には下記の dry-run を使う。

## 設定とログの取り扱い

- `expect.require` は JSON 専用、`expect.columns` は SQLite 専用。`record_keys` を含め、各指定には空でない文字列を要素とする配列を使う。
- SQLite の `table` 形式は必要列だけを順次取得するが全行を走査する。大きな表では設定例のように `db` と `query` で行も絞る。`params` は位置指定なら配列、名前指定なら辞書にし、値には文字列・数値・真偽値・null を使う。SQL と実データの整合は dry-run で確認する。
- 新しいログと dry-run は生の `ids`・`keys` を出力しない。ダイジェストも照合可能なため、ログの閲覧者を限定する。新規ログはモード0600で作成し、既存ログの権限や内容は変更しない。自動削除は行わないため、運用側で保存期間を決めてローテーションする。

## 導入（Muse）

自分の Muse のホームディレクトリの同じパスへコピーする。フック定義は下のチェックリストに沿って編集してから配置する。

- `hooks/unified/` → `~/hooks/unified/`
- `hooks/definitions/example-gate.json` → `~/hooks/definitions/` 配下の自分のフック定義
- `workspace/custom-skills/scheduled_task_token_reduction/` → `~/workspace/custom-skills/scheduled_task_token_reduction/`
- `workspace/custom-skills/polling_interval_settings/` → `~/workspace/custom-skills/polling_interval_settings/`

自分の `gate.json` を書く前に、`workspace/custom-skills/` にある [scheduled_task_token_reduction](workspace/custom-skills/scheduled_task_token_reduction/SKILL.md) と [polling_interval_settings](workspace/custom-skills/polling_interval_settings/SKILL.md) を読む。

`gate.example.json` を起点に自分の `~/hooks/unified/gate.json` を書き、検証する。

```sh
python3 ~/hooks/unified/validate_gate.py ~/hooks/unified/gate.json
```

`OK` が出たら、エンジンを直接 dry-run して取得元を評価できるか確かめる。`inbox-gate` は自分のフック ID に置き換える。

```sh
HATCH_HOOK_DRY_RUN=1 python3 ~/hooks/unified/unified-gate.py --hook inbox-gate
```

評価結果の JSON では、`items` の各 `R` が `T` なら一致あり、`F` なら一致なし、`N` なら評価エラー。最終行は、一致があっても `SILENT` になる。dry-run はロックを取らず、状態やログを書かず、発火もしない。評価結果の JSON が出ない場合は標準エラーを確認する。dry-run で確かめられるのは評価までで、Muse での発火や配達は別に確認する。

### フック定義のチェックリスト

`hooks/definitions/example-gate.json` を自分の定義にするときは、次の値を見直す。

- `delivery.to`: 全ゼロのプレースホルダを届け先のチャット ID に置き換える。
- `id`: `gate.json` の `hooks` のキーと一致させる。
- `prompt`: 例は inbox 向け。起きたエージェントに何をしてほしいか、自分の見守りに合わせて書き直す。
- `presentation_locale`: 例の `en-US` を、届け先に合わせて見直す。
- `poll_interval_secs`: 外側のポーリング間隔（秒）。`gate.json` の `interval_min` は内側の発火間隔の制限（分）。発火の間隔には遅いほうが効く。変化ベースなら単位を換算して両者をそろえ、レベルトリガなら同じ対象を毎回再配達しないよう、内側に別の間隔を設ける。

## 注意事項

- ゲートは取得元へ決して書き込まない。SQLite データベースは読み取り専用の URI で開き、設定のクエリは単一の SELECT 文に制限され、リモートの読み取りはディレクトリエントリの一覧だけを行う。配信の記録はゲートではなく、起こされたエージェントの仕事である。
- リモートの取得元は、通常の SSH クライアントと同様に、設定された SSH ホストを信頼する。ホスト鍵は自分の SSH 設定で固定し検証すること。例のホストは架空である。
- レベルトリガでは評価エラーだけで起動しない。変化ベースではエラーへの遷移と復旧も変化に含む。重要な監視には別の低頻度チェックを併用する。
- 取得失敗は項目の `R: N` に `source_kind` と `error_type` を付ける。`ssh_failed` は接続コマンドの非ゼロ終了全般を表し、認証失敗とは限らない。ほかに `timeout`、`invalid_json`、`sqlite` などがある。起動・状態保存の失敗はログの最上位に `wake_failed`・`state_failed` を記録する。ログ書き込み失敗、設定やロックのエラーは標準エラー出力を確認する。
- 前提は、Muse のホスト上の python3（エンジンは標準ライブラリのみを使用し、Unix の `fcntl` を含む）と、リモートの取得元が読むホスト上の python3 と `find` である。実行環境がフックスクリプトをシェル経由ではなく直接実行する場合は、コピー後に `unified-gate.sh` を実行可能にすること。例のフック定義の `script_timeout_secs` は例示であり、エンジン内部の570秒のガードは、実行環境がフックスクリプトに約600秒までを許すことを前提にしている。
- この仕組みは Muse のフック実行環境（`HATCH_HOOK_*` 環境変数と、エージェントを起こすかどうかを実行環境が決める仕組み）の上に作られている。単独の cron デーモンではない。
