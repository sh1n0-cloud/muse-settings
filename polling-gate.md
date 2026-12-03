# ポーリングゲート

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
- `shadow`: 毎回評価し、集約結果や一致したキーをログに残すが、エージェントは起こさない。発火間隔の制限は適用されない。変化ベースでは `shadow` 自体はベースラインを記録しないので、`sig_changed` をポーリング間の変化として使わず、連続するログのキーや件数を比べて発火候補を再現する。
- `stopped`: 通常の実行では取得元を評価せず、`SILENT` を返す。下記の dry-run では評価できる。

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
- エンジンはレベルトリガのフックについては fail-quiet である。評価のエラーはポーリングのログに項目ごとのエラー結果として（理由なしで）記録され、推測でエージェントを起こすことはしない。変化ベースのフックは代わりに、エラーの遷移を変化として扱って起こす（上記のとおり）。設定やロックのエラーのようなトップレベルの失敗は標準エラー出力にだけ出て、ポーリングのログには行が残らない。そのため、ポーリングが静かでも、それだけでゲートが正常とは言えない。対象の出来事が重要なゲートには、手法のスキルが述べる低頻度のセーフティネットを組み合わせること。ゲートの不具合が、見逃しではなく遅れで済むようにするためである。
- 前提は、Muse のホスト上の python3（エンジンは標準ライブラリのみを使用し、Unix の `fcntl` を含む）と、リモートの取得元が読むホスト上の python3 と `find` である。実行環境がフックスクリプトをシェル経由ではなく直接実行する場合は、コピー後に `unified-gate.sh` を実行可能にすること。例のフック定義の `script_timeout_secs` は例示であり、エンジン内部の570秒のガードは、実行環境がフックスクリプトに約600秒までを許すことを前提にしている。
- この仕組みは Muse のフック実行環境（`HATCH_HOOK_*` 環境変数と、エージェントを起こすかどうかを実行環境が決める仕組み）の上に作られている。単独の cron デーモンではない。
