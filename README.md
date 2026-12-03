# muse-settings

## 概要

ある Muse のホームディレクトリから、再利用する価値のある設定・フック・スキルだけを選んで公開するもの。実際の設定、チャット ID、状態、ログは決して含まない。このリポジトリのパスは、そのまま Muse のホームでの配置先を表す。

リポジトリのルートは Muse のホームディレクトリのトップレベルを写したものなので、**このリポジトリのパスはそのまま配置先を表す**。

## 中身

| パス | 内容 |
| --- | --- |
| `polling-gate.md` | ポーリングゲートのドキュメント。仕組み、設定ファイルの項目、導入手順。 |
| `hooks/unified/unified-gate.py` | ゲートのエンジン。宣言的な設定を1つ読み、そのフックに登録された取得元をすべて評価し、FIRE か SILENT を出力する。Python 標準ライブラリのみ。 |
| `hooks/unified/validate_gate.py` | 設定の検証器。設定を編集するたびに実行し、OK と表示されたときだけ変更を残す。 |
| `hooks/unified/unified-gate.sh` | フック実行時のラッパー。現在のフック ID でエンジンを実行し、FIRE のときだけエージェントを起こす。 |
| `hooks/unified/gate.example.json` | 例の設定。架空の見守りが3件、取得元の種類ごとに1件ずつ入っている。自分の `gate.json` に置き換える。 |
| `hooks/definitions/example-gate.json` | 例のフック定義。60秒ごとにゲートをポーリングし、エージェントを起こす通知をチャットへ届ける。届け先のチャット ID はプレースホルダである。 |
| `workspace/custom-skills/scheduled_task_token_reduction/` | 手法のスキル。まず空振りのコストを測り、既定でゲート化し、偽陰性ゼロのシャドー運用で切り替え、旧定義をロールバック用に残す。 |
| `workspace/custom-skills/polling_interval_settings/` | 間隔のスキル。外側のポーリングと内側の間隔制限は別の層であり、実効間隔は最も遅い層で決まる。レベルトリガの取得元を外側のポーリングに合わせてはいけない。 |

## ライセンス

MIT — `LICENSE` を参照。
