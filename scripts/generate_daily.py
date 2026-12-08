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

WIKI_HEADERS = {
    "User-Agent": "HistoryAtlasBot/2.1 (https://github.com/history-atlas; educational-open-encyclopedia)"
}

SENSITIVE_OR_FLAG_KEYWORDS = (
    "독립", "독립운동", "3·1", "3.1", "태극기", "일장기", "국기", "성조기", "삼색기",
    "임시정부", "임진왜란", "6·25", "한국전쟁", "광복", "종전", "항복", "해방", "혁명", "전쟁", "학살",
    "올림픽", "민주항쟁", "국유화", "헌법",
    "taegeukgi", "flag", "flags", "tricolor", "independence", "liberation", "olympic",
    "world war", "civil war", "surrender", "constitution", "revolution",
)

DEFAULT_FORBIDDEN_TERMS = [
    "flag", "flags", "banner", "banners", "standard", "tricolor", "hinomaru", "taegeukgi",
    "rising sun", "stars and stripes", "union jack", "emblem", "coat of arms",
]

FORBIDDEN_TERMS_BY_COUNTRY = {
    "kr": [
        "japanese", "japan", "samurai", "kimono", "katana", "kabuto", "torii", "shogun", "edo",
        "chinese", "china", "qing", "manchu", "ming", "pigtail", "queue", "pagoda", "mandarin",
    ],
    "jp": [
        "korean", "korea", "joseon", "hanbok", "gat", "dancheong",
        "chinese", "china", "qing", "manchu", "pigtail",
    ],
    "fr": ["japanese", "korean", "chinese", "egyptian"],
    "eg": ["japanese", "korean", "chinese", "roman", "medieval", "neon", "sci-fi"],
}


def detect_country_code(country_name: str, title: str) -> str:
    text = f"{country_name} {title}".lower()
    if any(k in text for k in ("한국", "대한민국", "조선", "고려", "신라", "고구려", "백제", "korea")):
        return "kr"
    if any(k in text for k in ("일본", "에도", "메이지", "도쿄", "오사카", "japan")):
        return "jp"
    if any(k in text for k in ("프랑스", "파리", "france")):
        return "fr"
    if any(k in text for k in ("이집트", "나일", "egypt")):
        return "eg"
    return "world"


def strip_markup(text: str) -> str:
    text = re.sub(r"~~(.*?)~~", r"\1", text or "")
    text = re.sub(r"\*\*(.*?)\*\*", r"\1", text)
    return text.strip()


def save_webp_bytes(img_bytes: bytes, out_path: str) -> None:
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    img.thumbnail((960, 960), Image.Resampling.LANCZOS)
    img.save(out_path, "WEBP", quality=82, method=6)


def fetch_wiki_on_this_day(month: int, day: int) -> dict:
    url = f"https://ko.wikipedia.org/api/rest_v1/feed/onthisday/all/{month:02d}/{day:02d}"
    res = requests.get(url, headers=WIKI_HEADERS, timeout=20)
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
너는 '히스토리 아틀라스' 역사 카드뉴스 에디터이자 박물관 큐레이터다.
아래 역사 소재를 바탕으로 가로 스와이프 4장짜리 카드뉴스 JSON을 작성해라.

[소재]
{topic_prompt}

[작성 규칙]
1. 문체: 나무위키처럼 술술 읽히고 위트 있게 작성. 적절한 곳에 취소선(~~드립~~)이나 흥미로운 여담/TMI 포함.
2. 슬라이드 구성: 정확히 4장 (1장 도입, 2장 전개, 3장 결정적 장면, 4장 후일담/TMI).
3. 슬라이드별 이미지 정보 (고증 최우선):
   - 모든 슬라이드에 위키미디어 공용(Wikimedia Commons)에서 실제 역사 사진·명화·유물을 찾을 영문 검색어 `wiki_query` (3~6단어)를 반드시 포함해라.
   - 묵직한 역사 현장·전쟁·독립운동·국기·실존 사건 -> style: "cinematic" (실제 사료 우선 매칭됨)
   - 가벼운 여담·분위기 해설 -> style: "illustration"
   - `image_prompt`는 긍정 묘사만 영문 60~85단어로 작성해라.
     * 절대 다른 나라 이름이나 'exclude', 'avoid', 'without' 같은 부정어를 넣지 마라.
     * AI가 국기를 뭉개는 오류를 막기 위해 `image_prompt`에는 국기(flag/banner)나 글자를 묘사하지 말고 풍경·건축·소품 중심으로 써라.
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
      "wiki_query": "3 to 6 English keywords for Wikimedia Commons real historical photo or painting",
      "image_prompt": "Positive-only English storybook visual description focusing on period architecture, landscape, and props without mentioning flags or other countries"
    }}
  ]
}}
"""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.7},
    }
    res = requests.post(url, json=payload, timeout=50)
    res.raise_for_status()
    raw_text = res.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    if raw_text.startswith("```"):
        raw_text = raw_text.split("```")[1]
        if raw_text.startswith("json"):
            raw_text = raw_text[4:]
    return json.loads(raw_text.strip())


def clean_html_text(raw: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw or "")).strip()[:120]


def is_valid_wiki_file(title: str, info: dict) -> bool:
    lower_t = (title or "").lower()
    mime = (info.get("mime") or "").lower()
    if mime not in ("image/jpeg", "image/png", "image/webp", "image/tiff"):
        return False
    bad_tokens = (
        ".svg", ".pdf", ".djvu", ".ogg", ".webm", ".gif",
        "icon", "logo", "coat_of_arms", "locator_map", "blank_map", "diagram", "chart", "signature", "flag_of_",
    )
    if "taegeukgi" not in lower_t and any(tok in lower_t for tok in bad_tokens):
        return False
    w, h = info.get("width") or 0, info.get("height") or 0
    if w < 420 or h < 260:
        return False
    ratio = w / max(1, h)
    return 0.55 <= ratio <= 2.9


def search_wikimedia_candidates(query: str, limit: int = 6) -> list[dict]:
    if not query:
        return []
    url = "https://commons.wikimedia.org/w/api.php"
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrnamespace": 6,
        "gsrsearch": f"{query} filetype:bitmap",
        "gsrlimit": limit,
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": 960,
    }
    try:
        res = requests.get(url, params=params, headers=WIKI_HEADERS, timeout=20)
        if res.status_code != 200:
            return []
        pages = res.json().get("query", {}).get("pages") or {}
    except Exception:
        return []

    out = []
    for p in sorted(pages.values(), key=lambda x: x.get("index", 999)):
        title = p.get("title", "")
        infos = p.get("imageinfo") or []
        if not infos or not is_valid_wiki_file(title, infos[0]):
            continue
        info = infos[0]
        thumb = info.get("thumburl") or info.get("url")
        if not thumb:
            continue
        meta = info.get("extmetadata") or {}
        out.append({
            "title": title,
            "thumb_url": thumb,
            "page_url": info.get("descriptionurl", ""),
            "artist": clean_html_text((meta.get("Artist") or {}).get("value", "")),
            "license": clean_html_text((meta.get("LicenseShortName") or {}).get("value", "Wikimedia Commons")),
        })
    return out


def verify_image_with_gemini_vision(
    img_bytes: bytes,
    country_id: str,
    country_name: str,
    year: str,
    title: str,
    slide: dict,
    source_type: str = "ai",
) -> tuple[bool, str]:
    if not GEMINI_API_KEY:
        return True, "no_gemini_key"

    try:
        img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        img.thumbnail((640, 640), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80)
        b64_jpeg = base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as exc:
        return False, f"invalid_bytes: {exc}"

    qa_prompt = f"""You are a strict museum historical fact-checker inspecting an image for a world history app.
Target: Country={country_name} ({country_id}), Year={year}, Event={title}, Slide={slide.get('headline', '')} - {strip_markup(slide.get('body', ''))}
Source type: {source_type}

INSTANT FAIL if:
1. Wrong country's flag (especially Japanese Hinomaru / red circle on white flag in a Korean scene, or wrong flag for {country_name}).
2. Cultural or era contamination (clothing/armor/architecture from a different country or modern clothing in pre-1900 era).
3. Garbled gibberish text, severe AI deformity, or completely unrelated image.

Respond ONLY in valid JSON: {{"pass": true, "score": 8, "fatal_error": false, "reason": "short Korean reason"}}"""

    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{
            "parts": [
                {"text": qa_prompt},
                {"inline_data": {"mime_type": "image/jpeg", "data": b64_jpeg}},
            ]
        }],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1, "maxOutputTokens": 180},
    }
    for attempt in range(2):
        try:
            res = requests.post(url, json=payload, timeout=30)
            if res.status_code == 200:
                raw = res.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                if raw.startswith("```"):
                    raw = raw.split("```")[1]
                    if raw.startswith("json"):
                        raw = raw[4:]
                v = json.loads(raw.strip())
                score = int(v.get("score", 0) or 0)
                min_score = 7 if source_type == "ai" else 6
                ok = bool(v.get("pass")) and not bool(v.get("fatal_error")) and score >= min_score
                return ok, f"score={score}, {v.get('reason', '')}"
            if res.status_code in (429, 500, 502, 503, 504):
                time.sleep(4)
        except Exception:
            break
    return True, "qa_unavailable"


def fetch_verified_wikimedia(
    slide: dict,
    country_id: str,
    country_name: str,
    year: str,
    title: str,
    out_path: str,
    used_titles: set,
) -> tuple[bool, dict]:
    queries = [q for q in (slide.get("wiki_query", "").strip(), f"{year} {title}") if q]
    for q in queries:
        for cand in search_wikimedia_candidates(q, limit=6):
            if cand["title"] in used_titles:
                continue
            try:
                r = requests.get(cand["thumb_url"], headers=WIKI_HEADERS, timeout=25)
                if r.status_code != 200 or len(r.content) < 1024:
                    continue
                ok_qa, note = verify_image_with_gemini_vision(
                    r.content, country_id, country_name, year, title, slide, source_type="wikimedia"
                )
                if not ok_qa:
                    print(f"  [WIKI REJECT] {cand['title']} ({note})")
                    continue
                save_webp_bytes(r.content, out_path)
                used_titles.add(cand["title"])
                credit = cand["artist"] or cand["title"].replace("File:", "")
                return True, {
                    "image_source": "wikimedia",
                    "image_model": "wikimedia-commons",
                    "image_credit": f"{credit} ({cand['license']})",
                    "image_source_url": cand["page_url"],
                }
            except Exception:
                continue
    return False, {}


def sanitize_positive_prompt(prompt: str, country_id: str) -> str:
    cleaned = re.sub(
        r"\b(strictly\s+exclude|exclude|excluding|avoid|avoiding|without|never\s+include)[^.;]*[.;]?",
        " ",
        prompt or "",
        flags=re.IGNORECASE,
    )
    forbidden = list(DEFAULT_FORBIDDEN_TERMS) + list(FORBIDDEN_TERMS_BY_COUNTRY.get(country_id, []))
    for bad in forbidden:
        cleaned = re.sub(rf"\b{re.escape(bad)}\b", " ", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip(" ,.;")


def call_flux_bytes(prompt: str) -> tuple[bytes | None, str]:
    if not (CF_ACCOUNT_ID and CF_API_TOKEN):
        return None, ""
    headers = {"Authorization": f"Bearer {CF_API_TOKEN}"}
    for model_id in MODEL_FALLBACK_CHAIN:
        if model_id in UNAVAILABLE_MODELS:
            continue
        url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/{model_id}"
        payloads = (
            [{"prompt": prompt, "steps": 8}, {"prompt": prompt, "steps": 4}]
            if "schnell" in model_id
            else [
                {"prompt": prompt, "num_steps": 20, "guidance": 3.5, "width": 1024, "height": 640},
                {"prompt": prompt, "steps": 20, "guidance": 3.5},
                {"prompt": prompt, "num_steps": 16},
            ]
        )
        for p in payloads:
            try:
                res = requests.post(url, headers=headers, json=p, timeout=100)
                if res.status_code == 200:
                    ct = res.headers.get("content-type", "")
                    if ct.startswith("image/"):
                        return res.content, model_id
                    b64 = res.json().get("result", {}).get("image")
                    if b64:
                        return base64.b64decode(b64), model_id
                    break
                err = res.text[:200].lower()
                if res.status_code == 404 or "no such model" in err or "not found" in err:
                    UNAVAILABLE_MODELS.add(model_id)
                    break
                if res.status_code == 400:
                    continue
                break
            except Exception:
                break
    return None, ""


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

    country_name = cardnews.get("country_name", "세계사")
    title = cardnews.get("title", "")
    year = str(cardnews.get("year", ""))
    country_id = detect_country_code(country_name, title)
    used_wiki_titles = set()

    for idx, slide in enumerate(cardnews.get("slides", []), start=1):
        rel_path = f"assets/cards/today_{idx}.webp"
        combined = f"{title} {slide.get('headline', '')} {slide.get('body', '')} {slide.get('image_prompt', '')}".lower()
        prefer_wiki = (slide.get("style") != "illustration") or any(k in combined for k in SENSITIVE_OR_FLAG_KEYWORDS)

        ok, meta = False, {}

        if prefer_wiki:
            ok, meta = fetch_verified_wikimedia(slide, country_id, country_name, year, title, rel_path, used_wiki_titles)

        if not ok:
            clean_prompt = sanitize_positive_prompt(slide.get("image_prompt", ""), country_id)
            clean_prompt = f"{clean_prompt}, warm museum-grade gouache storybook editorial illustration, 16:10 framing."
            img_bytes, used_model = call_flux_bytes(clean_prompt)
            if img_bytes:
                qa_ok, qa_note = verify_image_with_gemini_vision(
                    img_bytes, country_id, country_name, year, title, slide, source_type="ai"
                )
                if qa_ok:
                    save_webp_bytes(img_bytes, rel_path)
                    ok = True
                    meta = {
                        "image_source": "ai",
                        "image_model": used_model,
                        "enhanced_image_prompt": clean_prompt,
                        "qa_verdict": qa_note,
                    }
                else:
                    print(f"[AI REJECTED] today_{idx}: {qa_note} -> 위키미디어 사료로 교체 시도")
                    ok, meta = fetch_verified_wikimedia(slide, country_id, country_name, year, title, rel_path, used_wiki_titles)

        if ok:
            slide["image"] = f"{rel_path}?v={DATE_KEY}"
            slide.update(meta)
            time.sleep(1.2)
        else:
            slide["image"] = source_info.get("fallback_image", "")
            slide["image_source"] = "wikipedia-fallback"

    with open("data/today.json", "w", encoding="utf-8") as f:
        json.dump(cardnews, f, ensure_ascii=False, indent=2)

    print(f"[OK] data/today.json 생성 완료: {title}")


if __name__ == "__main__":
    main()
