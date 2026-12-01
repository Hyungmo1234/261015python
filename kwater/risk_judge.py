"""Judge one site photo with a local vision-language model.

The model names hazards, evidence, prevention, and 1-5 / 1-4 scores.
This file turns those scores into the KOSHA risk grade and attaches one
statute id from the provided law corpus. It does not read training labels.
"""

import json
import re
import zipfile
from collections import Counter
from pathlib import Path

LIKELIHOOD = {1: "최하", 2: "하", 3: "중", 4: "상", 5: "최상"}
SEVERITY = {1: "소", 2: "중", 3: "대", 4: "최대"}
BANDS = ((3, "매우낮음"), (6, "낮음"), (8, "보통"), (12, "약간높음"), (15, "높음"), (20, "매우높음"))
CODES = (
    "fall_height",
    "slip_trip",
    "caught_in_machine",
    "struck_by_lifting",
    "electrical_energy",
    "drowning_inundation",
    "fire_explosion",
    "confined_space",
    "chemical_exposure",
    "thermal_weather",
    "other",
)
CODE_TEXT = {
    "fall_height": "높이차 추락 개구부 난간 사다리",
    "slip_trip": "미끄러짐 걸림 전도 바닥 정리",
    "caught_in_machine": "끼임 감김 기계 회전체",
    "struck_by_lifting": "낙하 비래 인양 맞음",
    "electrical_energy": "감전 전기 충전전로",
    "drowning_inundation": "익사 침수 물에 빠짐",
    "fire_explosion": "화재 폭발 인화",
    "confined_space": "밀폐공간 산소 출입",
    "chemical_exposure": "유해물질 화학 누출",
    "thermal_weather": "고온 저온 기상",
    "other": "기타 위험",
}
WORD = re.compile(r"[가-힣]{2,}")
ARTICLE = re.compile(r"제\s*(\d+)\s*조(?:의\s*(\d+))?")
STOP = set("사업주 근로자 하여야 한다 있는 없는 경우 따라 위하여 작업 조치".split())


def risk_level(likelihood, severity):
    likelihood = min(5, max(1, int(likelihood)))
    severity = min(4, max(1, int(severity)))
    score = likelihood * severity
    grade = next(name for limit, name in BANDS if score <= limit)
    return {
        "likelihood": {"grade": LIKELIHOOD[likelihood], "score": likelihood},
        "severity": {"grade": SEVERITY[severity], "score": severity},
        "risk": {"grade": grade, "score": score},
    }


def clip(text, limit):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text[:limit]


def parse_model_json(text):
    start = text.find("{")
    if start < 0:
        raise ValueError("model output has no JSON object")
    parsed, _ = json.JSONDecoder().raw_decode(text[start:])
    if not isinstance(parsed, dict):
        raise ValueError("model JSON is not an object")
    return parsed


def osh_id(article):
    match = ARTICLE.search(str(article or ""))
    if not match:
        return None
    number, branch = match.group(1), match.group(2)
    return f"OSH-{int(number)}" + (f"-{int(branch)}" if branch else "")


def load_laws(baseline_zip):
    path = Path(baseline_zip)
    if not path.is_file():
        return []
    with zipfile.ZipFile(path) as archive:
        raw = archive.read("assets/laws.jsonl").decode("utf-8")
    laws = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("record_type") != "article" or row.get("status") not in (None, "active"):
            continue
        law_id = osh_id(row.get("article") or row.get("citation"))
        if not law_id:
            continue
        tokens = [token for token in WORD.findall(row.get("text") or "") if token not in STOP]
        laws.append({"id": law_id, "tokens": Counter(tokens), "title": row.get("title") or ""})
    return laws


def select_law(laws, code, evidence, prevention):
    if not laws:
        return None
    query = Counter(token for token in WORD.findall(f"{CODE_TEXT.get(code, '')} {evidence} {prevention}") if token not in STOP)
    if not query:
        return None
    best_id, best_score = None, 0
    for law in laws:
        score = sum(query[token] * law["tokens"][token] for token in query if token in law["tokens"])
        if score > best_score:
            best_id, best_score = law["id"], score
    if best_score <= 0:
        return None
    return {"kind": "law", "id": best_id}


def to_record(image_name, parsed, laws):
    status = parsed.get("status")
    raw_hazards = parsed.get("hazards") if isinstance(parsed.get("hazards"), list) else []
    hazards = []
    seen = set()
    for item in raw_hazards:
        if not isinstance(item, dict):
            continue
        code = item.get("code")
        if code not in CODES or code in seen:
            continue
        seen.add(code)
        evidence = clip(item.get("evidence"), 240)
        prevention = clip(item.get("prevention"), 480)
        if not evidence or not prevention:
            continue
        try:
            level = risk_level(item.get("likelihood", 3), item.get("severity", 2))
        except (TypeError, ValueError):
            continue
        hazard = {
            "code": code,
            "evidence": evidence,
            "risk_level": level,
            "prevention": prevention,
            "references": [],
        }
        law = select_law(laws, code, evidence, prevention)
        if law:
            hazard["references"] = [law]
        hazards.append(hazard)
        if len(hazards) == 3:
            break
    if status == "no_visible_hazard" or not hazards:
        return {
            "image": image_name,
            "status": "no_visible_hazard",
            "hazards": [],
            "scene_evidence": clip(parsed.get("scene_evidence") or parsed.get("evidence"), 240) or "사진에서 확인되는 위험이 없습니다.",
        }
    return {"image": image_name, "status": "hazard", "hazards": hazards}
