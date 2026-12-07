"""実機用の実験サーバー: センサー値を写真表現へ解釈する。

既存の win_flask_ai.py は変更しない。このファイルは同じ /generate API
を提供する比較用サーバーであり、OpenAI に色・光・質感の描写を作らせる。
空間構造と物体の配置はCannyに任せ、センサー解釈の文章は自由記述にする。
"""

import base64
import io
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, Response, jsonify, request, send_from_directory
from PIL import Image, ImageFilter, ImageOps, UnidentifiedImageError

# 同じディレクトリで実行することを想定。画像検証、ControlNet呼び出し、
# リサイズなど、既存サーバーで検証済みの処理だけを再利用する。
import win_flask_ai as legacy


load_dotenv()

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024

OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-5.6-luna")
CONTROLLER_API_TOKEN = os.getenv("CONTROLLER_API_TOKEN", "")
HEART_RATE_BASELINE = float(os.getenv("HEART_RATE_BASELINE", "65"))
LOG_DIR = Path(os.getenv("PROMPT_LOG_DIR", "prompt_interpretation_logs"))
CAPTURE_ARCHIVE_DIR = Path(
    os.getenv(
        "CAPTURE_ARCHIVE_DIR",
        str(Path(__file__).resolve().parent / "capture_archive"),
    )
)

generation_lock = threading.Lock()
monitor_lock = threading.RLock()
MONITOR_DIR = Path(__file__).resolve().parent / "monitor_data_ai_interpreted"
EXHIBITION_DIR = Path(__file__).resolve().parent / "exhibition_display"
EXHIBITION_SEED_DIR = EXHIBITION_DIR / "seed_images"
EXHIBITION_SOUND_DIR = EXHIBITION_DIR / "sounds"
CONTROL_DIR = Path(__file__).resolve().parent / "control_console"
MONITOR_DIR.mkdir(exist_ok=True)
monitor_state = {
    "stage": "waiting",
    "message": "Raspberry Piからの撮影待ち",
    "updated_at": None,
    "last_seen_at": None,
    "sensors": None,
    "prompt": None,
    "interpretation": None,
    "controlnet": None,
    "duration_seconds": None,
    "error": None,
    "capture_id": None,
    "has_input_image": (MONITOR_DIR / "latest_input.jpg").exists(),
    "has_output_image": (MONITOR_DIR / "latest_output.jpg").exists(),
}
monitor_events = []
monitor_event_sequence = 0
controller_lock = threading.RLock()
controller_commands = []
controller_command_sequence = 0
CONTROLLER_ACTIONS = {"left", "right", "up", "down", "press", "back"}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)


# この固定層は、決め打ちプロンプトで得られた写真性を維持する。
FIXED_PROMPT_PARTS = [
    "a photograph constructed from environmental data",
    "ambiguous documentary image",
    "reality",
    "realistic photography",
    "35mm photograph",
    "restrained composition",
]

NEGATIVE_PROMPT = (
    "watermark, logo, illustration, anime, fantasy concept art, "
    "oversaturated colors, unrealistic proportions"
)

MAX_INTERPRETATION_CHARS = 240


def json_error(message, status_code, **extra):
    body = {"error": message}
    body.update(extra)
    return jsonify(body), status_code


def verify_controller_token():
    """トークンを設定した場合だけ、展示コントローラーの操作を認証する。"""
    if not CONTROLLER_API_TOKEN:
        return None
    if request.headers.get("Authorization") == f"Bearer {CONTROLLER_API_TOKEN}":
        return None
    return json_error("Unauthorized controller", 401)


def monitor_now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def update_monitor(**changes):
    global monitor_event_sequence
    with monitor_lock:
        monitor_state.update(changes)
        monitor_state["updated_at"] = monitor_now()
        if "stage" in changes or "message" in changes:
            monitor_event_sequence += 1
            monitor_events.append(
                {
                    "id": monitor_event_sequence,
                    "at": monitor_state["updated_at"],
                    "stage": monitor_state.get("stage"),
                    "message": monitor_state.get("message"),
                    "error": monitor_state.get("error"),
                    "capture_id": monitor_state.get("capture_id"),
                }
            )
            del monitor_events[:-120]


def monitor_error(message):
    update_monitor(stage="error", message="処理に失敗しました", error=message)


def save_monitor_image(image_b64, filename):
    """検証済みの画像を、GUI表示用に最新1件だけ保存する。"""
    raw = base64.b64decode(image_b64.split(",", 1)[-1], validate=True)
    (MONITOR_DIR / filename).write_bytes(raw)


def decode_image(image_b64):
    """検証済みBase64画像をPillowで扱えるRGB画像へ変換する。"""
    raw = base64.b64decode(image_b64.split(",", 1)[-1], validate=True)
    with Image.open(io.BytesIO(raw)) as source:
        source.load()
        return source.convert("RGB")


def write_capture_metadata(capture_dir, record):
    """撮影ごとのメタデータを、途中で壊れないように置き換えて保存する。"""
    path = capture_dir / "metadata.json"
    temporary_path = capture_dir / "metadata.tmp"
    temporary_path.write_text(
        json.dumps(record, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary_path.replace(path)


def normalize_sensors_for_recording(sensors_raw):
    """生成用の値に加え、展示・管理画面で必要な生の計測値も保持する。"""
    source = dict(sensors_raw)
    if "temp" not in source:
        source["temp"] = source.get("temperature", source.get("temperature_c"))
    if "humid" not in source:
        source["humid"] = source.get("humidity", source.get("humidity_percent"))
    if "sound" not in source and "sound_level" in source:
        sound_level = source["sound_level"]
        try:
            # Web側の0〜1値は、Pi側の0〜100スケールへそろえる。
            source["sound"] = float(sound_level) * 100.0
        except (TypeError, ValueError):
            pass

    sensors = legacy.normalize_sensors(source)
    if "pressure" in source or "pressure_hpa" in source:
        sensors["pressure"] = legacy.get_number(
            source,
            "pressure",
            default=legacy.get_number(
                source, "pressure_hpa", default=1013.25, minimum=800.0, maximum=1200.0
            ),
            minimum=800.0,
            maximum=1200.0,
        )
    if "sound_dbfs" in source:
        sensors["sound_dbfs"] = legacy.get_number(
            source, "sound_dbfs", default=-96.0, minimum=-96.0, maximum=0.0
        )
    return sensors


def archive_input_image(image_b64, sensors):
    """元画像と展示用の線画プレビューを、同じ撮影フォルダへ保存する。"""
    capture_id = (
        f"{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}"
        f"_{uuid.uuid4().hex[:8]}"
    )
    capture_dir = CAPTURE_ARCHIVE_DIR / capture_id
    capture_dir.mkdir(parents=True, exist_ok=False)

    image = decode_image(image_b64)
    image.save(capture_dir / "input.jpg", format="JPEG", quality=95)

    # ControlNetへ渡す画像と同じ構図から、展示で使える明瞭な線画を作る。
    edge = image.convert("L").filter(ImageFilter.FIND_EDGES)
    edge = ImageOps.autocontrast(edge)
    edge = edge.point(lambda value: 255 if value >= 72 else 0)
    edge.save(capture_dir / "edge.png", format="PNG")

    record = {
        "capture_id": capture_id,
        "captured_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "status": "received",
        "sensors": sensors,
        "files": {
            "input": "input.jpg",
            "edge": "edge.png",
        },
    }
    write_capture_metadata(capture_dir, record)
    return capture_dir, record


def archive_generated_image(capture_dir, record, generated_image_b64, **details):
    """生成直後の高解像度画像と生成条件を、入力画像と対応づけて保存する。"""
    image = decode_image(generated_image_b64)
    image.save(capture_dir / "generated.jpg", format="JPEG", quality=95)
    record.update(details)
    record["status"] = "completed"
    record["completed_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    record["files"]["generated"] = "generated.jpg"
    write_capture_metadata(capture_dir, record)


MONITOR_PAGE = """<!doctype html><html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>AI Interpretation Monitor</title><style>
:root{color-scheme:dark;--bg:#10151a;--panel:#182129;--line:#2a3945;--text:#ecf3f7;--muted:#9badb9;--ok:#4dd58b;--bad:#ff7272;--accent:#6fb6ff}*{box-sizing:border-box}body{margin:0;background:radial-gradient(circle at 15% 0,#263b50 0,transparent 32rem),var(--bg);color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}main{max-width:1200px;margin:auto;padding:28px 20px 48px}header{display:flex;justify-content:space-between;gap:16px;align-items:start;margin-bottom:18px}h1{font-size:22px;margin:0 0 6px}h2{font-size:14px;margin:0 0 14px;color:var(--muted);font-weight:500}.updated,.label{color:var(--muted);font-size:12px}.status,.card{background:var(--panel);border:1px solid var(--line);border-radius:14px}.status{display:flex;align-items:center;gap:12px;padding:18px;margin-bottom:16px}.dot{width:13px;height:13px;border-radius:50%;background:#f5bc55;box-shadow:0 0 14px currentColor;color:#f5bc55}.status.ok .dot{background:var(--ok);color:var(--ok)}.status.error .dot{background:var(--bad);color:var(--bad)}.status strong{font-size:17px}.status span{margin-left:auto;color:var(--muted);font-size:13px;text-align:right}.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-bottom:16px}.card{padding:15px}.value{font-size:25px;margin-top:7px;font-variant-numeric:tabular-nums}.unit{font-size:13px;color:var(--muted)}.progress-panel{margin-bottom:16px;padding:16px;background:#11181c;border:1px solid #40515a;border-radius:4px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}.progress-title{display:flex;gap:12px;align-items:baseline;color:#35d79b;font-weight:700}.progress-title strong{color:var(--text)}.progress-title span:last-child{margin-left:auto;color:var(--muted)}.stage-line{display:flex;gap:16px;flex-wrap:wrap;margin:10px 0 8px}.step{white-space:nowrap;color:var(--muted);font-size:13px}.step.active{color:#35d79b;font-weight:700}.progress-track{height:22px;background:repeating-linear-gradient(135deg,#1b272c 0 2px,transparent 2px 5px);overflow:hidden}.progress-fill{height:100%;width:0;background:repeating-linear-gradient(90deg,#35d79b 0 12px,#22ad7b 12px 13px);transition:width .35s ease}.progress-panel.error .progress-fill{background:repeating-linear-gradient(90deg,var(--bad) 0 12px,#b34e4e 12px 13px)}.details{display:grid;grid-template-columns:1fr 1fr;gap:16px}.images{display:grid;grid-template-columns:1fr 1fr;gap:12px}figure{margin:0}figcaption{font-size:12px;color:var(--muted);margin-bottom:7px}img,.empty{width:100%;aspect-ratio:1;object-fit:cover;background:#0b0f12;border-radius:9px;border:1px solid var(--line)}.empty{display:grid;place-items:center;border-style:dashed;color:var(--muted);font-size:13px}dl{margin:0}dt{font-size:12px;color:var(--muted);margin-top:12px}dd{margin:4px 0 0;word-break:break-word;line-height:1.5;font-size:14px}.error{color:var(--bad)}@media(max-width:760px){main{padding:20px 14px}header{display:block}.updated{margin-top:8px}.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.details{grid-template-columns:1fr}.status{flex-wrap:wrap}.status span{margin-left:0}}
</style></head><body><main><header><div><h1>Reconstructed Reality</h1><h2>AI Interpretation モニター</h2></div><div class="updated" id="updated">読み込み中…</div></header><section class="status" id="status"><div class="dot"></div><div><strong id="status-title">状態を確認中</strong><div class="label" id="message"></div></div><span id="seen"></span></section><section class="grid"><div class="card"><div class="label">温度</div><div class="value" id="temp">— <span class="unit">°C</span></div></div><div class="card"><div class="label">湿度</div><div class="value" id="humid">— <span class="unit">%</span></div></div><div class="card"><div class="label">気圧</div><div class="value" id="pressure">— <span class="unit">hPa</span></div></div><div class="card"><div class="label">心拍</div><div class="value" id="bpm">— <span class="unit">BPM</span></div></div><div class="card"><div class="label">音量</div><div class="value" id="sound">— <span class="unit">%</span></div></div><div class="card"><div class="label">音圧</div><div class="value" id="dbfs">— <span class="unit">dBFS</span></div></div><div class="card"><div class="label">生成時間</div><div class="value" id="duration">— <span class="unit">秒</span></div></div><div class="card"><div class="label">ControlNet</div><div class="value" id="control">—</div></div></section><section class="progress-panel" id="progress-panel"><div class="progress-title"><span>処理状態</span><strong id="progress-label">撮影待機中</strong><span id="progress-percent">0%</span></div><div class="stage-line" id="flow"></div><div class="progress-track" role="progressbar" aria-label="処理進捗" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><div class="progress-fill" id="progress-fill"></div></div></section><section class="details"><section class="card"><h2>最新の画像</h2><div class="images"><figure><figcaption>Piで撮影した画像</figcaption><div class="empty" id="input-empty">まだありません</div><img id="input" hidden alt="Piで撮影した最新画像"></figure><figure><figcaption>生成結果</figcaption><div class="empty" id="output-empty">まだありません</div><img id="output" hidden alt="最新の生成画像"></figure></div></section><section class="card"><h2>AIによる解釈・生成情報</h2><dl><dt>生成プロンプト</dt><dd id="prompt">—</dd><dt>写真表現の解釈</dt><dd id="interpretation">—</dd><dt>最終エラー</dt><dd class="error" id="error">なし</dd></dl></section></section></main><script>
const labels={waiting:'撮影待機中',capturing:'撮影・センサー取得中',sending:'Windowsへ送信中',received:'要求を受信',interpreting:'AIがセンサー値を解釈中',generating:'Stable Diffusionで生成中',displaying:'Piで表示中',completed:'完了',error:'エラー'},order=['waiting','capturing','sending','received','interpreting','generating','displaying','completed'],$=id=>document.getElementById(id),num=(v,d=1)=>v==null?'—':Number(v).toFixed(d);function setImage(id,empty,present,url){$(id).hidden=!present;$(empty).hidden=present;if(present)$(id).src=url+'?v='+Date.now()}function render(s){const x=s.sensors||{},stage=s.stage||'waiting';$('status').className='status '+(stage==='completed'?'ok':stage==='error'?'error':'');$('status-title').textContent=labels[stage]||stage;$('message').textContent=s.message||'';$('updated').textContent=s.updated_at?'最終更新 '+new Date(s.updated_at).toLocaleString('ja-JP'):'まだ通信がありません';$('seen').textContent=s.last_seen_at?'Pi 最終通信 '+new Date(s.last_seen_at).toLocaleTimeString('ja-JP'):'';[['temp','temp',1],['humid','humid',1],['pressure','pressure',1],['bpm','bpm',0],['sound','sound',1],['dbfs','sound_dbfs',1]].forEach(([id,key,d])=>$(id).firstChild.textContent=num(x[key],d)+' ');$('duration').firstChild.textContent=num(s.duration_seconds,1)+' ';$('control').textContent=s.controlnet?'強度 '+s.controlnet.weight:'—';$('prompt').textContent=s.prompt||'—';$('interpretation').textContent=s.interpretation?Object.values(s.interpretation).filter(v=>typeof v==='string').join(' '):'—';$('error').textContent=s.error||'なし';const index=order.indexOf(stage),percent=stage==='error'?0:Math.max(0,Math.round(index/(order.length-1)*100));$('progress-panel').classList.toggle('error',stage==='error');$('progress-label').textContent=labels[stage]||stage;$('progress-percent').textContent=stage==='error'?'エラー':percent+'%';$('progress-fill').style.width=percent+'%';$('progress-fill').parentElement.setAttribute('aria-valuenow',percent);$('flow').innerHTML=order.map(v=>`<span class="step ${v===stage?'active':''}">${v===stage?'['+labels[v]+']':labels[v]}</span>`).join('');setImage('input','input-empty',s.has_input_image,'/monitor/images/latest_input.jpg');setImage('output','output-empty',s.has_output_image,'/monitor/images/latest_output.jpg')}async function refresh(){try{render(await(await fetch('/monitor/api',{cache:'no-store'})).json())}catch(e){$('status-title').textContent='監視情報を取得できません'}}refresh();setInterval(refresh,2000);
</script></body></html>"""


def classify_sensor_levels(sensors):
    """生の値を、作品のための小さな解釈段階へ変換する。"""
    temp = sensors["temp"]
    humidity = sensors["humid"]
    sound = sensors["sound"]
    heart_delta = sensors["bpm"] - HEART_RATE_BASELINE

    return {
        "temperature": "cool" if temp < 15 else "warm" if temp > 28 else "neutral",
        "humidity": "clear" if humidity < 35 else "diffuse" if humidity > 70 else "moderate",
        "sound": "matte" if sound < 25 else "hard" if sound > 70 else "latent",
        "heart_rate": (
            "low" if heart_delta < -12
            else "heightened" if heart_delta > 12
            else "moderate"
        ),
        "heart_rate_delta": round(heart_delta, 1),
    }


def deterministic_interpretation(levels):
    """API未設定・失敗時の基準となる短い解釈文。"""
    color = {
        "cool": "A cool cyan cast settles over the scene.",
        "neutral": "A restrained, balanced color atmosphere.",
        "warm": "A warm amber-yellow cast with earthy color separation.",
    }[levels["temperature"]]
    light = {
        "clear": "Light remains clear, with distinct spatial depth.",
        "moderate": "Moderate atmospheric depth and balanced reflections.",
        "diffuse": "Light diffuses softly and reflections spread broadly.",
    }[levels["humidity"]]
    texture = {
        "matte": "Surfaces feel dry and matte, with subdued photographic grain.",
        "latent": "A quiet surface character with fine photographic grain.",
        "hard": "Surfaces feel harder and reflective, with visible photographic grain.",
    }[levels["sound"]]
    return {
        "color": color,
        "light": light,
        "texture": texture,
        "heart_rate_interpretation": (
            "A subtly heightened visual tension."
            if levels["heart_rate"] == "heightened"
            else "A restrained visual tension."
            if levels["heart_rate"] == "low"
            else "A balanced visual tension."
        ),
        "source": "rule_based_fallback",
    }


def validate_interpretation(candidate, fallback):
    """自由記述を許しつつ、型と長さを確認する。"""
    if not isinstance(candidate, dict):
        return fallback

    result = {}
    for field in ("color", "light", "texture", "heart_rate_interpretation"):
        value = candidate.get(field)
        if not isinstance(value, str):
            value = fallback[field]
        value = " ".join(value.split())[:MAX_INTERPRETATION_CHARS]
        result[field] = value or fallback[field]
    result["source"] = "openai"
    return result


def interpret_with_openai(sensors, levels):
    """場面と構造を固定し、写真の表面表現を自然文で解釈させる。"""
    fallback = deterministic_interpretation(levels)
    if not legacy.openai_client:
        return fallback

    system_prompt = """You interpret environmental and bodily sensor readings as the photographic rendering of a real camera.

The input image and Canny ControlNet already determine the scene: its objects, positions, layout, and spatial structure. Preserve those. Never add or remove objects, people, places, or events. Do not replace the scene with a different place or story. You may describe changes to the appearance of existing surfaces and to the atmosphere of the image.

Write original, concise English image-prompt fragments for these four fields:
- color: palette, color cast, hue relationships, saturation, or color separation
- light: how existing light appears, including its softness, spread, contrast, and reflections
- texture: how existing surfaces and the photograph itself feel; their apparent materials may shift substantially, while the objects and their arrangement remain the same
- heart_rate_interpretation: translate the relative heart-rate reading into a visual quality, without claiming an emotion or health condition

Use the actual sensor values and their coarse levels as inspiration, not as a fixed lookup table. Combine influences when they make sense, and vary the specific visual language. Changes may be noticeable and need not be limited to gentle color correction. Keep all fields photographically coherent with one another. Avoid generic style labels such as cinematic, fantasy, surreal, or masterpiece.

Return one JSON object with exactly these string fields: color, light, texture, heart_rate_interpretation. Each field should be one short sentence or phrase. Do not include explanations or mention sensor numbers."""

    user_prompt = json.dumps(
        {
            "sensor_values": sensors,
            "preclassified_levels": levels,
            "personal_heart_rate_baseline": HEART_RATE_BASELINE,
        },
        ensure_ascii=False,
    )

    try:
        response = legacy.openai_client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            max_completion_tokens=320,
        )
        content = response.choices[0].message.content
        candidate = json.loads(content) if content else None
        return validate_interpretation(candidate, fallback)
    except Exception as error:
        logging.warning("OpenAI interpretation failed; using rules: %s", error)
        return fallback


def build_prompt(interpretation):
    """固定の写真表現に、LLMが書いた可変描写を加える。"""
    variable_parts = [
        interpretation[field]
        for field in ("color", "light", "texture", "heart_rate_interpretation")
    ]
    return ", ".join(FIXED_PROMPT_PARTS + variable_parts)


def create_sd_payload(image_b64, prompt, sensors, seed):
    """既存のControlNet設定を引き継ぎ、検証用seedだけ明示できるようにする。"""
    payload = legacy.create_sd_payload(image_b64, prompt, sensors)
    payload["negative_prompt"] = NEGATIVE_PROMPT
    payload["seed"] = seed
    return payload


def parse_seed(value):
    if value is None:
        return -1
    if isinstance(value, bool):
        raise ValueError("'seed' must be an integer")
    try:
        seed = int(value)
    except (TypeError, ValueError) as error:
        raise ValueError("'seed' must be an integer") from error
    if seed < -1 or seed > 4_294_967_295:
        raise ValueError("'seed' must be -1 or a 32-bit unsigned integer")
    return seed


def write_generation_log(record):
    """画像本体を複製せず、再現に必要な入力と解釈だけをJSONで残す。"""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        filename = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        path = LOG_DIR / f"{filename}-{uuid.uuid4().hex[:8]}.json"
        temporary_path = path.with_suffix(".tmp")
        temporary_path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary_path.replace(path)
        return str(path)
    except OSError as error:
        logging.warning("Could not write prompt log: %s", error)
        return None


@app.errorhandler(413)
def payload_too_large(_error):
    return json_error("Request body is too large", 413)


@app.route("/health", methods=["GET"])
def health():
    return jsonify(
        {
            "status": "ok",
            "mode": "freeform_surface_interpretation",
            "heart_rate_baseline": HEART_RATE_BASELINE,
            "openai_available": legacy.openai_client is not None,
        }
    )


@app.route("/monitor", methods=["GET"])
def monitor_page():
    return Response(MONITOR_PAGE, mimetype="text/html")


@app.route("/monitor/api", methods=["GET"])
def monitor_api():
    with monitor_lock:
        return jsonify(dict(monitor_state))


@app.route("/control", methods=["GET"])
@app.route("/control/", methods=["GET"])
def control_page():
    """展示管理PCから開く、端末風の運用コンソール。"""
    return send_from_directory(CONTROL_DIR, "index.html", max_age=0)


@app.route("/control/<path:filename>", methods=["GET"])
def control_static(filename):
    if filename not in {"style.css", "app.js"}:
        return json_error("Unknown control asset", 404)
    return send_from_directory(CONTROL_DIR, filename, max_age=0)


@app.route("/control/api/events", methods=["GET"])
def control_events():
    with monitor_lock:
        return jsonify({"events": list(reversed(monitor_events))})


@app.route("/control/input", methods=["POST"])
def control_input():
    """展示管理PCのBLE中継から、閲覧操作を受け取る。"""
    auth_error = verify_controller_token()
    if auth_error:
        return auth_error

    data = request.get_json(silent=True)
    action = data.get("action") if isinstance(data, dict) else None
    if action not in CONTROLLER_ACTIONS:
        return json_error("Unknown controller action", 400)

    global controller_command_sequence
    with controller_lock:
        controller_command_sequence += 1
        command = {
            "id": controller_command_sequence,
            "action": action,
            "at": monitor_now(),
        }
        controller_commands.append(command)
        del controller_commands[:-120]
    return jsonify({"status": "ok", "command": command})


@app.route("/control/api/commands", methods=["GET"])
def control_commands_api():
    """展示画面が未処理のコントローラー操作を取得する。"""
    try:
        after = int(request.args.get("after", "0"))
    except ValueError:
        after = 0
    with controller_lock:
        commands = [command for command in controller_commands if command["id"] > after]
    return jsonify({"commands": commands})


@app.route("/monitor/images/<path:filename>", methods=["GET"])
def monitor_image(filename):
    if filename not in {"latest_input.jpg", "latest_output.jpg"}:
        return json_error("Unknown monitor image", 404)
    return send_from_directory(MONITOR_DIR, filename, max_age=0)


@app.route("/exhibition", methods=["GET"])
@app.route("/exhibition/", methods=["GET"])
def exhibition_page():
    """50インチ4Kモニターに表示する展示画面。"""
    return send_from_directory(EXHIBITION_DIR, "index.html", max_age=0)


@app.route("/exhibition/<path:filename>", methods=["GET"])
def exhibition_static(filename):
    if filename not in {"style.css", "app.js"}:
        return json_error("Unknown exhibition asset", 404)
    return send_from_directory(EXHIBITION_DIR, filename, max_age=0)


@app.route("/exhibition/sounds/<path:filename>", methods=["GET"])
def exhibition_sound(filename):
    if filename != "generation-complete.wav":
        return json_error("Unknown exhibition sound", 404)
    return send_from_directory(EXHIBITION_SOUND_DIR, filename, max_age=0)


def exhibition_capture(capture_dir):
    """画面表示に必要な最小限の撮影情報へ整形する。"""
    metadata_path = capture_dir / "metadata.json"
    try:
        record = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None

    capture_id = record.get("capture_id")
    files = record.get("files")
    if not isinstance(capture_id, str) or not isinstance(files, dict):
        return None
    edge_filename = files.get("edge")
    generated_filename = files.get("generated")
    if not isinstance(edge_filename, str) or not (
        capture_dir / edge_filename
    ).is_file():
        return None

    result = {
        "capture_id": capture_id,
        "captured_at": record.get("captured_at"),
        "completed_at": record.get("completed_at"),
        "status": record.get("status"),
        "sensors": record.get("sensors", {}),
        "prompt": record.get("prompt"),
        "edge_url": f"/exhibition/captures/{capture_id}/edge.png",
    }
    if isinstance(generated_filename, str) and (
        capture_dir / generated_filename
    ).is_file():
        result["image_url"] = (
            f"/exhibition/captures/{capture_id}/generated.jpg"
        )
    return result


def exhibition_seed_image(image_path):
    """初期表示用に手動で置いた画像を、通常の履歴と同じ形式で扱う。"""
    capture_id = f"seed-{image_path.stem}"
    sidecar_path = image_path.with_suffix(".json")
    sidecar = {}
    if sidecar_path.is_file():
        try:
            sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logging.warning("Could not read exhibition seed metadata: %s", sidecar_path)
    if not isinstance(sidecar, dict):
        sidecar = {}

    captured_at = datetime.fromtimestamp(
        image_path.stat().st_mtime
    ).astimezone().isoformat(timespec="seconds")
    return {
        "capture_id": capture_id,
        "captured_at": sidecar.get("captured_at", captured_at),
        "status": "seed",
        "sensors": sidecar.get("sensors", {}),
        "prompt": sidecar.get("prompt", ""),
        "image_url": f"/exhibition/seeds/{image_path.name}",
        "edge_url": f"/exhibition/seeds/{image_path.name}",
    }


@app.route("/exhibition/api/history", methods=["GET"])
def exhibition_history():
    """保存済みの画像を新しい順で返す。待機画面の初期表示にも使う。"""
    captures = []
    seed_captures = []
    if CAPTURE_ARCHIVE_DIR.is_dir():
        for capture_dir in CAPTURE_ARCHIVE_DIR.iterdir():
            if not capture_dir.is_dir():
                continue
            capture = exhibition_capture(capture_dir)
            if capture:
                captures.append(capture)

    if EXHIBITION_SEED_DIR.is_dir():
        for image_path in EXHIBITION_SEED_DIR.iterdir():
            if image_path.is_file() and image_path.suffix.lower() in {
                ".jpg", ".jpeg", ".png", ".webp",
            }:
                seed_captures.append(exhibition_seed_image(image_path))

    captures.sort(key=lambda item: item.get("captured_at") or "", reverse=True)
    seed_captures.sort(
        key=lambda item: item.get("captured_at") or "", reverse=True
    )
    try:
        limit = int(request.args.get("limit", "18"))
    except ValueError:
        limit = 18
    limit = max(1, min(limit, 120))
    # 初期表示用画像は待機時のためのもの。実際の新規撮影を常に先に返す。
    return jsonify({"captures": (captures + seed_captures)[:limit]})


@app.route("/exhibition/seeds/<path:filename>", methods=["GET"])
def exhibition_seed_file(filename):
    if Path(filename).suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
        return json_error("Unknown seed image", 404)
    return send_from_directory(EXHIBITION_SEED_DIR, filename, max_age=0)


@app.route("/exhibition/captures/<capture_id>/<filename>", methods=["GET"])
def exhibition_capture_file(capture_id, filename):
    """展示に必要な3種類の画像だけを撮影アーカイブから公開する。"""
    if filename not in {"input.jpg", "edge.png", "generated.jpg"}:
        return json_error("Unknown capture image", 404)

    capture_dir = CAPTURE_ARCHIVE_DIR / capture_id
    capture = exhibition_capture(capture_dir)
    if capture is None or capture.get("capture_id") != capture_id:
        return json_error("Capture not found", 404)
    return send_from_directory(capture_dir, filename, max_age=0)


@app.route("/monitor/event", methods=["POST"])
def monitor_event():
    """Piから撮影前後の進捗を受け取る。"""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return json_error("Request body must be a JSON object", 400)

    stage = data.get("stage")
    if not isinstance(stage, str) or not stage:
        return json_error("'stage' must be a non-empty string", 400)

    changes = {
        "stage": stage,
        "message": str(data.get("message", ""))[:300],
        "last_seen_at": monitor_now(),
    }
    if isinstance(data.get("sensors"), dict):
        changes["sensors"] = data["sensors"]
    if stage == "error":
        changes["error"] = str(data.get("error") or data.get("message") or "Pi側でエラー")[:500]
    else:
        changes["error"] = None
    update_monitor(**changes)
    return jsonify({"status": "ok"})


@app.route("/generate", methods=["POST"])
def process_image():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        monitor_error("Piからのリクエスト形式が不正です")
        return json_error("Request body must be a JSON object", 400)

    sensors_raw = data.get("sensors")
    if not isinstance(sensors_raw, dict):
        monitor_error("Piからのセンサー値が不正です")
        return json_error("'sensors' must be a JSON object", 400)

    try:
        sensors = normalize_sensors_for_recording(sensors_raw)
        image_b64 = legacy.validate_input_image(data.get("image"))
        seed = parse_seed(data.get("seed"))
    except ValueError as error:
        monitor_error(str(error))
        return json_error(str(error), 400)

    capture_dir = None
    capture_record = None
    try:
        capture_dir, capture_record = archive_input_image(image_b64, sensors)
        logging.info("Archived input image and edge preview: %s", capture_dir)
    except (OSError, ValueError, UnidentifiedImageError):
        # 保存先の容量不足などがあっても、撮影体験そのものは止めない。
        logging.exception("Could not archive input image and edge preview")

    try:
        save_monitor_image(image_b64, "latest_input.jpg")
        has_input_image = True
    except OSError:
        logging.exception("Could not save monitor input image")
        has_input_image = False

    update_monitor(
        stage="received",
        message="Piから画像とセンサー値を受信しました",
        last_seen_at=monitor_now(),
        sensors=sensors,
        error=None,
        has_input_image=has_input_image,
        capture_id=capture_record["capture_id"] if capture_record else None,
    )

    if not generation_lock.acquire(blocking=False):
        monitor_error("別の生成処理が進行中です")
        return json_error("Generation is already in progress", 429, retry_after_seconds=5)

    try:
        started_at = time.monotonic()
        levels = classify_sensor_levels(sensors)
        update_monitor(
            stage="interpreting",
            message="OpenAIがセンサー値を写真表現へ解釈しています",
            duration_seconds=None,
            error=None,
        )
        interpretation = interpret_with_openai(sensors, levels)
        prompt = build_prompt(interpretation)
        payload = create_sd_payload(image_b64, prompt, sensors, seed)

        logging.info("Sensors: %s", sensors)
        logging.info("Interpretation: %s", interpretation)
        logging.info("Final prompt: %s", prompt)
        update_monitor(
            stage="generating",
            message="Stable Diffusionで画像を生成しています",
            prompt=prompt,
            interpretation=interpretation,
            controlnet=legacy.calculate_controlnet_settings(sensors),
        )

        generated_image_b64, generation_info = legacy.request_stable_diffusion(payload)
        output_b64 = legacy.prepare_output_image(generated_image_b64)

        if capture_dir is not None and capture_record is not None:
            try:
                archive_generated_image(
                    capture_dir,
                    capture_record,
                    generated_image_b64,
                    sensor_levels=levels,
                    interpretation=interpretation,
                    prompt=prompt,
                    negative_prompt=NEGATIVE_PROMPT,
                    requested_seed=seed,
                    generation_info=generation_info,
                )
            except (OSError, ValueError, TypeError, UnidentifiedImageError):
                logging.exception("Could not archive generated image")

        try:
            save_monitor_image(output_b64, "latest_output.jpg")
            has_output_image = True
        except OSError:
            logging.exception("Could not save monitor output image")
            has_output_image = False

        log_path = write_generation_log(
            {
                "created_at": datetime.now(timezone.utc).isoformat(),
                "sensors": sensors,
                "sensor_levels": levels,
                "interpretation": interpretation,
                "prompt": prompt,
                "negative_prompt": NEGATIVE_PROMPT,
                "requested_seed": seed,
                "generation_info": generation_info,
            }
        )

        update_monitor(
            stage="completed",
            message="生成が完了し、Piへ画像を返送しました",
            duration_seconds=round(time.monotonic() - started_at, 1),
            has_output_image=has_output_image,
        )

        return jsonify(
            {
                "image": output_b64,
                "prompt": prompt,
                "sensors": sensors,
                "sensor_levels": levels,
                "interpretation": interpretation,
                "controlnet": legacy.calculate_controlnet_settings(sensors),
                "generation_info": generation_info,
                "prompt_log": log_path,
                "capture_id": capture_record["capture_id"] if capture_record else None,
            }
        )
    except Exception as error:
        # 実機ではサーバー側の標準出力にスタックトレースを残す。
        logging.exception("Generation failed")
        if capture_dir is not None and capture_record is not None:
            try:
                capture_record.update(
                    status="failed",
                    error=str(error) or "Generation failed",
                )
                write_capture_metadata(capture_dir, capture_record)
            except OSError:
                logging.exception("Could not update failed capture metadata")
        monitor_error(str(error) or "Generation failed")
        return json_error(str(error) or "Generation failed", 502)
    finally:
        generation_lock.release()


if __name__ == "__main__":
    from waitress import serve

    port = int(os.getenv("INTERPRETED_FLASK_PORT", "5000"))
    threads = int(os.getenv("WAITRESS_THREADS", "6"))
    logging.info("Starting interpreted server on http://0.0.0.0:%s", port)
    serve(
        app,
        host="0.0.0.0",
        port=port,
        threads=threads,
        max_request_body_size=8 * 1024 * 1024,
    )
