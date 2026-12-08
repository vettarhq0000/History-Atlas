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
CUSTOM_TOPIC = os.environ.get("CUSTOM_TOPIC", "").strip()

WIKI_HEADERS = {
    "User-Agent": "HistoryAtlasBot/3.0 (https://github.com/history-atlas; educational-open-encyclopedia)"
}


def strip_markup(text: str) -> str:
    text = re.sub(r"~~(.*?)~~", r"\1", text or "")
    text = re.sub(r"\*\*(.*?)\*\*", r"\1", text)
    return text.strip()


def clean_html_text(raw: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw or "")).strip()[:140]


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
        ko_titles = []
        for p in pages:
            if p.get("title"):
                ko_titles.append(p["title"])
            if not thumb and p.get("thumbnail", {}).get("source"):
                thumb = p["thumbnail"]["source"]
        if item.get("text"):
            return {
                "year": item.get("year"),
                "text": item["text"],
                "fallback_image": thumb,
                "ko_titles": ko_titles[:3],
                "wiki_url": pages[0].get("content_urls", {}).get("desktop", {}).get("page", "") if pages else "",
            }
    return {"year": NOW.year, "text": f"{DATE_LABEL}의 주요 세계사 사건", "fallback_image": "", "ko_titles": [], "wiki_url": ""}


def generate_cardnews_json(source_info: dict) -> dict:
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY가 GitHub Secrets에 설정되지 않았습니다.")

    topic_prompt = (
        f"주제: {CUSTOM_TOPIC}"
        if CUSTOM_TOPIC
        else f"날짜: {DATE_LABEL}\n연도: {source_info['year']}년\n위키 요약: {source_info['text']}"
    )

    prompt = f"""
너는 '히스토리 아틀라스' 역사 카드뉴스 에디터이자 박물관 사료 큐레이터다.
아래 역사 소재를 바탕으로 가로 스와이프 4장짜리 카드뉴스 JSON을 작성해라.

[소재]
{topic_prompt}

[작성 규칙]
1. 문체: 나무위키처럼 술술 읽히고 위트 있게 작성. 적절한 곳에 취소선(~~드립~~)이나 흥미로운 여담/TMI 포함.
2. 슬라이드 구성: 정확히 4장 (1장 도입, 2장 전개, 3장 결정적 장면, 4장 후일담/TMI).
3. 슬라이드별 위키미디어 공용 정밀 사료 매칭 정보 (매우 중요):
   - 각 슬라이드의 본문 설명과 100% 일치하는 실제 역사 사진·명화·유물을 찾을 수 있도록:
     * `en_articles`: 해당 장면을 다루는 정확한 영문 위키백과 문서명 1~2개
     * `ko_articles`: 정확한 국문 위키백과 문서명 1~2개
     * `wiki_queries`: 위키미디어 공용 정밀 검색용 영문 핵심 명사 구문 2~3개 (각 3~5단어)
     * `visual_target`: 이 슬라이드와 일치하려면 사진 속에 반드시 보여야 하는 시각 요소 한 줄 설명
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
      "en_articles": ["Exact English Wikipedia Article"],
      "ko_articles": ["정확한 한국어 위키백과 문서명"],
      "wiki_queries": ["Exact concrete Wikimedia Commons query 1", "Exact query 2"],
      "visual_target": "사진에 반드시 보여야 할 핵심 역사 피사체"
    }}
  ]
}}
"""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.65},
    }
    res = requests.post(url, json=payload, timeout=50)
    res.raise_for_status()
    raw_text = res.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    if raw_text.startswith("```"):
        raw_text = raw_text.split("```")[1]
        if raw_text.startswith("json"):
            raw_text = raw_text[4:]
    return json.loads(raw_text.strip())


def is_valid_archival_file(title: str, info: dict) -> bool:
    lower_t = (title or "").lower()
    mime = (info.get("mime") or "").lower()
    if mime not in ("image/jpeg", "image/png", "image/webp", "image/tiff"):
        return False
    bad_tokens = (
        ".svg", ".pdf", ".djvu", ".ogg", ".webm", ".gif",
        "icon", "logo", "coat_of_arms", "locator_map", "blank_map", "diagram", "chart",
        "plaque", "signboard", "signature", "gravestone", "flag_of_",
    )
    if "taegeukgi" not in lower_t and any(tok in lower_t for tok in bad_tokens):
        return False
    w, h = info.get("width") or 0, info.get("height") or 0
    if w < 420 or h < 260:
        return False
    ratio = w / max(1, h)
    return 0.55 <= ratio <= 2.8


def extract_meta(title: str, info: dict, boost: float) -> dict | None:
    thumb = info.get("thumburl") or info.get("url")
    if not thumb:
        return None
    meta = info.get("extmetadata") or {}
    return {
        "title": title,
        "thumb_url": thumb,
        "page_url": info.get("descriptionurl", ""),
        "artist": clean_html_text((meta.get("Artist") or {}).get("value", "")),
        "license": clean_html_text((meta.get("LicenseShortName") or {}).get("value", "Wikimedia Commons")),
        "description": clean_html_text((meta.get("ImageDescription") or {}).get("value", "")),
        "width": info.get("width") or 0,
        "height": info.get("height") or 0,
        "origin_boost": boost,
    }


def fetch_wiki_article_images(article_title: str, lang: str = "en", limit: int = 4) -> list[dict]:
    if not article_title:
        return []
    api_url = f"https://{lang}.wikipedia.org/w/api.php"
    file_titles = []
    try:
        r = requests.get(
            api_url,
            params={
                "action": "query", "format": "json", "redirects": 1,
                "titles": article_title, "prop": "pageimages|images",
                "piprop": "name", "imlimit": 10,
            },
            headers=WIKI_HEADERS,
            timeout=15,
        )
        if r.status_code != 200:
            return []
        for p in (r.json().get("query", {}).get("pages") or {}).values():
            if p.get("missing") is not None:
                continue
            if p.get("pageimage"):
                file_titles.append(f"File:{p['pageimage']}")
            for im in (p.get("images") or []):
                nt = re.sub(r"^파일:", "File:", im.get("title", ""))
                if nt and nt not in file_titles:
                    file_titles.append(nt)
    except Exception:
        return []

    filtered = [
        t for t in file_titles
        if not t.lower().endswith((".svg", ".ogg", ".webm", ".gif", ".pdf"))
        and not any(x in t.lower() for x in ("commons-logo", "icon", "flag_of_", "ambox"))
    ][:8]
    if not filtered:
        return []

    out = []
    for endpoint in ("https://commons.wikimedia.org/w/api.php", api_url):
        try:
            r2 = requests.get(
                endpoint,
                params={
                    "action": "query", "format": "json", "titles": "|".join(filtered),
                    "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 960,
                },
                headers=WIKI_HEADERS,
                timeout=18,
            )
            if r2.status_code != 200:
                continue
            for p in (r2.json().get("query", {}).get("pages") or {}).values():
                title = p.get("title", "")
                infos = p.get("imageinfo") or []
                if not infos or not is_valid_archival_file(title, infos[0]):
                    continue
                item = extract_meta(title, infos[0], boost=2.5)
                if item and not any(x["title"] == item["title"] for x in out):
                    out.append(item)
                    if len(out) >= limit:
                        return out
        except Exception:
            continue
    return out


def search_commons(query: str, limit: int = 5, intitle: bool = False) -> list[dict]:
    if not query:
        return []
    if intitle:
        toks = [w for w in re.findall(r"[A-Za-z0-9-]+", query) if len(w) >= 3][:3]
        if not toks:
            return []
        expr = " ".join(f'intitle:"{t}"' for t in toks) + " filetype:bitmap"
    else:
        expr = f"{query} filetype:bitmap"
    try:
        r = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query", "format": "json", "generator": "search",
                "gsrnamespace": 6, "gsrsearch": expr, "gsrlimit": limit,
                "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 960,
            },
            headers=WIKI_HEADERS,
            timeout=20,
        )
        if r.status_code != 200:
            return []
        pages = r.json().get("query", {}).get("pages") or {}
    except Exception:
        return []

    out = []
    for p in sorted(pages.values(), key=lambda x: x.get("index", 999)):
        title = p.get("title", "")
        infos = p.get("imageinfo") or []
        if not infos or not is_valid_archival_file(title, infos[0]):
            continue
        item = extract_meta(title, infos[0], boost=1.2 if intitle else 0.5)
        if item:
            out.append(item)
    return out


def select_best_with_vision(
    downloaded: list[tuple[dict, bytes]],
    country_name: str,
    year: str,
    title: str,
    slide: dict,
    min_score: int = 7,
) -> tuple[dict | None, bytes | None, int, str]:
    if not downloaded:
        return None, None, 0, "no_candidates"
    if not GEMINI_API_KEY:
        return downloaded[0][0], downloaded[0][1], 7, "no_key"

    parts = []
    lines = []
    for idx, (cand, raw) in enumerate(downloaded, start=1):
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        img.thumbnail((512, 512), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=76)
        lines.append(f"- Image {idx}: {cand['title'].replace('File:', '')} ({cand['description'][:70]})")
        parts.append({"text": f"[Image {idx}] {cand['title'].replace('File:', '')}"})
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode("ascii")}})

    prompt = f"""You are a museum curator selecting the SINGLE BEST Wikimedia archival image matching this history slide.
Country: {country_name}, Year: {year}, Event: {title}
Headline: {slide.get('headline', '')}
Story: {strip_markup(slide.get('body', ''))}
Expected visual: {slide.get('visual_target', '')}

Candidates:
{chr(10).join(lines)}

Rules:
- Score each image 0~10 on exact match to the slide explanation and historical accuracy.
- REJECT (0~5) any unrelated photo, wrong flag/country, modern selfie, unreadable signboard, or blank map.
- Return `best_index` (1..{len(downloaded)}) ONLY if best_score >= {min_score}. Otherwise return -1.

Respond ONLY in valid JSON: {{"best_index": 1, "best_score": 8, "reason": "한국어 사유"}}"""

    parts.insert(0, {"text": prompt})
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    for attempt in range(2):
        try:
            r = requests.post(
                url,
                json={"contents": [{"parts": parts}], "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1}},
                timeout=40,
            )
            if r.status_code == 200:
                txt = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                if txt.startswith("```"):
                    txt = txt.split("```")[1]
                    if txt.startswith("json"):
                        txt = txt[4:]
                v = json.loads(txt.strip())
                bi, bs = int(v.get("best_index", -1)), int(v.get("best_score", 0) or 0)
                if 1 <= bi <= len(downloaded) and bs >= min_score:
                    return downloaded[bi - 1][0], downloaded[bi - 1][1], bs, str(v.get("reason", ""))
                return None, None, bs, str(v.get("reason", "rejected"))
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(5)
        except Exception:
            break
    return None, None, 0, "vision_unavailable"


def main():
    os.makedirs("data", exist_ok=True)
    os.makedirs("assets/cards", exist_ok=True)

    source_info = (
        fetch_wiki_on_this_day(NOW.month, NOW.day)
        if not CUSTOM_TOPIC
        else {"year": NOW.year, "text": CUSTOM_TOPIC, "fallback_image": "", "ko_titles": [], "wiki_url": ""}
    )

    cardnews = generate_cardnews_json(source_info)
    cardnews["updated_at"] = NOW.isoformat()
    cardnews["source_wiki"] = source_info.get("wiki_url", "")

    country_name = cardnews.get("country_name", "세계사")
    title = cardnews.get("title", "")
    year = str(cardnews.get("year", ""))
    used_titles = set()

    for idx, slide in enumerate(cardnews.get("slides", []), start=1):
        rel_path = f"assets/cards/today_{idx}.webp"
        pool = []
        seen = set(used_titles)

        def add_items(items):
            for it in items:
                if it["title"] not in seen:
                    seen.add(it["title"])
                    pool.append(it)

        for art in (slide.get("en_articles") or [])[:2]:
            add_items(fetch_wiki_article_images(art, lang="en", limit=3))
        for art in (slide.get("ko_articles") or source_info.get("ko_titles") or [])[:2]:
            add_items(fetch_wiki_article_images(art, lang="ko", limit=3))
        for q in (slide.get("wiki_queries") or [])[:2]:
            add_items(search_commons(q, limit=4, intitle=True))
            add_items(search_commons(q, limit=4, intitle=False))

        dl = []
        for c in pool[:6]:
            if len(dl) >= 4:
                break
            try:
                r = requests.get(c["thumb_url"], headers=WIKI_HEADERS, timeout=20)
                if r.status_code == 200 and len(r.content) >= 1500:
                    Image.open(io.BytesIO(r.content)).verify()
                    dl.append((c, r.content))
            except Exception:
                continue

        chosen, img_bytes, score, reason = select_best_with_vision(dl, country_name, year, title, slide, min_score=7)
        if not chosen and dl:
            chosen, img_bytes, score, reason = select_best_with_vision(dl, country_name, year, title, slide, min_score=6)

        if chosen and img_bytes:
            save_webp_bytes(img_bytes, rel_path)
            used_titles.add(chosen["title"])
            credit = chosen["artist"] or chosen["title"].replace("File:", "")
            slide["image"] = f"{rel_path}?v={DATE_KEY}"
            slide["image_source"] = "wikimedia"
            slide["image_model"] = "wikimedia-commons-verified"
            slide["image_credit"] = f"{credit} ({chosen['license']})"
            slide["image_source_url"] = chosen["page_url"]
            slide["qa_score"] = score
            slide["qa_verdict"] = reason
            print(f"[TODAY OK] today_{idx}: score={score}/10 | {chosen['title']} | {reason}")
        else:
            slide["image"] = source_info.get("fallback_image", "") if idx == 1 else ""
            slide["image_source"] = "wikipedia-fallback" if slide["image"] else "none"
            print(f"[TODAY SKIP] today_{idx}: 적합한 사료 없음 ({reason})")
        time.sleep(1.2)

    with open("data/today.json", "w", encoding="utf-8") as f:
        json.dump(cardnews, f, ensure_ascii=False, indent=2)

    print(f"[OK] data/today.json 생성 완료: {title}")


if __name__ == "__main__":
    main()
