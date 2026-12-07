# Reconstructed Reality

身体・環境のセンサー値と撮影画像の輪郭を用い、Stable Diffusion / ControlNetで写真を再構成する展示作品です。Raspberry Piのカメラが撮影と計測を行い、生成PCが画像生成と展示画面の配信を担当します。

## 公開版に含めたもの

- 生成PC用のFlaskサーバー、展示画面、管理画面
- Raspberry Pi用のカメラ・センサー制御コード
- M5StickC Plus2用の展示コントローラー
- 任意で使えるWindows用BLE中継プログラム
- 展示スタッフ向けの体験案内

撮影画像、生成画像、プロンプトログ、センサー記録、実際のAPIキー、個人用メモは含めていません。

## 構成

```text
Raspberry Pi camera + sensors
        │  POST /generate
        ▼
Generation PC (Stable Diffusion WebUI + ControlNet)
        ├── /exhibition/  展示画面
        └── /control/     管理画面
```

`src/m5stick_controller` は展示画面のキーボード操作を行うコントローラーです。BLE中継を使う構成では `src/windows_ble_bridge` を使います。

## 必要なもの

- Raspberry Pi OSを動かすRaspberry Pi、カメラ、接続するセンサー類
- 生成用PC（Python 3.11以降を推奨）
- AUTOMATIC1111 Stable Diffusion WebUI とControlNet拡張
- ControlNet Cannyモデル
- 任意: M5StickC Plus2、ジョイスティック

部品表、コード既定のピン割り当て、ICS43434の接続は [必要な部品と機材](docs/hardware.md) を参照してください。

## セットアップ

### 1. 生成PC

`src/server` でPythonの仮想環境を作成し、依存関係を入れます。

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
```

リポジトリ直下の `.env.example` を `.env` に複製し、`OPENAI_API_KEY`、`SD_URL` などを設定します。PiとBLE中継用PCにも同じテンプレートから `.env` を作り、各マシンで必要な値だけを設定してください。`OPENAI_API_KEY` を空にすると、基本サーバーはルールベースのプロンプトへフォールバックします。生成PCで次を実行します。

```powershell
py win_flask_ai_interpreted.py
```

展示画面は `http://生成PCのアドレス:5000/exhibition/`、管理画面は `http://生成PCのアドレス:5000/control/` で開きます。Stable Diffusion WebUIとControlNet Cannyモデルは、事前に起動・読み込みを済ませてください。

### 2. Raspberry Pi

`src/raspberry_pi` をPiへコピーします。Picamera2はRaspberry Pi OSのパッケージとして導入した上で、Python依存関係を入れます。

```bash
sudo apt install -y python3-picamera2
python3 -m pip install -r requirements.txt
```

リポジトリ直下の `.env` に `WINDOWS_SERVER_URL` を設定してから、Pi側で実行します。

```bash
python3 camera_picam_hard.py
```

このスクリプトは実機のGPIO、ST7789ディスプレイ、AHT20、BMP280、MAX30102、ICS43434マイクを前提にしています。ピン割り当てとI2S設定は、実機の構成に合わせて `camera_picam_hard.py` を調整してください。

### 3. 展示コントローラー（任意）

M5StickC Plus2の配線・書き込み手順は [src/m5stick_controller/README.md](src/m5stick_controller/README.md) を参照してください。BLE中継を使う場合は、Windows PC上で `src/windows_ble_bridge` のREADMEに従って起動します。

## セキュリティとプライバシー

- `.env` とAPIキーは絶対にコミットしません。
- 会場で撮影・生成した画像、プロンプト、センサー値はデフォルトでGit管理から除外されます。
- 公開展示で撮影画像を保存する場合は、参加者への案内と保存期間を別途定めてください。

## ライセンス

このリポジトリ内で作者が作成したソースコードと文書は [MIT License](LICENSE) で提供します。Stable Diffusion、ControlNet、各ライブラリ、外部モデル、音源や画像素材にはそれぞれのライセンスが適用されます。
