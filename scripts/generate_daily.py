import base64
import io
import json
import os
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
                "wiki_url": pages[0].get("content_urls", {}).get("desktop", {}).get("page", "") if pages else ""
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
너는 '히스토리 아틀라스' 역사 카드뉴스 에디터다.
아래 역사 소재를 바탕으로 가로 스와이프 4장짜리 카드뉴스 JSON을 작성해라.

[소재]
{topic_prompt}

[작성 규칙]
1. 문체: 나무위키처럼 술술 읽히고 위트 있게 작성. 적절한 곳에 취소선(~~드립~~)이나 흥미로운 여담/TMI 포함.
2. 슬라이드 구성: 정확히 4장 (1장 도입/충격 포인트, 2장 전개, 3장 결정적 장면, 4장 후일담/TMI).
3. 화풍 이원화:
   - 묵직한 역사 현장 -> style: "cinematic", image_prompt에 "historical cinematic film still, realistic period costume, dramatic lighting, no text" 포함
   - 가벼운 여담/해설 -> style: "illustration", image_prompt에 "warm storybook editorial illustration, charming detail, soft lighting, no text" 포함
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
      "image_prompt": "English prompt describing the exact scene without any text or letters"
    }}
  ]
}}
"""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.8
        }
    }
    res = requests.post(url, json=payload, timeout=45)
    res.raise_for_status()
    raw_text = res.json()["candidates"][0]["content"]["parts"][0]["text"].strip()

    if raw_text.startswith("```"):
        raw_text = raw_text.split("```")[1]
        if raw_text.startswith("json"):
            raw_text = raw_text[4:]
    return json.loads(raw_text.strip())


def generate_webp_image(prompt: str, out_path: str) -> bool:
    if not (CF_ACCOUNT_ID and CF_API_TOKEN):
        return False

    url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/@cf/black-forest-labs/flux-1-schnell"
    headers = {"Authorization": f"Bearer {CF_API_TOKEN}"}
    payload = {"prompt": prompt, "steps": 4}

    try:
        res = requests.post(url, headers=headers, json=payload, timeout=60)
        res.raise_for_status()

        content_type = res.headers.get("content-type", "")
        if content_type.startswith("image/"):
            img_bytes = res.content
        else:
            b64_img = res.json()["result"]["image"]
            img_bytes = base64.b64decode(b64_img)

        img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        img.thumbnail((800, 800))
        img.save(out_path, "WEBP", quality=80, method=6)
        return True
    except Exception as exc:
        print(f"[WARN] 이미지 생성 실패 ({out_path}): {exc}")
        return False


def main():
    os.makedirs("data", exist_ok=True)
    os.makedirs("assets/cards", exist_ok=True)

    source_info = fetch_wiki_on_this_day(NOW.month, NOW.day) if not CUSTOM_TOPIC else {
        "year": NOW.year, "text": CUSTOM_TOPIC, "fallback_image": "", "wiki_url": ""
    }

    cardnews = generate_cardnews_json(source_info)
    cardnews["updated_at"] = NOW.isoformat()
    cardnews["source_wiki"] = source_info.get("wiki_url", "")

    for idx, slide in enumerate(cardnews.get("slides", []), start=1):
        rel_path = f"assets/cards/today_{idx}.webp"
        ok = generate_webp_image(slide.get("image_prompt", ""), rel_path)
        if ok:
            slide["image"] = f"{rel_path}?v={DATE_KEY}"
        else:
            slide["image"] = source_info.get("fallback_image", "")

    with open("data/today.json", "w", encoding="utf-8") as f:
        json.dump(cardnews, f, ensure_ascii=False, indent=2)

    print(f"[OK] data/today.json 생성 완료: {cardnews.get('title')}")


if __name__ == "__main__":
    main()
