# 初期表示用の画像

展示開始時に表示したい正方形画像を、このフォルダへ置いてください。
対応形式は `jpg`、`jpeg`、`png`、`webp` です。

任意で、画像と同じ名前の JSON ファイルを置くと、右側にプロンプトとセンサー値を表示できます。

```json
{
  "prompt": "a quiet room, reconstructed from light and pulse",
  "sensors": {
    "bpm": 72,
    "sound": 34.5,
    "temp": 23.8,
    "humid": 61.0
  }
}
```
