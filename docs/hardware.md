# 必要な部品と機材

この作品は、Raspberry Piで撮影・計測し、別の生成PCで画像を生成する構成です。下表は `src/raspberry_pi/camera_picam_hard.py` の完成構成を動かすための部品です。センサーやフィードバック装置を省いた最小構成でも、カメラ画像を生成PCへ送ることはできます。

## 全体構成

```text
Raspberry Piカメラ・センサー ── ネットワーク ── 生成PC
       │                                        ├─ 展示画面
       └─ Pi本体の画面・ボタン                     └─ 管理画面
```

Piと生成PCは同一LANまたはTailscaleで接続します。生成PCのアドレスは `.env` の `WINDOWS_SERVER_URL` に設定します。

## ネットワークとTailscale

会場のWi-Fiや設置場所が変わってもPiと生成PCを確実につなぐため、この作品ではTailscaleの利用を想定しています。Tailscaleは機器間の安全なネットワーク経路を作るものであり、画像生成サーバーそのものを公開するサービスではありません。

### 接続する機器

| 機器 | Tailscale | 役割 |
| --- | --- | --- |
| Raspberry Pi | 必須推奨 | 生成PCの `/generate` APIへ画像・センサー値を送信 |
| 生成PC | 必須推奨 | Piからの要求を受け、展示画面と管理画面を配信 |
| BLE中継用Windows PC | BLE中継を使う場合のみ | 展示操作を生成PCの `/control/input` APIへ送信 |
| 展示画面を表示するPC | 任意 | 生成PC上で画面を開く場合は不要。別PCで開く場合は同じTailnetに参加 |

### 初回設定

1. Raspberry Piと生成PCにTailscaleをインストールし、**同じTailnetのアカウント**でログインします。Piではインストール後に `sudo tailscale up` を実行します。WindowsではTailscaleアプリからログインします。
2. 生成PC上で `tailscale ip` と `tailscale status` を実行し、Tailscale IPまたはMagicDNS名を確認します。
3. Piのリポジトリ直下にある `.env` で、`WINDOWS_SERVER_URL` を次の形式で設定します。

   ```dotenv
   WINDOWS_SERVER_URL=http://生成PCのTailscale_IPまたはMagicDNS名:5000/generate
   ```

4. BLE中継を使う場合は、中継PCの `.env` に生成PCのベースURLを設定します。

   ```dotenv
   EXHIBITION_SERVER_URL=http://生成PCのTailscale_IPまたはMagicDNS名:5000
   ```

5. Piから `tailscale ping 生成PCのTailscale_IPまたはMagicDNS名` を実行し、疎通を確認します。続けて `http://生成PCのアドレス:5000/health` を開くか、HTTPクライアントで `{"status":"ok"}` が返ることを確認します。

Linux（Raspberry Pi OS）とWindowsの導入手順は、Tailscale公式ドキュメントの [Linux版](https://tailscale.com/docs/install/linux) と [Windows版](https://tailscale.com/docs/install/windows) を参照してください。Tailscale IP・MagicDNS名の確認には `tailscale ip` と `tailscale status` が使えます。[公式の接続確認手順](https://tailscale.com/docs/how-to/connect-to-devices) も参照してください。

### LANだけで運用する場合

Piと生成PCが常に同じ信頼できるLANにあるなら、Tailscaleを使わずに生成PCの固定LAN IPまたはホスト名を `WINDOWS_SERVER_URL` に設定しても動作します。会場ごとにIPが変わる場合は、Pi側の `.env` を更新してから起動します。

### 公開時・展示時の注意

- `WINDOWS_SERVER_URL`、`EXHIBITION_SERVER_URL`、各トークンの実値は `.env` だけに保存し、GitHubへは追加しません。
- `GENERATION_API_TOKEN` を設定すると、Piからの `/generate` 要求にBearerトークンが必要になります。Pi側の同名の値と一致させてください。
- `CONTROLLER_API_TOKEN` を設定すると、BLE中継からの展示操作にBearerトークンが必要になります。生成PCと中継PCで同じ値を設定してください。
- 生成サーバーはポート5000で全ネットワークインターフェースに待ち受けます。Tailscaleを導入しても、同一LANからの到達を自動で防ぐわけではありません。展示用PCでは、OSのファイアウォールでポート5000への接続元を信頼できる機器またはネットワークに制限してください。
- ルーターのポート開放は不要です。インターネットへ直接公開しないでください。

## 必須部品

| 区分 | 部品 | 数 | 用途 |
| --- | --- | ---: | --- |
| 制御 | Raspberry Pi 3A+（または互換のGPIO搭載Pi） | 1 | 撮影、センサー取得、画面表示、生成PCへの送信 |
| 制御 | microSDカード、Pi用電源、ネットワーク接続 | 各1 | Raspberry Pi OSの起動と通信 |
| 撮影 | Raspberry Pi Camera Module とCSIケーブル | 1 | 入力画像の撮影 |
| 表示 | SPI接続のST7789ディスプレイ（240×320） | 1 | プレビューと生成画像の表示 |
| 計測 | AHT20 | 1 | 温度・湿度の取得 |
| 計測 | BMP280 | 1 | 気圧の取得 |
| 計測 | MAX30102 | 1 | 脈拍の推定。医療用途ではありません |
| 計測 | ICS43434 I2S MEMSマイク | 1 | 周囲音の相対音量取得 |
| 操作 | タクトスイッチ | 2 | シャッター用、電源／画面復帰用 |
| フィードバック | LED、電流制限抵抗 | 各2 | 待機・完了状態の表示 |
| フィードバック | 振動モーター、NチャネルMOSFET | 各1 | 生成完了時の触覚フィードバック |
| 表示制御 | PチャネルMOSFET | 1 | ディスプレイのバックライト制御 |
| 配線 | ブレッドボードまたは基板、ジャンパ線、適切な電源配線 | 一式 | 回路の組み立て |
| 生成 | Windows等の生成PC | 1 | Stable Diffusion WebUIとControlNetの実行 |

MOSFET、振動モーター、ディスプレイの電源条件は、使用するモジュールの仕様に従ってください。PiのGPIOへモーターや高電流の負荷を直接つながないでください。

## Raspberry Piのピン割り当て

以下は公開したコードの既定値です。筐体や使用モジュールに合わせて変更する場合は、`src/raspberry_pi/camera_picam_hard.py` の先頭付近も変更してください。

| 機能 | BCM GPIO | 物理ピン | 備考 |
| --- | ---: | ---: | --- |
| シャッターボタン | 17 | 11 | 内部プルアップを使用 |
| 電源／画面復帰ボタン | 3 | 5 | 起動時の状態に注意 |
| 待機LED | 27 | 13 | 抵抗を介して接続 |
| 完了LED | 22 | 15 | 抵抗を介して接続 |
| 振動モーター制御 | 4 | 7 | NチャネルMOSFETのゲートへ |
| バックライト制御 | 26 | 37 | PチャネルMOSFETを介して制御 |
| ST7789 CS | 8 | 24 | SPIチップセレクト |
| ST7789 DC | 24 | 18 | データ／コマンド切替 |
| ST7789 RESET | 25 | 22 | リセット |
| ST7789 SCLK | 11 | 23 | PiのSPIクロック |
| ST7789 MOSI | 10 | 19 | PiのSPI送信 |

## ICS43434マイクの接続

`src/raspberry_pi/ics43434-overlay.dts` は、次のI2S接続を前提にしています。

| ICS43434 | Raspberry Pi |
| --- | --- |
| BCLK | GPIO18（物理ピン12） |
| LRCL | GPIO19（物理ピン35） |
| DOUT | GPIO20（物理ピン38） |
| SEL | GND（左チャンネル） |

オーバーレイのビルド・有効化はRaspberry Pi OSのバージョンに依存します。動作確認後、`.env` の `I2S_CAPTURE_DEVICE` でALSAデバイス名を指定してください。

## I2Cセンサー

AHT20、BMP280、MAX30102はI2Cバスを共有します。公開コードの既定値は `.env` の `SENSOR_I2C_BUS=3` です。使用するPiのI2C設定と配線に合わせてこの値を変更してください。各モジュールの電源電圧・I2C論理電圧は3.3V系として扱い、モジュールの仕様を確認して接続します。

## 任意の展示コントローラー

M5StickC Plus2とジョイスティックを使うと、展示画面の履歴操作ができます。配線とArduino IDEでの書き込み手順は [M5StickC Plus2の説明](../src/m5stick_controller/README.md) を参照してください。M5Stickを直接PCへBluetoothキーボードとして接続する構成では、BLE中継用PCは不要です。

## 生成PCに必要なソフトウェア

- Python 3.11以降を推奨
- AUTOMATIC1111 Stable Diffusion WebUI
- ControlNet拡張とCannyモデル
- `src/server/requirements.txt` に記載のPythonパッケージ
- 任意: OpenAI APIキー（センサー値を文章表現に変換する場合）

生成PC・Pi・BLE中継の設定値は、リポジトリ直下の [`.env.example`](../.env.example) に一覧があります。実値を入れた `.env` は公開リポジトリに追加しないでください。
