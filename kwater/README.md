# 실행

현장 사진을 보고 위험 여부를 판단한다. GPU가 없는 PC에서는 CPU로 `Qwen/Qwen2.5-VL-3B-Instruct`를 쓴다. 설명은 한국어로만 하도록 지시문에 넣어 두었다.

집에서 다시 받을 파일은 `다운로드` 폴더에 두면 된다.

- `kwater-train.zip`
- `kwater-baseline.zip` (법령 인용)

모델 가중치는 실행할 때 Hugging Face에서 `models/hf`로 다시 받는다. 저장소에는 올리지 않는다.

```
python -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
python -m pip install transformers accelerate num2words numpy pillow
python assess.py --limit 1
```

한 장은 화질 확인, 바닥이 보이는지 확인, 위험 판단 순서로 두 번 추론한다. 결과는 `output/judgments.jsonl`이다.

전체 사진은 `--limit` 없이 `python assess.py` 이다. 학습 라벨만 집계하려면 `python analyze_train.py` 이다.

지금까지의 판단 오류와 다음 시작점은 `handoff.md`에 적어 두었다.
