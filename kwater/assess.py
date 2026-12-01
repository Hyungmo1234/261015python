"""Run a local vision-language model on site photos and write risk judgments.

Example:
  python assess.py --limit 5
  python assess.py
"""

import argparse
import base64
import json
import os
import time
import zipfile
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter

from risk_judge import load_laws, parse_model_json, to_record

# Set before torch is imported. This CPU has 4 physical cores.
os.environ.setdefault("OMP_NUM_THREADS", "4")
os.environ.setdefault("MKL_NUM_THREADS", "4")

Image.MAX_IMAGE_PIXELS = None

DEFAULT_ZIP = Path.home() / "Downloads" / "kwater-train.zip"
DEFAULT_LAWS = Path.home() / "Downloads" / "kwater-baseline.zip"
DEFAULT_MODEL = "Qwen/Qwen2.5-VL-3B-Instruct"
GGUF_DIR = Path(__file__).resolve().parent / "models" / "gguf"
DEFAULT_GGUF = GGUF_DIR / "Qwen2.5-VL-3B-Instruct-Q4_K_M.gguf"
DEFAULT_MMPROJ = GGUF_DIR / "mmproj-Qwen2.5-VL-3B-Instruct-Q8_0.gguf"
FLOOR_PROMPT = (
    "사진의 구도만 보고 JSON 하나만 출력한다. 위험 평가는 하지 않는다. "
    "설명은 한국어로만 쓴다. 일본어와 중국어는 쓰지 않는다. "
    "floor_visible는 바닥이나 지면이 프레임 안에 실제로 보일 때만 true다. "
    "하늘, 천장, 공중, 위쪽 설비만 보이면 false다. "
    "view는 down, level, up, mixed 중 하나다. "
    "보이지 않는 물체나 물을 있다고 말하지 마라. "
    "reason에는 이 사진에서 실제로 보이는 구도만 한국어 한 문장으로 쓴다. "
    '형식 {"floor_visible":true,"view":"level","reason":"..."}'
)
HAZARD_RULES = (
    "사진을 보고 JSON 하나만 출력한다. "
    "evidence, prevention, scene_evidence는 한국어로만 쓴다. 일본어와 중국어는 쓰지 않는다. "
    "사진에 없는 물, 전선, 케이블, 바늘을 만들지 마라. "
    "가느다란 선은 전선으로 단정하지 말고, 선이 또렷할 때만 전선이라고 하라. "
    "code는 fall_height, slip_trip, caught_in_machine, struck_by_lifting, electrical_energy, "
    "drowning_inundation, fire_explosion, confined_space, chemical_exposure, thermal_weather, other 중 하나다. "
    "likelihood는 1에서 5, severity는 1에서 4다. 확실히 보이는 위험만 최대 3개 고른다. "
    "키는 status, hazards, scene_evidence만 쓴다. "
    "위험이 없으면 status는 no_visible_hazard, hazards는 빈 배열이다. "
    "scene_evidence는 한국어 문장 하나다. 영어 단어 목록은 쓰지 마라. "
    "보이는 색과 형태만 말하고, 벽돌이나 나무처럼 재질을 추측하지 마라."
)


def list_images(archive, limit):
    names = [info.filename for info in archive.infolist() if info.filename.lower().endswith(".png")]
    names.sort()
    if limit:
        return names[:limit]
    return names


def load_model(model_id, max_side):
    import torch
    from transformers import AutoModelForImageTextToText, AutoProcessor

    torch.set_num_threads(4)
    try:
        torch.set_num_interop_threads(1)
    except RuntimeError:
        pass
    processor = AutoProcessor.from_pretrained(model_id, max_pixels=max_side * max_side)
    # 16GB RAM and no usable GPU. bfloat16 is the same size as float16, and on
    # this AVX-512 CPU float16 matmul is extremely slow while bfloat16 is not.
    model = AutoModelForImageTextToText.from_pretrained(
        model_id,
        dtype=torch.bfloat16,
        low_cpu_mem_usage=True,
    )
    model.eval()
    return processor, model


def shrink(image, max_side):
    image = image.convert("RGB")
    width, height = image.size
    scale = max_side / max(width, height)
    if scale < 1:
        image = image.resize((max(1, int(width * scale)), max(1, int(height * scale))), Image.Resampling.LANCZOS)
    return image


def measure_quality(image):
    gray = np.asarray(image.convert("L"), dtype=np.float32)
    center = gray[1:-1, 1:-1]
    lap = gray[:-2, 1:-1] + gray[2:, 1:-1] + gray[1:-1, :-2] + gray[1:-1, 2:] - 4 * center
    return {
        "sharpness": round(float(lap.var()), 1),
        "contrast": round(float(gray.std()), 1),
        "size": [image.size[0], image.size[1]],
    }


def prepare_image(image, max_side):
    """Upscale small photos and sharpen soft ones so a thin line can be told from a wire."""
    photo = image.convert("RGB")
    quality = measure_quality(photo)
    long_side = max(photo.size)
    soft = quality["sharpness"] < 120
    flat = quality["contrast"] < 35
    small = long_side < max_side
    quality["enhanced"] = soft or flat or small
    if small:
        photo = shrink_or_upscale(photo, max_side)
    else:
        photo = shrink(photo, max_side)
    if soft or flat or small:
        photo = ImageEnhance.Sharpness(photo).enhance(1.6)
        photo = photo.filter(ImageFilter.UnsharpMask(radius=1.4, percent=130, threshold=3))
        if flat:
            photo = ImageEnhance.Contrast(photo).enhance(1.2)
    quality["size_after"] = [photo.size[0], photo.size[1]]
    return photo, quality


def shrink_or_upscale(image, max_side):
    width, height = image.size
    scale = max_side / max(width, height)
    if abs(scale - 1) < 0.01:
        return image
    return image.resize((max(1, int(width * scale)), max(1, int(height * scale))), Image.Resampling.LANCZOS)


def hazard_prompt(floor):
    if floor.get("floor_visible") is False:
        scene = "사전 확인: 이 사진에는 바닥이 보이지 않는다. 바닥, 지면, 바닥에 놓인 케이블이라고 쓰지 마라. slip_trip은 고르지 마라."
    elif floor.get("floor_visible") is True:
        scene = "사전 확인: 바닥이 사진에 보인다. 바닥이라고 쓸 내용은 실제로 바닥에 있는 것만 적어라."
    else:
        scene = "사전 확인: 바닥이 보이는지 확신할 수 없다. 바닥이 분명할 때만 바닥이라고 하라."
    reason = floor.get("reason") or ""
    if reason:
        scene += f" 구도 메모: {reason}"
    return f"{HAZARD_RULES} {scene}"


def read_floor(text):
    try:
        parsed = parse_model_json(text)
    except (ValueError, json.JSONDecodeError):
        return {"floor_visible": None, "view": "unknown", "reason": "바닥 여부를 읽지 못했다."}
    visible = parsed.get("floor_visible")
    if isinstance(visible, str):
        visible = visible.strip().lower() in {"true", "yes", "1", "예"}
    view = str(parsed.get("view") or "unknown")
    if view not in {"down", "level", "up", "mixed"}:
        view = "unknown"
    reason = " ".join(str(parsed.get("reason") or "").split())[:240]
    return {
        "floor_visible": None if visible is None else bool(visible),
        "view": view,
        "reason": reason,
    }


def clean_scene(parsed):
    scene = parsed.get("scene_evidence")
    if isinstance(scene, list):
        scene = " ".join(str(item) for item in scene)
    scene = " ".join(str(scene or "").split())
    if not any("가" <= char <= "힣" for char in scene):
        scene = ""
    parsed = dict(parsed)
    parsed["scene_evidence"] = scene
    return parsed


def apply_floor_gate(parsed, floor):
    if floor.get("floor_visible") is not False:
        return parsed
    kept = []
    for hazard in parsed.get("hazards") or []:
        evidence = str(hazard.get("evidence") or "")
        if hazard.get("code") == "slip_trip" or "바닥" in evidence or "지면" in evidence:
            continue
        kept.append(hazard)
    parsed = dict(parsed)
    parsed["hazards"] = kept
    if not kept:
        parsed["status"] = "no_visible_hazard"
        parsed["scene_evidence"] = floor.get("reason") or "바닥에 해당하는 장면이 보이지 않는다."
    return parsed


def gguf_ready():
    return DEFAULT_GGUF.is_file() and DEFAULT_MMPROJ.is_file()


def load_gguf():
    from llama_cpp import Llama
    from llama_cpp.llama_chat_format import Qwen25VLChatHandler

    handler = Qwen25VLChatHandler(clip_model_path=str(DEFAULT_MMPROJ), verbose=False)
    return Llama(
        model_path=str(DEFAULT_GGUF),
        chat_handler=handler,
        n_ctx=2048,
        n_threads=4,
        n_threads_batch=4,
        n_gpu_layers=0,
        n_batch=512,
        verbose=False,
    )


def judge_gguf(llm, image, prompt, max_new_tokens):
    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=90)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    result = llm.create_chat_completion(
        messages=[{
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}},
                {"type": "text", "text": prompt},
            ],
        }],
        max_tokens=max_new_tokens,
        temperature=0,
    )
    return result["choices"][0]["message"]["content"]


def judge_image(processor, model, image, prompt, max_new_tokens):
    import torch

    messages = [{
        "role": "user",
        "content": [
            {"type": "image", "image": image},
            {"type": "text", "text": prompt},
        ],
    }]
    inputs = processor.apply_chat_template(
        messages,
        add_generation_prompt=True,
        tokenize=True,
        return_dict=True,
        return_tensors="pt",
    )
    with torch.inference_mode():
        generated = model.generate(
            **inputs,
            max_new_tokens=max_new_tokens,
            do_sample=False,
        )
    prompt_width = inputs["input_ids"].shape[-1]
    return processor.batch_decode(generated[:, prompt_width:], skip_special_tokens=True)[0]


def main():
    parser = argparse.ArgumentParser(description="Judge site photos with a local vision-language model.")
    parser.add_argument("--zip", type=Path, default=DEFAULT_ZIP)
    parser.add_argument("--laws", type=Path, default=DEFAULT_LAWS)
    parser.add_argument("--model", default=os.environ.get("KWATER_MODEL", DEFAULT_MODEL))
    parser.add_argument("--backend", choices=("transformers", "gguf"), default="transformers")
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "output" / "judgments.jsonl")
    parser.add_argument("--limit", type=int, default=0, help="0 means every photo in the zip")
    parser.add_argument("--max-side", type=int, default=768)
    parser.add_argument("--max-new-tokens", type=int, default=280)
    args = parser.parse_args()
    if not args.zip.is_file():
        raise SystemExit(f"zip not found: {args.zip}")

    os.environ.setdefault("HF_HOME", str(Path(__file__).resolve().parent / "models" / "hf"))
    laws = load_laws(args.laws)
    use_gguf = args.backend == "gguf"
    if use_gguf and not gguf_ready():
        raise SystemExit(f"gguf files missing in {GGUF_DIR}")
    print(f"laws {len(laws)}", flush=True)
    if use_gguf:
        print("model Qwen2.5-VL-3B-Instruct-Q4_K_M", flush=True)
        engine = load_gguf()
        model_name = DEFAULT_GGUF.name
    else:
        print(f"model {args.model}", flush=True)
        processor, model = load_model(args.model, args.max_side)
        engine = (processor, model)
        model_name = args.model
    args.out.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with zipfile.ZipFile(args.zip) as archive, args.out.open("w", encoding="utf-8") as handle:
        names = list_images(archive, args.limit)
        print(f"photos {len(names)}", flush=True)
        for index, name in enumerate(names, start=1):
            started = time.perf_counter()
            record = {"image": name, "model": model_name}
            try:
                with Image.open(BytesIO(archive.read(name))) as image:
                    photo, quality = prepare_image(image, args.max_side)
                record["quality"] = quality
                if use_gguf:
                    floor_raw = judge_gguf(engine, photo, FLOOR_PROMPT, 160)
                else:
                    floor_raw = judge_image(engine[0], engine[1], photo, FLOOR_PROMPT, 160)
                floor = read_floor(floor_raw)
                record["floor_check"] = floor
                prompt = hazard_prompt(floor)
                if use_gguf:
                    raw = judge_gguf(engine, photo, prompt, args.max_new_tokens)
                else:
                    raw = judge_image(engine[0], engine[1], photo, prompt, args.max_new_tokens)
                record["raw"] = raw
                parsed = clean_scene(apply_floor_gate(parse_model_json(raw), floor))
                record.update(to_record(name, parsed, laws))
                record["quality"] = quality
                record["floor_check"] = floor
            except Exception as error:
                record["error"] = f"{type(error).__name__}: {error}"
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            written += 1
            elapsed = time.perf_counter() - started
            floor = record.get("floor_check") or {}
            print(
                f"{index}/{len(names)} {name} {record.get('status', record.get('error'))} "
                f"floor={floor.get('floor_visible')} enhanced={record.get('quality', {}).get('enhanced')} {elapsed:.1f}s",
                flush=True,
            )
    print("wrote", args.out, "rows", written)


if __name__ == "__main__":
    main()
