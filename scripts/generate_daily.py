import base64
import io
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
import requests
from PIL import Image

KST = timezone(timedelta(hours=9))
NOW = datetime.now(KST)
DATE_KEY = NOW.strftime("%Y%m%d%H%M")
DATE_LABEL = f"{NOW.month}월 {NOW.day}일"

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
CF_ACCOUNT_ID = os.environ.get("CF_ACCOUNT_ID", "").strip()
CF_API_TOKEN = os.environ.get("CF_API_TOKEN", "").strip()
CUSTOM_TOPIC = os.environ.get("CUSTOM_TOPIC", "").strip()

PRIMARY_IMAGE_MODEL = os.environ.get(
    "CF_IMAGE_MODEL", "@cf/black-forest-labs/flux-1-dev"
).strip() or "@cf/black-forest-labs/flux-1-dev"

MODEL_FALLBACK_CHAIN = []
for _m in (
    PRIMARY_IMAGE_MODEL,
    "@cf/black-forest-labs/flux-1-dev",
    "@cf/leonardo/lucid-origin",
    "@cf/black-forest-labs/flux-1-schnell",
):
    if _m and _m not in MODEL_FALLBACK_CHAIN:
        MODEL_FALLBACK_CHAIN.append(_m)

UNAVAILABLE_MODELS = set()


def fetch_wiki_on_this_day(month: int, day: int) -> dict:
    url = f"https://ko.wikipedia.org/api/rest_v1/feed/onthisday/all/{month:02d}/{day:02d}"
    headers = {"User-Agent": "HistoryAtlasBot/1.0 (https://github.com)"}
    res = requests.get(url, headers=headers, timeout=20)
    res.raise_for_status()
    data = res.json()

    candidates = data.get("selected") or data.get("events") or []
    for item in candidates:
        pages = item.get("pages") or []
        thumb = ""
        for p in pages:
            if p.get("thumbnail", {}).get("source"):
                thumb = p["thumbnail"]["source"]
                break
        if item.get("text"):
            return {
                "year": item.get("year"),
                "text": item["text"],
                "fallback_image": thumb,
                "wiki_url": pages[0].get("content_urls", {}).get("desktop", {}).get("page", "") if pages else "",
            }
    return {"year": NOW.year, "text": f"{DATE_LABEL}의 주요 세계사 사건", "fallback_image": "", "wiki_url": ""}


def generate_cardnews_json(source_info: dict) -> dict:
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY가 GitHub Secrets에 설정되지 않았습니다.")

    topic_prompt = (
        f"주제: {CUSTOM_TOPIC}"
        if CUSTOM_TOPIC
        else f"날짜: {DATE_LABEL}\n연도: {source_info['year']}년\n위키 요약: {source_info['text']}"
    )

    prompt = f"""
너는 '히스토리 아틀라스' 역사 카드뉴스 에디터이자 박물관 고증 아트 디렉터다.
아래 역사 소재를 바탕으로 가로 스와이프 4장짜리 카드뉴스 JSON을 작성해라.

[소재]
{topic_prompt}

[작성 규칙]
1. 문체: 나무위키처럼 술술 읽히고 위트 있게 작성. 적절한 곳에 취소선(~~드립~~)이나 흥미로운 여담/TMI 포함.
2. 슬라이드 구성: 정확히 4장 (1장 도입/충격 포인트, 2장 전개, 3장 결정적 장면, 4장 후일담/TMI).
3. 고증 최우선 이미지 프롬프트(image_prompt, FLUX.1-dev 전용 영문 75~105단어):
   - 해당 국가·시대의 복식, 모자/투구, 건축 양식, 소품, 인종을 철저히 고증해 구체적 문장으로 묘사해라.
   - 한국사(조선·삼국)는 한복·갓·익선관·단청·팔작지붕을 명시하고 중국 변발·일본 사무라이 요소를 절대 섞지 마라.
   - 일본사·프랑스사·이집트사 등 각 문화권 고유 복식과 건축을 정확히 구분하라.
   - 묵직한 역사 현장 -> style: "cinematic" (Photorealistic 35mm historical epic film still, natural period lighting, 16:10 wide framing, zero text, no letters, no watermark)
   - 가벼운 여담/해설 -> style: "illustration" (Warm museum-grade storybook editorial gouache and ink illustration, soft lighting, 16:10 wide framing, zero text, no letters, no watermark)
4. 반드시 아래 JSON 스키마만 출력:
{{
  "id": "today-{NOW.strftime('%m%d')}",
  "date": "{DATE_LABEL}",
  "year": 1900,
  "country_name": "관련 국가명",
  "title": "카드뉴스 메인 제목 (20자 이내)",
  "summary": "한 줄 흥미 유발 요약",
  "slides": [
    {{
      "slide_no": 1,
      "badge": "도입",
      "headline": "슬라이드 소제목",
      "body": "본문 2~4문장 (~~취소선~~ 사용 가능)",
      "tmi": "짧은 여담 한 줄 (없으면 빈 문자열)",
      "style": "cinematic",
      "image_prompt": "Rich 80-word historically authentic English prompt for FLUX.1-dev with zero text or letters"
    }}
  ]
}}
"""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.7,
        },
    }
    res = requests.post(url, json=payload, timeout=50)
    res.raise_for_status()
    raw_text = res.json()["candidates"][0]["content"]["parts"][0]["text"].strip()

    if raw_text.startswith("```"):
        raw_text = raw_text.split("```")[1]
        if raw_text.startswith("json"):
            raw_text = raw_text[4:]
    return json.loads(raw_text.strip())


def build_cf_payloads_for_model(model_id: str, prompt: str) -> list:
    lower = model_id.lower()
    if "flux-1-schnell" in lower:
        return [{"prompt": prompt, "steps": 8}, {"prompt": prompt, "steps": 4}]
    if "flux-1-dev" in lower:
        return [
            {"prompt": prompt, "num_steps": 20, "guidance": 3.5, "width": 1024, "height": 640},
            {"prompt": prompt, "steps": 20, "guidance": 3.5},
            {"prompt": prompt, "num_steps": 16},
        ]
    if "lucid-origin" in lower:
        return [
            {"prompt": prompt, "num_steps": 20, "guidance": 4.5, "width": 1024, "height": 640},
            {"prompt": prompt, "num_steps": 20},
        ]
    return [{"prompt": prompt, "num_steps": 20, "width": 1024, "height": 640}, {"prompt": prompt}]


def generate_webp_image(prompt: str, out_path: str) -> tuple[bool, str]:
    if not (CF_ACCOUNT_ID and CF_API_TOKEN):
        return False, ""

    headers = {"Authorization": f"Bearer {CF_API_TOKEN}"}
    for model_id in MODEL_FALLBACK_CHAIN:
        if model_id in UNAVAILABLE_MODELS:
            continue

        url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/{model_id}"
        for payload in build_cf_payloads_for_model(model_id, prompt):
            try:
                res = requests.post(url, headers=headers, json=payload, timeout=110)
                if res.status_code == 200:
                    content_type = res.headers.get("content-type", "")
                    if content_type.startswith("image/"):
                        img_bytes = res.content
                    else:
                        b64_img = res.json().get("result", {}).get("image")
                        if not b64_img:
                            break
                        img_bytes = base64.b64decode(b64_img)

                    img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
                    img.thumbnail((960, 960), Image.Resampling.LANCZOS)
                    img.save(out_path, "WEBP", quality=82, method=6)
                    return True, model_id

                err_lower = res.text[:240].lower()
                if res.status_code == 404 or any(
                    k in err_lower for k in ("no such model", "not found", "invalid model", "does not exist")
                ):
                    UNAVAILABLE_MODELS.add(model_id)
                    break
                if res.status_code == 400:
                    continue
                print(f"[WARN] {model_id} HTTP {res.status_code}: {res.text[:180]}")
                break
            except Exception as exc:
                print(f"[WARN] {model_id} 생성 오류 ({out_path}): {exc}")
                break

    return False, ""


def main():
    os.makedirs("data", exist_ok=True)
    os.makedirs("assets/cards", exist_ok=True)

    source_info = (
        fetch_wiki_on_this_day(NOW.month, NOW.day)
        if not CUSTOM_TOPIC
        else {"year": NOW.year, "text": CUSTOM_TOPIC, "fallback_image": "", "wiki_url": ""}
    )

    cardnews = generate_cardnews_json(source_info)
    cardnews["updated_at"] = NOW.isoformat()
    cardnews["source_wiki"] = source_info.get("wiki_url", "")

    for idx, slide in enumerate(cardnews.get("slides", []), start=1):
        rel_path = f"assets/cards/today_{idx}.webp"
        prompt = re.sub(r"\s+", " ", (slide.get("image_prompt") or "").strip())
        ok, used_model = generate_webp_image(prompt, rel_path)
        if ok:
            slide["image"] = f"{rel_path}?v={DATE_KEY}"
            slide["image_model"] = used_model
            time.sleep(1.5)
        else:
            slide["image"] = source_info.get("fallback_image", "")

    with open("data/today.json", "w", encoding="utf-8") as f:
        json.dump(cardnews, f, ensure_ascii=False, indent=2)

    print(f"[OK] data/today.json 생성 완료: {cardnews.get('title')}")


if __name__ == "__main__":
    main()
