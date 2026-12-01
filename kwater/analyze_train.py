"""Read kwater-train.zip in place and write label and image facts.

The archive is opened read-only. Nothing is extracted to disk.
"""

import argparse
import json
import statistics
import zipfile
from collections import Counter
from io import BytesIO
from pathlib import Path

from PIL import Image

Image.MAX_IMAGE_PIXELS = None

DEFAULT_ZIP = Path.home() / "Downloads" / "kwater-train.zip"
TEXT_FIELDS = ("evidence", "prevention")
HAZARD_FIELDS = ("evidence", "prevention", "risk_level", "references")


def length_stats(values):
    if not values:
        return {"n": 0, "min": None, "max": None, "mean": None, "median": None}
    return {
        "n": len(values),
        "min": min(values),
        "max": max(values),
        "mean": round(statistics.fmean(values), 2),
        "median": statistics.median(values),
    }


def presence(count_present, count_missing, count_empty):
    return {
        "present": count_present,
        "missing": count_missing,
        "empty": count_empty,
    }


def load_labels(archive):
    names = [name for name in archive.namelist() if Path(name).name == "train.jsonl" and not name.endswith("/")]
    if len(names) != 1:
        raise SystemExit(f"expected one train.jsonl, found {names}")
    raw = archive.read(names[0])
    rows = []
    errors = []
    for line_no, line in enumerate(raw.decode("utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as error:
            errors.append({"line": line_no, "error": str(error)})
    return names[0], rows, errors


def hazard_items(row):
    target = row.get("target")
    if not isinstance(target, dict):
        return []
    hazards = target.get("hazards")
    if isinstance(hazards, dict):
        return list(hazards.items())
    if isinstance(hazards, list):
        items = []
        for index, item in enumerate(hazards):
            code = item.get("code") if isinstance(item, dict) else None
            items.append((code if code else f"[{index}]", item))
        return items
    return []


def field_report(rows):
    code_counts = Counter()
    per_image = Counter()
    text_lengths = {name: [] for name in TEXT_FIELDS}
    text_presence = {name: Counter() for name in TEXT_FIELDS}
    risk_presence = Counter()
    risk_key_counts = Counter()
    risk_json_lengths = []
    ref_presence = Counter()
    ref_counts = []
    ref_kinds = Counter()
    ref_id_lengths = []
    hazard_objects = 0

    for row in rows:
        items = hazard_items(row)
        per_image[len(items)] += 1
        for code, item in items:
            hazard_objects += 1
            code_counts[str(code)] += 1
            if not isinstance(item, dict):
                for name in TEXT_FIELDS:
                    text_presence[name]["missing"] += 1
                risk_presence["missing"] += 1
                ref_presence["missing"] += 1
                continue
            for name in TEXT_FIELDS:
                value = item.get(name) if name in item else None
                if name not in item or value is None:
                    text_presence[name]["missing"] += 1
                elif isinstance(value, str) and value.strip() == "":
                    text_presence[name]["empty"] += 1
                    text_lengths[name].append(0)
                elif isinstance(value, str):
                    text_presence[name]["present"] += 1
                    text_lengths[name].append(len(value))
                else:
                    text_presence[name]["present_not_string"] += 1
            if "risk_level" not in item or item.get("risk_level") is None:
                risk_presence["missing"] += 1
            else:
                risk = item["risk_level"]
                if risk == {} or risk == "" or risk == []:
                    risk_presence["empty"] += 1
                else:
                    risk_presence["present"] += 1
                if isinstance(risk, dict):
                    risk_key_counts[tuple(sorted(risk.keys()))] += 1
                risk_json_lengths.append(len(json.dumps(risk, ensure_ascii=False, sort_keys=True)))
            if "references" not in item or item.get("references") is None:
                ref_presence["missing"] += 1
            else:
                refs = item["references"]
                if refs == [] or refs == "":
                    ref_presence["empty"] += 1
                    ref_counts.append(0)
                elif isinstance(refs, list):
                    ref_presence["present"] += 1
                    ref_counts.append(len(refs))
                    for ref in refs:
                        if isinstance(ref, dict):
                            ref_kinds[str(ref.get("kind"))] += 1
                            if isinstance(ref.get("id"), str):
                                ref_id_lengths.append(len(ref["id"]))
                        else:
                            ref_kinds["not_object"] += 1
                else:
                    ref_presence["present_not_list"] += 1

    return {
        "hazard_objects": hazard_objects,
        "hazard_code_counts": dict(code_counts.most_common()),
        "hazards_per_image": {str(k): per_image[k] for k in sorted(per_image)},
        "fields": {
            name: {
                **{key: text_presence[name].get(key, 0) for key in ("present", "missing", "empty", "present_not_string")},
                "char_length": length_stats(text_lengths[name]),
            }
            for name in TEXT_FIELDS
        } | {
            "risk_level": {
                **{key: risk_presence.get(key, 0) for key in ("present", "missing", "empty")},
                "key_sets": {",".join(keys): count for keys, count in risk_key_counts.most_common()},
                "json_char_length": length_stats(risk_json_lengths),
            },
            "references": {
                **{key: ref_presence.get(key, 0) for key in ("present", "missing", "empty", "present_not_list")},
                "item_count": length_stats(ref_counts),
                "kinds": dict(ref_kinds),
                "id_char_length": length_stats(ref_id_lengths),
            },
        },
    }


def observed_keys(rows):
    row_keys = Counter()
    target_keys = Counter()
    hazard_keys = Counter()
    risk_keys = Counter()
    ref_keys = Counter()
    note_keys = Counter()
    for row in rows:
        if isinstance(row, dict):
            row_keys[",".join(sorted(row.keys()))] += 1
        target = row.get("target") if isinstance(row, dict) else None
        if isinstance(target, dict):
            target_keys[",".join(sorted(target.keys()))] += 1
        notes = row.get("notes") if isinstance(row, dict) else None
        if isinstance(notes, dict):
            note_keys[",".join(sorted(notes.keys()))] += 1
        for _, item in hazard_items(row):
            if not isinstance(item, dict):
                continue
            hazard_keys[",".join(sorted(item.keys()))] += 1
            risk = item.get("risk_level")
            if isinstance(risk, dict):
                risk_keys[",".join(sorted(risk.keys()))] += 1
            refs = item.get("references")
            if isinstance(refs, list):
                for ref in refs:
                    if isinstance(ref, dict):
                        ref_keys[",".join(sorted(ref.keys()))] += 1
    def dump(counter):
        return {key: counter[key] for key in counter}

    return {
        "row": dump(row_keys),
        "target": dump(target_keys),
        "hazard_item": dump(hazard_keys),
        "risk_level": dump(risk_keys),
        "reference": dump(ref_keys),
        "notes": dump(note_keys),
    }


def pick_samples(rows):
    samples = {}
    for row in rows:
        status = (row.get("target") or {}).get("status") if isinstance(row, dict) else None
        count = len(hazard_items(row))
        if status == "no_visible_hazard" and "no_visible_hazard" not in samples:
            samples["no_visible_hazard"] = row
        elif status == "hazard" and count == 1 and "one_hazard" not in samples:
            samples["one_hazard"] = row
        elif count >= 3 and "three_hazards" not in samples:
            samples["three_hazards"] = row
        if len(samples) == 3:
            break
    return samples


def image_members(archive):
    members = []
    for info in archive.infolist():
        if info.is_dir():
            continue
        suffix = Path(info.filename).suffix.lower()
        if suffix in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}:
            members.append(info)
    return members


def inspect_image(info, data):
    record = {
        "name": info.filename,
        "file_bytes": info.file_size,
        "compressed_bytes": info.compress_size,
        "width": None,
        "height": None,
        "mode": None,
        "ok": False,
        "error": None,
    }
    try:
        with Image.open(BytesIO(data)) as image:
            image.load()
            record["width"], record["height"] = image.size
            record["mode"] = image.mode
            record["ok"] = True
    except Exception as error:
        record["error"] = f"{type(error).__name__}: {error}"
    return record


def image_report(archive, rows):
    members = image_members(archive)
    by_name = {info.filename: info for info in members}
    label_names = []
    for row in rows:
        image_name = row.get("image") if isinstance(row, dict) else None
        if isinstance(image_name, str):
            label_names.append(image_name.replace("\\", "/"))
    label_set = set(label_names)
    records = []
    for index, info in enumerate(members, start=1):
        records.append(inspect_image(info, archive.read(info.filename)))
        if index % 200 == 0 or index == len(members):
            print(f"images {index}/{len(members)}", flush=True)
    widths = [row["width"] for row in records if row["width"] is not None]
    heights = [row["height"] for row in records if row["height"] is not None]
    sizes = [row["file_bytes"] for row in records]
    modes = Counter(row["mode"] or "unreadable" for row in records)
    corrupt = [{"name": row["name"], "error": row["error"]} for row in records if not row["ok"]]
    missing = sorted(label_set - set(by_name))
    unlabeled = sorted(set(by_name) - label_set)
    return records, {
        "zip_images": len(members),
        "decoded_ok": sum(1 for row in records if row["ok"]),
        "corrupt_count": len(corrupt),
        "corrupt": corrupt,
        "label_image_missing": missing,
        "unlabeled_images": unlabeled,
        "width": length_stats(widths),
        "height": length_stats(heights),
        "file_bytes": length_stats(sizes),
        "modes": dict(modes),
    }


def per_image_record(row):
    target = row.get("target") if isinstance(row, dict) else None
    target = target if isinstance(target, dict) else {}
    hazards = []
    raw = target.get("hazards")
    if isinstance(raw, dict):
        pairs = raw.items()
    elif isinstance(raw, list):
        pairs = (
            (item.get("code") if isinstance(item, dict) else None, item)
            for item in raw
        )
    else:
        pairs = ()
    for code, item in pairs:
        item = item if isinstance(item, dict) else {}
        hazards.append({
            "code": code,
            "evidence": item.get("evidence"),
            "risk_level": item.get("risk_level"),
            "prevention": item.get("prevention"),
            "references": item.get("references"),
        })
    record = {
        "sample_id": row.get("sample_id") if isinstance(row, dict) else None,
        "image": row.get("image") if isinstance(row, dict) else None,
        "status": target.get("status"),
        "hazards": hazards,
    }
    if "scene_evidence" in target:
        record["scene_evidence"] = target.get("scene_evidence")
    return record


def status_counts(rows):
    counts = Counter()
    for row in rows:
        target = row.get("target") if isinstance(row, dict) else None
        status = target.get("status") if isinstance(target, dict) else None
        counts[str(status)] += 1
    return dict(counts)


def print_summary(summary):
    print("rows", summary["label_rows"])
    print("status", json.dumps(summary["status_counts"], ensure_ascii=False))
    print("hazard_code_counts", json.dumps(summary["labels"]["hazard_code_counts"], ensure_ascii=False))
    print("hazards_per_image", json.dumps(summary["labels"]["hazards_per_image"], ensure_ascii=False))
    fields = summary["labels"]["fields"]
    for name in HAZARD_FIELDS:
        print(name, json.dumps(fields[name], ensure_ascii=False))
    images = summary["images"]
    print("images", json.dumps({
        "zip_images": images["zip_images"],
        "decoded_ok": images["decoded_ok"],
        "corrupt_count": images["corrupt_count"],
        "width": images["width"],
        "height": images["height"],
        "file_bytes": images["file_bytes"],
        "modes": images["modes"],
        "label_image_missing": len(images["label_image_missing"]),
        "unlabeled_images": len(images["unlabeled_images"]),
    }, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description="Summarize kwater-train.zip without extracting it.")
    parser.add_argument("--zip", type=Path, default=DEFAULT_ZIP)
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "output")
    args = parser.parse_args()
    if not args.zip.is_file():
        raise SystemExit(f"zip not found: {args.zip}")

    args.out.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(args.zip, "r") as archive:
        label_name, rows, parse_errors = load_labels(archive)
        labels = field_report(rows)
        image_rows, images = image_report(archive, rows)

    samples = {
        "label_file": label_name,
        "observed_keys": observed_keys(rows),
        "samples": pick_samples(rows),
    }
    summary = {
        "zip": str(args.zip),
        "zip_bytes": args.zip.stat().st_size,
        "label_file": label_name,
        "label_rows": len(rows),
        "label_parse_errors": parse_errors,
        "status_counts": status_counts(rows),
        "labels": labels,
        "images": images,
    }
    summary_path = args.out / "summary.json"
    samples_path = args.out / "schema_samples.json"
    images_path = args.out / "images.jsonl"
    per_image_path = args.out / "per_image.jsonl"
    per_image = [per_image_record(row) for row in rows]
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    samples_path.write_text(json.dumps(samples, ensure_ascii=False, indent=2), encoding="utf-8")
    with images_path.open("w", encoding="utf-8") as handle:
        for row in image_rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    with per_image_path.open("w", encoding="utf-8") as handle:
        for row in per_image:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    print_summary(summary)
    print("per_image", len(per_image))
    if per_image:
        print("per_image_first", json.dumps(per_image[0], ensure_ascii=False))
    print("wrote", summary_path)
    print("wrote", samples_path)
    print("wrote", images_path)
    print("wrote", per_image_path)


if __name__ == "__main__":
    main()
