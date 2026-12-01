# 집에서 이어 가기

2026-12-01 서울 시간 기준으로, 사무실 PC에서 여기까지 했다. 압축파일과 모델 가중치는 이 저장소에 없다. 집 PC의 다운로드 폴더에 `kwater-train.zip`, `kwater-baseline.zip`을 다시 받으면 된다. 모델은 `python assess.py`를 실행하면 `Qwen/Qwen2.5-VL-3B-Instruct`를 받아 `models/hf`에 둔다.

## 대회에서 사진 한 장이 내야 하는 것

- `status`: `hazard` 또는 `no_visible_hazard`
- `hazards`: 최대 3개. 코드는 `fall_height`, `slip_trip`, `caught_in_machine`, `struck_by_lifting`, `electrical_energy`, `drowning_inundation`, `fire_explosion`, `confined_space`, `chemical_exposure`, `thermal_weather`, `other`
- 근거 `evidence`, 예방 `prevention`은 한국어
- 위험도는 가능성 1~5 곱하기 중대성 1~4. 등급은 `risk_judge.py`가 계산한다
- 법령 id는 `kwater-baseline.zip`의 산업안전보건기준에 관한 규칙에서 하나 붙인다

## 소스

- `assess.py`: 사진 준비, 바닥 확인, 위험 판단
- `risk_judge.py`: 모델 JSON을 대회 형식으로 바꾸고 법령을 붙인다
- `analyze_train.py`: 학습 ZIP을 풀지 않고 라벨과 이미지 통계만 만든다
- `output/judgments.jsonl`: 처음 20장을 속도 우선으로 돌린 결과. 오류가 많다
- `output/check_000001.jsonl`: 바닥 확인을 넣은 뒤 1번만 다시 본 결과
- `output/per_image.jsonl`: 학습 라벨 원문. 모델 판단이 아니다

## 판단 순서

1. 사진이 작으면 긴 변 768까지 키운다. 흐리거나 대비가 낮을 때만 선명하게 한다. 이미 선명한 사진을 세게 깎으면 없는 전선이 생길 수 있다.
2. 위험 판단 전에 바닥이 프레임 안에 보이는지 묻는다. `floor_visible`가 false면 바닥, 지면, `slip_trip` 주장은 버린다. 공중을 찍어 놓고 바닥이라고 하는 경우를 막기 위한 단계다.
3. 그 다음 위험을 판단한다. 설명은 한국어만. 사진에 없는 물, 전선, 케이블, 바늘을 만들지 말라고 지시한다. 가는 선은 또렷할 때만 전선이라고 한다.

기본 모델은 bfloat16이다. 이 CPU에서 float16 행렬곱은 극도로 느려서 bfloat16을 쓴다. `--backend gguf`는 4비트라 더 빠르지만, 1번 사진에 없는 물을 만들어 내서 기본값에서 빼 두었다.

## 실제로 나온 오류

처음 20장(`output/judgments.jsonl`)은 장당 약 3분이었고, 이후 bfloat16으로 1장이 47초, 4비트로는 23초까지 줄었다. 속도를 줄이다가 예문을 베끼거나 없는 물체를 말하는 일이 늘어서, 속도 최적화는 멈췄다.

- 4번, 14번은 예문 `통로가 비어 있다`를 일본어 `通路が空いている`로 썼다. 사진에 일본어가 있어서가 아니다.
- 6번 예방 문장에는 중국어 `树墩`이 섞였다.
- 위험 없음인 여러 장이 예문 `통로가 비어 있다`를 그대로 베꼈다.
- 1번을 4비트로 봤을 때 `벽에 쌓인 물이 통로를 차단한다`고 했으나, 그 사진에는 물이 없다.
- 바닥 확인을 넣은 1번 재실행(`output/check_000001.jsonl`)은 물을 말하지 않았다. 바닥은 보인다고 했고 위험은 없다고 했다. 장면 문장은 아직 `바닥이 보인다`뿐이라 얇다. 원본은 454×340, 선명도 696이라 768×575로만 키웠다.

1번 사진의 학습 라벨과 모델 판단은 아직 맞추지 않았다. `output/per_image.jsonl`의 `images/000001.png` 줄이 정답이다.

## 집에서 바로 할 일

```
python -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
python -m pip install transformers accelerate num2words numpy pillow
python assess.py --limit 1
```

1번 결과가 사진과 맞는지 먼저 본다. 바닥이 없는 사진이 바닥 위험을 말하는지, 가는 선을 전선으로 단정하는지를 그 다음에 몇 장으로 확인한다. 20장 파일은 예전 결과라 그대로 믿지 않는다.
