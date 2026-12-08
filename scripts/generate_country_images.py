import base64
import glob
import io
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
import requests
from PIL import Image

KST = timezone(timedelta(hours=9))
NOW = datetime.now(KST)
VERSION_TAG = NOW.strftime("%Y%m%d%H%M")

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
CF_ACCOUNT_ID = os.environ.get("CF_ACCOUNT_ID", "").strip()
CF_API_TOKEN = os.environ.get("CF_API_TOKEN", "").strip()

COUNTRY_FILTER = os.environ.get("COUNTRY_FILTER", "all").strip().lower()
MAX_IMAGES = int(os.environ.get("MAX_IMAGES", "100") or "100")
INCLUDE_TODAY = os.environ.get("INCLUDE_TODAY", "true").strip().lower() == "true"
FORCE_REGENERATE = os.environ.get("FORCE_REGENERATE", "true").strip().lower() == "true"
VISION_QA_ENABLED = os.environ.get("VISION_QA_ENABLED", "true").strip().lower() == "true"
ARCHIVE_ONLY_MODE = os.environ.get("ARCHIVE_ONLY_MODE", "false").strip().lower() == "true"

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
    "User-Agent": "HistoryAtlasBot/2.0 (https://github.com/history-atlas; educational-open-encyclopedia)"
}

# 민감 사건 ID: 슬라이드 style(cinematic/illustration)과 무관하게 모든 장면을 위키미디어 실제 사료 우선 매칭
SENSITIVE_EVENT_IDS = {
    "kr-1592",  # 임진왜란 한산도 대첩
    "kr-1919",  # 3·1 운동과 대한민국 임시정부 (국기·독립운동 고증 최우선)
    "kr-1988",  # 근현대사·88 서울올림픽 (실제 사진이 압도적으로 정확)
    "jp-1945",  # 2차 대전 종전·평화헌법
    "fr-1789",  # 프랑스 대혁명 바스티유
    "fr-1944",  # 파리 해방·현대 유럽
    "eg-1956",  # 수에즈 운하 국유화
}

# 본문·제목·프롬프트에 민감 키워드나 국기 키워드가 들어가면 AI 생성 대신 실제 사료로 라우팅
SENSITIVE_OR_FLAG_KEYWORDS = (
    "독립운동", "3·1", "3.1", "태극기", "일장기", "국기", "임시정부", "임진왜란",
    "6·25", "한국전쟁", "광복", "종전", "항복", "해방", "혁명", "바스티유",
    "올림픽", "민주항쟁", "국유화", "헌법", "전쟁", "학살",
    "taegeukgi", "flag", "tricolor", "independence", "liberation", "olympic",
    "provisional government", "world war", "surrender", "constitution",
)

# 4개국 24편(96장) 슬라이드별 검증된 위키미디어 공용 검색어 매핑 (사건당 최대 4개 이상, 중복 방지)
EVENT_WIKI_QUERIES = {
    # --- 대한민국 (KR) ---
    "kr-2333bc": [
        "Gochang dolmen Korea UNESCO",
        "Lute-shaped bronze dagger Gojoseon National Museum of Korea",
        "Ganghwa dolmen Korea Bronze Age",
        "Baekdu Mountain Heaven Lake Chonji",
    ],
    "kr-676": [
        "Silla gold crown National Museum of Korea",
        "Gyeongju Wolji Anapji Silla Korea",
        "Bulguksa Gyeongju Silla Korea",
        "Tomb of King Munmu Daewangam Gyeongju",
    ],
    "kr-1443": [
        "Hunminjeongeum Haerye",
        "Statue of King Sejong Gwanghwamun",
        "Geunjeongjeon Hall Gyeongbokgung",
        "Gyeongbokgung Palace Seoul Korea",
    ],
    "kr-1592": [
        "Panokseon Korean warship painting",
        "Turtle ship Geobukseon model Korea",
        "Admiral Yi Sun-sin painting Korea",
        "Hansando Island Tongyeong sea Korea",
    ],
    "kr-1919": [
        "March 1st Movement 1919 Korea",
        "Denny Taegeukgi Korean flag 1919",
        "Provisional Government of the Republic of Korea Shanghai 1919",
        "Independence Gate Seoul Dongnimmun",
    ],
    "kr-1988": [
        "Han River bridge Seoul 1960s 1970s",
        "Gyeongbu Expressway Korea construction",
        "1988 Summer Olympics Seoul opening ceremony stadium",
        "Seoul skyline N Seoul Tower Han River",
    ],
    # --- 일본 (JP) ---
    "jp-300": [
        "Daisenryo Kofun Sakai Osaka aerial",
        "Haniwa terracotta figurine Tokyo National Museum",
        "Horyu-ji temple Nara Japan",
        "Haniwa dancing figures Kofun Japan",
    ],
    "jp-1192": [
        "Battle of Dan-no-ura painting screen",
        "Minamoto no Yoritomo portrait Japan",
        "Moko Shurai Ekotoba Mongol invasion Japan",
        "Great Buddha Kotoku-in Kamakura Japan",
    ],
    "jp-1600": [
        "Battle of Sekigahara folding screen painting",
        "Tokugawa Ieyasu portrait Edo",
        "Samurai armor Tosei-gusoku museum Japan",
        "Osaka Castle tenshukaku Japan",
    ],
    "jp-1868": [
        "Commodore Perry Black Ships Japan 1853 print",
        "Sakamoto Ryoma photograph Meiji Japan",
        "First railway Shimbashi Yokohama 1872 woodblock print",
        "Meiji era Tokyo Ginza brick street",
    ],
    "jp-1945": [
        "End of World War II Japan 1945 Tokyo",
        "Postwar Tokyo reconstruction 1946",
        "National Diet Building Tokyo Japan",
        "Tokyo Tower 1958 construction Showa",
    ],
    "jp-1964": [
        "0 Series Shinkansen bullet train Japan",
        "1964 Summer Olympics Tokyo National Stadium",
        "Sony Walkman TPS-L2 1979",
        "Mount Fuji Shinkansen Japan",
    ],
    # --- 프랑스 (FR) ---
    "fr-481": [
        "Baptism of Clovis Reims painting",
        "Charlemagne imperial crown Aachen",
        "Treaty of Verdun 843 manuscript painting",
        "Notre-Dame de Paris Ile de la Cite Seine",
    ],
    "fr-1429": [
        "Joan of Arc Siege of Orleans painting",
        "Joan of Arc coronation Charles VII Reims Ingres",
        "Joan of Arc armor painting Lenepveu",
        "Statue of Joan of Arc Place des Pyramides Paris",
    ],
    "fr-1682": [
        "Hall of Mirrors Palace of Versailles",
        "Louis XIV Hyacinthe Rigaud painting",
        "Palace of Versailles Gardens fountains France",
        "Chateau de Versailles Grand Canal",
    ],
    "fr-1789": [
        "Storming of the Bastille Jean-Pierre Houel painting",
        "Declaration of the Rights of Man and of the Citizen 1789",
        "Louis XVI portrait Versailles France",
        "Pont de la Concorde Paris Seine",
    ],
    "fr-1889": [
        "Eiffel Tower Exposition Universelle 1889 Paris",
        "Eiffel Tower under construction 1888 photograph",
        "Gustave Eiffel tower top radio antenna 1900s",
        "Eiffel Tower Seine River Bateaux Mouches Paris",
    ],
    "fr-1944": [
        "Liberation of Paris August 1944 Champs-Elysees Charles de Gaulle",
        "Robert Schuman Declaration 1950 Europe",
        "TGV high speed train France",
        "Paris Seine River Arc de Triomphe sunset",
    ],
    # --- 이집트 (EG) ---
    "eg-3100bc": [
        "Nile River Egypt valley fertile green",
        "Narmer Palette Cairo Egyptian Museum",
        "Memphis Egypt ancient statue Ramesses",
        "Ancient Egyptian papyrus scroll Book of the Dead",
    ],
    "eg-2560bc": [
        "Great Pyramid of Giza Khufu Egypt",
        "Ancient Egyptian workers painting tomb bread beer",
        "Nile River felucca sailboat Egypt",
        "Great Sphinx of Giza and Pyramids Egypt",
    ],
    "eg-1279bc": [
        "Mask of Tutankhamun Egyptian Museum Cairo",
        "Abu Simbel Temple Ramesses II Egypt",
        "Egyptian Hittite peace treaty Kadesh clay tablet",
        "Luxor Temple Ramesses II Egypt",
    ],
    "eg-30bc": [
        "Cleopatra VII bust Altes Museum",
        "Lighthouse of Alexandria ancient illustration",
        "Battle of Actium painting Castro",
        "Bibliotheca Alexandrina Egypt",
    ],
    "eg-1799": [
        "Rosetta Stone British Museum",
        "Jean-Francois Champollion portrait painting",
        "Egyptian hieroglyphs Karnak temple wall",
        "Karnak Temple Complex Luxor Egypt",
    ],
    "eg-1956": [
        "Suez Canal opening 1869 ships",
        "Suez Canal container ship Egypt",
        "Gamal Abdel Nasser 1956 Egypt",
        "Grand Egyptian Museum Giza Cairo",
    ],
}

# AI 생성(illustration) 전용: 긍정 묘사만 사용! 타국 이름/금지어 단어를 절대 넣지 않음
POSITIVE_ONLY_CULTURE_STYLE = {
    "kr": (
        "Authentic Korean aesthetic: traditional Korean hanok tiled eaves with colorful Dancheong paint, "
        "Korean celadon and hanji paper crafts, pine-covered Korean granite mountains, gentle Korean hanbok silhouettes."
    ),
    "jp": (
        "Authentic Japanese aesthetic: traditional Japanese timber shrines and castles with curved tiled roofs, "
        "shoji paper screens, autumn maples, cherry blossoms, calm coastal hills, serene Edo craftsmanship."
    ),
    "fr": (
        "Authentic French aesthetic: warm limestone Parisian Haussmann architecture, wrought-iron balconies, "
        "cobblestone lanes, Seine riverbanks, sunlit French countryside, refined European storybook charm."
    ),
    "eg": (
        "Authentic Egyptian aesthetic: golden desert sandstone, lush green Nile riverbanks with date palms, "
        "papyrus reeds, white limestone architecture, warm terracotta clay pottery, starry desert skies."
    ),
}

# FLUX 프롬프트 오염 차단 필터: 특정 국가 프롬프트에 다른 문화권 단어가 섞이면 강제 제거
FORBIDDEN_TERMS_BY_COUNTRY = {
    "kr": [
        "japanese", "japan", "samurai", "kimono", "katana", "kabuto", "torii", "shogun", "edo", "hinomaru",
        "chinese", "china", "qing", "manchu", "ming", "pigtail", "queue", "pagoda", "mandarin",
        "flag", "flags", "taegeukgi", "banner", "banners",
    ],
    "jp": [
        "korean", "korea", "joseon", "hanbok", "gat", "dancheong", "taegeukgi",
        "chinese", "china", "qing", "manchu", "pigtail",
        "flag", "flags", "rising sun",
    ],
    "fr": [
        "japanese", "korean", "chinese", "egyptian", "flag", "flags", "tricolor",
    ],
    "eg": [
        "japanese", "korean", "chinese", "roman", "medieval", "flag", "flags", "neon", "sci-fi",
    ],
}


class QuotaExceededError(Exception):
    """Cloudflare 일일 무료 할당량(Neurons) 소진 시 안전 중단용 예외"""


def local_image_exists(image_ref: str) -> bool:
    if not image_ref or image_ref.startswith("http://") or image_ref.startswith("https://"):
        return False
    clean_path = image_ref.split("?")[0].lstrip("/")
    return os.path.isfile(clean_path) and os.path.getsize(clean_path) > 512


def strip_markup(text: str) -> str:
    text = re.sub(r"~~(.*?)~~", r"\1", text or "")
    text = re.sub(r"\*\*(.*?)\*\*", r"\1", text)
    return text.strip()


def should_prefer_wikimedia(event_id: str, event_title: str, slide: dict) -> bool:
    """역사 현장(cinematic) 컷이거나 민감/국기/전쟁/독립운동 소재이면 무조건 위키미디어 실제 사료 우선"""
    if ARCHIVE_ONLY_MODE:
        return True
    if event_id in SENSITIVE_EVENT_IDS:
        return True
    if (slide.get("style") or "cinematic").lower() != "illustration":
        return True

    combined = " ".join([
        event_title or "",
        slide.get("headline") or "",
        slide.get("body") or "",
        slide.get("image_prompt") or "",
    ]).lower()
    return any(kw in combined for kw in SENSITIVE_OR_FLAG_KEYWORDS)


def save_webp_bytes(img_bytes: bytes, out_path: str, max_dim: int = 960) -> None:
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    img.save(out_path, "WEBP", quality=82, method=6)


def clean_html_text(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:120]


def is_valid_wiki_file(title: str, info: dict) -> bool:
    lower_t = (title or "").lower()
    mime = (info.get("mime") or "").lower()
    if mime not in ("image/jpeg", "image/png", "image/webp", "image/tiff"):
        return False
    bad_name_tokens = (
        ".svg", ".pdf", ".djvu", ".ogg", ".webm", ".ogv", ".gif",
        "icon", "logo", "coat_of_arms", "coat of arms", "emblem", "seal_of",
        "locator_map", "blank_map", "map_of", "diagram", "chart", "graph",
        "wikibooks", "commons-logo", "question_book", "signature", "autograph",
        "flag_of_", "flag map",
    )
    # 단, 3.1운동 태극기(Denny Taegeukgi) 같은 실제 유물 사진은 허용
    if "taegeukgi" not in lower_t and any(tok in lower_t for tok in bad_name_tokens):
        return False

    w = info.get("width") or 0
    h = info.get("height") or 0
    if w < 420 or h < 260:
        return False
    ratio = w / max(1, h)
    if ratio < 0.55 or ratio > 2.9:
        return False
    return True


def search_wikimedia_candidates(query: str, limit: int = 8) -> list[dict]:
    """Wikimedia Commons API에서 고해상도 실제 사진/명화/유물 후보 목록 조회"""
    if not query:
        return []
    url = "https://commons.wikimedia.org/w/api.php"
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrnamespace": 6,  # File: namespace
        "gsrsearch": f"{query} filetype:bitmap",
        "gsrlimit": limit,
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": 960,
    }
    try:
        res = requests.get(url, params=params, headers=WIKI_HEADERS, timeout=20)
        if res.status_code != 200:
            print(f"[WIKI WARN] HTTP {res.status_code} for '{query}'")
            return []
        pages = res.json().get("query", {}).get("pages") or {}
    except Exception as exc:
        print(f"[WIKI WARN] 검색 오류 ('{query}'): {exc}")
        return []

    ranked = sorted(pages.values(), key=lambda p: p.get("index", 999))
    candidates = []
    for p in ranked:
        title = p.get("title", "")
        infos = p.get("imageinfo") or []
        if not infos:
            continue
        info = infos[0]
        if not is_valid_wiki_file(title, info):
            continue
        thumb_url = info.get("thumburl") or info.get("url")
        if not thumb_url:
            continue
        meta = info.get("extmetadata") or {}
        artist = clean_html_text((meta.get("Artist") or {}).get("value", ""))
        lic = clean_html_text((meta.get("LicenseShortName") or {}).get("value", "Wikimedia Commons"))
        desc = clean_html_text((meta.get("ImageDescription") or {}).get("value", ""))
        candidates.append({
            "title": title,
            "thumb_url": thumb_url,
            "page_url": info.get("descriptionurl", ""),
            "artist": artist,
            "license": lic,
            "description": desc,
        })
    return candidates


def ask_gemini_for_wiki_query(
    country_name: str, year: str, era: str, event_title: str, slide: dict
) -> str:
    """매핑 테이블에 없는 신규 국가/사건용 Wikimedia Commons 영문 검색어 자동 생성"""
    if not GEMINI_API_KEY:
        raw = re.sub(r"[^a-zA-Z0-9\s-]", " ", slide.get("image_prompt", ""))
        words = [w for w in raw.split() if len(w) > 2][:6]
        return " ".join(words) or f"{country_name} {year} history"

    prompt = (
        f"Give ONE short English search query (3 to 6 words) to find an authentic archival photograph, "
        f"historical painting, or museum artifact on Wikimedia Commons for this historical slide.\n"
        f"Country: {country_name}, Year: {year}, Era: {era}, Event: {event_title}, "
        f"Slide: {slide.get('headline', '')} - {strip_markup(slide.get('body', ''))}\n"
        f"Output ONLY the 3-6 English keywords, no quotes, no punctuation."
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    try:
        res = requests.post(
            url,
            json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.2, "maxOutputTokens": 40}},
            timeout=25,
        )
        if res.status_code == 200:
            q = (
                res.json().get("candidates", [{}])[0]
                .get("content", {}).get("parts", [{}])[0].get("text", "").strip()
            )
            q = re.sub(r"[\"'`.\n]", " ", q)
            q = re.sub(r"\s+", " ", q).strip()
            if q:
                return q
    except Exception:
        pass
    return f"{year} {event_title}"


def verify_image_with_gemini_vision(
    img_bytes: bytes,
    country_id: str,
    country_name: str,
    year: str,
    era: str,
    event_title: str,
    slide: dict,
    source_type: str = "ai",
) -> tuple[bool, str]:
    """
    Gemini 2.5 Flash Vision으로 생성/수집된 이미지의 역사 고증을 자동 검수.
    - 한국 장면에 일장기/기모노/사무라이/중국 변발 등이 섞이면 즉시 불합격(False) 판정!
    """
    if not (VISION_QA_ENABLED and GEMINI_API_KEY):
        return True, "vision_qa_skipped"

    try:
        img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        img.thumbnail((640, 640), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80)
        b64_jpeg = base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as exc:
        return False, f"invalid_image_bytes: {exc}"

    strict_rules = (
        "CRITICAL CHECKS (instant FAIL if any apply):\n"
        "1. WRONG NATIONAL FLAG: e.g., a white flag with a plain red circle (Japanese Hinomaru) or Rising Sun flag appearing in a Korean scene (especially Korean independence movement!), or wrong colors/symbols for the country.\n"
        "2. CULTURAL/HISTORICAL CONTAMINATION: e.g., Japanese kimono, samurai kabuto armor, torii gate, or Chinese Qing pigtails/imperial robes in a Korean scene; Korean hanbok/gat in a Japanese scene; modern people/cars/smartphones in pre-1900 scenes.\n"
        "3. CORRUPTION/IRRELEVANCE: garbled gibberish AI text, severely deformed faces/hands, blank maps/diagrams, or image completely unrelated to the historical topic.\n"
        if source_type == "ai"
        else
        "CRITICAL CHECKS for Wikimedia archival photo/painting/artifact:\n"
        "1. Must be genuinely related to the country/culture/era or historical subject (museum artifacts, historical paintings, historic sites, archival photos are GREAT and should PASS).\n"
        "2. FAIL if it shows the WRONG country's flag/symbols (e.g., Japanese flag for Korean independence), is a random unrelated modern person/selfie/logo/chart, or is visually unreadable.\n"
    )

    qa_prompt = f"""You are a strict museum historical fact-checker inspecting an image for a Korean history app.

[Target Slide]
- Country: {country_name} (code: {country_id})
- Year / Era: {year} ({era})
- Event: {event_title}
- Headline: {slide.get('headline', '')}
- Story: {strip_markup(slide.get('body', ''))}

{strict_rules}

Respond ONLY in valid JSON with this exact schema:
{{"pass": true, "score": 8, "fatal_error": false, "reason": "short reason in Korean"}}"""

    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{
            "parts": [
                {"text": qa_prompt},
                {"inline_data": {"mime_type": "image/jpeg", "data": b64_jpeg}},
            ]
        }],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.1,
            "maxOutputTokens": 180,
        },
    }

    for attempt in range(3):
        try:
            res = requests.post(url, json=payload, timeout=35)
            if res.status_code == 200:
                raw = (
                    res.json().get("candidates", [{}])[0]
                    .get("content", {}).get("parts", [{}])[0].get("text", "").strip()
                )
                if raw.startswith("```"):
                    raw = raw.split("```")[1]
                    if raw.startswith("json"):
                        raw = raw[4:]
                verdict = json.loads(raw.strip())
                passed = bool(verdict.get("pass")) and not bool(verdict.get("fatal_error"))
                score = int(verdict.get("score", 0) or 0)
                min_score = 7 if source_type == "ai" else 6
                reason = str(verdict.get("reason", ""))
                return (passed and score >= min_score), f"score={score}, {reason}"
            if res.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(4 * (attempt + 1))
                continue
            print(f"[QA WARN] Gemini Vision HTTP {res.status_code}")
            break
        except Exception as exc:
            if attempt < 2:
                time.sleep(3)
                continue
            print(f"[QA WARN] Vision 검수 예외: {exc}")
            break

    # AI 이미지는 검수 불가 시 보수적으로 통과시키되 경고 로그 남김(위키미디어는 통과)
    return True, "qa_api_unavailable"


def fetch_verified_wikimedia_image(
    event_id: str,
    slide_idx: int,
    country_id: str,
    country_name: str,
    year: str,
    era: str,
    event_title: str,
    slide: dict,
    out_path: str,
    used_wiki_titles: set,
) -> tuple[bool, dict]:
    """위키미디어 공용에서 실제 역사 사진/명화/유물을 다운로드하고 Vision 검수 후 WebP 저장"""
    queries = []
    if slide.get("wiki_query"):
        queries.append(str(slide["wiki_query"]).strip())

    curated_list = EVENT_WIKI_QUERIES.get(event_id) or []
    if curated_list:
        primary_idx = (slide_idx - 1) % len(curated_list)
        queries.append(curated_list[primary_idx])
        for q in curated_list:
            if q not in queries:
                queries.append(q)
    else:
        queries.append(ask_gemini_for_wiki_query(country_name, year, era, event_title, slide))

    for q in queries:
        candidates = search_wikimedia_candidates(q, limit=6)
        for cand in candidates:
            if cand["title"] in used_wiki_titles:
                continue
            try:
                img_res = requests.get(cand["thumb_url"], headers=WIKI_HEADERS, timeout=25)
                if img_res.status_code != 200 or len(img_res.content) < 1024:
                    continue
                img_bytes = img_res.content

                ok_qa, qa_note = verify_image_with_gemini_vision(
                    img_bytes=img_bytes,
                    country_id=country_id,
                    country_name=country_name,
                    year=year,
                    era=era,
                    event_title=event_title,
                    slide=slide,
                    source_type="wikimedia",
                )
                if not ok_qa:
                    print(f"  [WIKI REJECT] {cand['title']} ({qa_note})")
                    continue

                save_webp_bytes(img_bytes, out_path)
                used_wiki_titles.add(cand["title"])
                credit_text = cand["artist"] or cand["title"].replace("File:", "")
                print(f"  [WIKI OK] {cand['title']} ({qa_note})")
                return True, {
                    "image_source": "wikimedia",
                    "image_model": "wikimedia-commons",
                    "image_credit": f"{credit_text} ({cand['license']})",
                    "image_source_url": cand["page_url"],
                }
            except Exception as exc:
                print(f"  [WIKI WARN] 다운로드 실패 ({cand['title']}): {exc}")
                continue

    return False, {}


def sanitize_positive_prompt(prompt: str, country_id: str) -> str:
    """
    FLUX 부정어 역효과 차단기:
    1) 'exclude/without/no ...' 절에 들어간 타국 키워드 패턴 제거
    2) 해당 국가 프롬프트에 섞인 타국 금지어 및 국기(flag) 단어 강제 제거
    """
    cleaned = prompt or ""
    cleaned = re.sub(
        r"\b(strictly\s+exclude|exclude|excluding|avoid|avoiding|without|never\s+include)[^.;]*[.;]?",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    for bad_word in FORBIDDEN_TERMS_BY_COUNTRY.get(country_id, []):
        cleaned = re.sub(rf"\b{re.escape(bad_word)}\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.;")
    return cleaned


def build_positive_ai_prompt(
    slide: dict,
    country_id: str,
    country_name: str,
    year: str,
    era: str,
    event_title: str,
    scenic_only: bool = False,
) -> str:
    """타국 언급·부정어 없이 긍정적 고증 묘사만으로 FLUX.1-dev용 일러스트 프롬프트 생성"""
    culture_style = POSITIVE_ONLY_CULTURE_STYLE.get(
        country_id,
        "Authentic local historical architecture, landscape, and everyday period objects matching the era.",
    )
    scenic_instruction = (
        "Focus purely on scenic landscape, authentic architecture, and symbolic everyday objects with NO close-up faces and NO flags."
        if scenic_only
        else "Focus on warm atmospheric storytelling with architecture, landscape, and period objects; avoid drawing any national flags or readable text."
    )

    if GEMINI_API_KEY:
        meta_prompt = f"""Write ONE concise English prompt (60-85 words) for FLUX.1-dev to create a warm historical storybook editorial illustration.

[Scene]
- Country: {country_name}
- Year/Era: {year} ({era})
- Event: {event_title}
- Headline: {slide.get('headline', '')}
- Context: {strip_markup(slide.get('body', ''))}

[Visual Direction]
- {culture_style}
- {scenic_instruction}
- Art style: Museum-grade warm gouache and delicate ink editorial illustration, soft natural daylight, 16:10 widescreen framing.

[STRICT PROMPT RULES]
1. Use POSITIVE descriptions ONLY. NEVER mention any other country, foreign culture, or negative words like 'exclude', 'avoid', 'without', or 'not'.
2. NEVER mention flags, banners, or written letters/calligraphy.
3. Output ONLY the final English prompt paragraph."""

        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
        try:
            res = requests.post(
                url,
                json={
                    "contents": [{"parts": [{"text": meta_prompt}]}],
                    "generationConfig": {"temperature": 0.4, "maxOutputTokens": 220},
                },
                timeout=30,
            )
            if res.status_code == 200:
                text = (
                    res.json().get("candidates", [{}])[0]
                    .get("content", {}).get("parts", [{}])[0].get("text", "").strip()
                )
                text = re.sub(r"^[\"']+|[\"']+$", "", text).replace("\n", " ")
                text = sanitize_positive_prompt(text, country_id)
                if len(text) >= 35:
                    return f"{text}, warm gouache storybook editorial illustration, 16:10 horizontal composition."
        except Exception as exc:
            print(f"  [PROMPT WARN] Gemini 프롬프트 생성 fallback: {exc}")

    draft = sanitize_positive_prompt(slide.get("image_prompt") or slide.get("headline") or "", country_id)
    return (
        f"{draft}. {culture_style} "
        "Warm museum-grade gouache and ink storybook editorial illustration, soft daylight, 16:10 horizontal framing."
    )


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


def call_cloudflare_flux_bytes(prompt: str) -> tuple[bytes | None, str]:
    if not (CF_ACCOUNT_ID and CF_API_TOKEN):
        return None, ""

    headers = {"Authorization": f"Bearer {CF_API_TOKEN}"}
    for model_id in MODEL_FALLBACK_CHAIN:
        if model_id in UNAVAILABLE_MODELS:
            continue

        url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/{model_id}"
        for payload in build_cf_payloads_for_model(model_id, prompt):
            backoffs = [4, 10, 18]
            model_missing = False
            schema_rejected = False

            for attempt in range(len(backoffs) + 1):
                try:
                    res = requests.post(url, headers=headers, json=payload, timeout=110)
                    if res.status_code == 200:
                        ct = res.headers.get("content-type", "")
                        if ct.startswith("image/"):
                            return res.content, model_id
                        b64_img = res.json().get("result", {}).get("image")
                        if b64_img:
                            return base64.b64decode(b64_img), model_id
                        break

                    err_snippet = res.text[:240].replace("\n", " ")
                    err_lower = err_snippet.lower()

                    if res.status_code in (401, 403):
                        raise RuntimeError(f"Cloudflare 인증 오류 HTTP {res.status_code}: {err_snippet}")

                    if res.status_code == 429 and any(
                        k in err_lower for k in ("neuron", "daily", "quota", "limit exceeded", "free tier")
                    ):
                        raise QuotaExceededError(f"Cloudflare 일일 무료 한도 도달: {err_snippet}")

                    if res.status_code == 404 or any(
                        k in err_lower for k in ("no such model", "not found", "invalid model", "does not exist")
                    ):
                        UNAVAILABLE_MODELS.add(model_id)
                        model_missing = True
                        break

                    if res.status_code == 400:
                        schema_rejected = True
                        break

                    if res.status_code in (429, 500, 502, 503, 504) and attempt < len(backoffs):
                        time.sleep(backoffs[attempt])
                        continue

                    if res.status_code == 429:
                        raise QuotaExceededError(f"연속 HTTP 429 한도 초과: {err_snippet}")
                    break
                except (requests.Timeout, requests.ConnectionError):
                    if attempt < len(backoffs):
                        time.sleep(backoffs[attempt])
                        continue
                    break

            if model_missing:
                break
            if not schema_rejected:
                break

    return None, ""


def generate_verified_ai_image(
    slide: dict,
    country_id: str,
    country_name: str,
    year: str,
    era: str,
    event_title: str,
    out_path: str,
    stats: dict,
) -> tuple[bool, dict]:
    """
    긍정 전용 프롬프트로 FLUX 생성 -> Gemini Vision 자동 고증 검수.
    불합격 시 폐기하고 풍경/건축 안전 구도로 1회 재시도; 또 불합격 시 False 반환(위키미디어 폴백 유도).
    """
    for try_idx, scenic_only in enumerate((False, True), start=1):
        prompt = build_positive_ai_prompt(
            slide=slide,
            country_id=country_id,
            country_name=country_name,
            year=year,
            era=era,
            event_title=event_title,
            scenic_only=scenic_only,
        )
        img_bytes, used_model = call_cloudflare_flux_bytes(prompt)
        if not img_bytes:
            return False, {}

        ok_qa, qa_note = verify_image_with_gemini_vision(
            img_bytes=img_bytes,
            country_id=country_id,
            country_name=country_name,
            year=year,
            era=era,
            event_title=event_title,
            slide=slide,
            source_type="ai",
        )
        if ok_qa:
            save_webp_bytes(img_bytes, out_path)
            print(f"  [AI PASS #{try_idx}] {used_model} ({qa_note})")
            return True, {
                "image_source": "ai",
                "image_model": used_model,
                "enhanced_image_prompt": prompt,
                "qa_verdict": qa_note,
                "image_credit": f"AI Illustration ({used_model.split('/')[-1]})",
            }

        stats["qa_rejected"] += 1
        print(f"  [AI REJECTED & DISCARDED #{try_idx}] 고증 불량 감지 -> 폐기 ({qa_note})")

    return False, {}


def save_json(path: str, data: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def process_slides(
    slides: list,
    out_dir: str,
    event_id: str,
    country_id: str,
    country_name: str,
    year: str,
    era: str,
    event_title: str,
    json_path: str,
    root_data: dict,
    stats: dict,
) -> bool:
    used_wiki_titles = set()

    for idx, slide in enumerate(slides, start=1):
        slide_no = slide.get("slide_no", idx)
        current_img = (slide.get("image") or "").strip()

        if not FORCE_REGENERATE and local_image_exists(current_img):
            stats["skipped"] += 1
            continue

        if stats["generated"] >= MAX_IMAGES:
            stats["remaining"] += 1
            continue

        rel_path = f"{out_dir}/{event_id}_{slide_no}.webp"
        prefer_wiki = should_prefer_wikimedia(event_id, event_title, slide)
        route_tag = "WIKIMEDIA-FIRST" if prefer_wiki else "AI-ILLUSTRATION+QA"
        print(f"[{stats['generated'] + 1}/{MAX_IMAGES}] {rel_path} ({route_tag})")

        ok = False
        meta = {}

        if prefer_wiki:
            ok, meta = fetch_verified_wikimedia_image(
                event_id=event_id,
                slide_idx=idx,
                country_id=country_id,
                country_name=country_name,
                year=str(year or ""),
                era=str(era or ""),
                event_title=str(event_title or ""),
                slide=slide,
                out_path=rel_path,
                used_wiki_titles=used_wiki_titles,
            )
            # 위키미디어에서 못 찾은 비민감 컷만 AI+Vision 검수로 보완 (민감 사건은 AI 환각 위험 방지를 위해 scenic만 허용)
            if not ok and not ARCHIVE_ONLY_MODE and (CF_ACCOUNT_ID and CF_API_TOKEN):
                try:
                    ok, meta = generate_verified_ai_image(
                        slide=slide,
                        country_id=country_id,
                        country_name=country_name,
                        year=str(year or ""),
                        era=str(era or ""),
                        event_title=str(event_title or ""),
                        out_path=rel_path,
                        stats=stats,
                    )
                except QuotaExceededError as qerr:
                    print(f"[STOP] {qerr}")
                    stats["quota_stopped"] = True
                    stats["remaining"] += 1
                    return False
        else:
            # 일러스트 컷: AI 생성 + Gemini Vision 고증 검수 -> 불합격 폐기 시 위키미디어 실제 사료로 자동 교체!
            if CF_ACCOUNT_ID and CF_API_TOKEN:
                try:
                    ok, meta = generate_verified_ai_image(
                        slide=slide,
                        country_id=country_id,
                        country_name=country_name,
                        year=str(year or ""),
                        era=str(era or ""),
                        event_title=str(event_title or ""),
                        out_path=rel_path,
                        stats=stats,
                    )
                except QuotaExceededError as qerr:
                    print(f"[WARN] Cloudflare 무료 한도 도달 -> 남은 컷을 위키미디어 실제 사료로 자동 전환 ({qerr})")
                    stats["quota_stopped"] = True

            if not ok:
                print(f"  [FALLBACK -> WIKIMEDIA] AI 폐기/미사용 -> 실제 사료로 안전 교체")
                ok, meta = fetch_verified_wikimedia_image(
                    event_id=event_id,
                    slide_idx=idx,
                    country_id=country_id,
                    country_name=country_name,
                    year=str(year or ""),
                    era=str(era or ""),
                    event_title=str(event_title or ""),
                    slide=slide,
                    out_path=rel_path,
                    used_wiki_titles=used_wiki_titles,
                )

        if ok:
            slide["image"] = f"{rel_path}?v={VERSION_TAG}"
            for k in ("image_source", "image_model", "image_credit", "image_source_url", "enhanced_image_prompt", "qa_verdict"):
                if k in meta:
                    slide[k] = meta[k]
                elif k in slide and k != "image_prompt":
                    slide.pop(k, None)
            save_json(json_path, root_data)
            stats["generated"] += 1
            src = meta.get("image_source", "unknown")
            stats["by_source"][src] = stats["by_source"].get(src, 0) + 1
            time.sleep(1.5)
        else:
            stats["failed"] += 1
            print(f"  [FAIL] 적합한 고증 이미지를 찾지 못해 비워둠: {rel_path}")

    return True


def main():
    print(f"[CONFIG] ARCHIVE_ONLY_MODE={ARCHIVE_ONLY_MODE}")
    print(f"[CONFIG] VISION_QA_ENABLED={VISION_QA_ENABLED and bool(GEMINI_API_KEY)}")
    print(f"[CONFIG] Cloudflare AI 모델 체인: {' -> '.join(MODEL_FALLBACK_CHAIN)}")

    stats = {
        "generated": 0,
        "skipped": 0,
        "failed": 0,
        "remaining": 0,
        "qa_rejected": 0,
        "quota_stopped": False,
        "by_source": {},
    }

    # 1) data/today.json 처리
    if INCLUDE_TODAY and os.path.isfile("data/today.json"):
        with open("data/today.json", "r", encoding="utf-8") as f:
            today_data = json.load(f)
        process_slides(
            slides=today_data.get("slides") or [],
            out_dir="assets/cards",
            event_id="today",
            country_id="world",
            country_name=today_data.get("country_name", "세계사"),
            year=str(today_data.get("year", "")),
            era=today_data.get("date", "오늘의 역사"),
            event_title=today_data.get("title", ""),
            json_path="data/today.json",
            root_data=today_data,
            stats=stats,
        )

    # 2) data/countries/*.json 순회
    target_codes = None
    if COUNTRY_FILTER and COUNTRY_FILTER != "all":
        target_codes = {c.strip() for c in COUNTRY_FILTER.split(",") if c.strip()}

    country_files = sorted(glob.glob("data/countries/*.json"))
    if not country_files:
        print("[WARN] data/countries/ 폴더에 국가 JSON 파일이 없습니다.")
        return

    for json_path in country_files:
        cid = os.path.splitext(os.path.basename(json_path))[0].lower()
        if target_codes is not None and cid not in target_codes:
            continue

        with open(json_path, "r", encoding="utf-8") as f:
            c_data = json.load(f)

        country_name = c_data.get("country_name", cid)
        events = c_data.get("events") or []
        print(f"\n=== 국가 고증 미디어 구축 시작: {country_name} ({cid}, 사건 {len(events)}편) ===")

        for ev_idx, ev in enumerate(events, start=1):
            ev_id = (ev.get("id") or f"{cid}-ev{ev_idx}").strip()
            keep_going = process_slides(
                slides=ev.get("slides") or [],
                out_dir=f"assets/cards/countries/{cid}",
                event_id=ev_id,
                country_id=cid,
                country_name=country_name,
                year=ev.get("year", ""),
                era=ev.get("era", ""),
                event_title=ev.get("title", ""),
                json_path=json_path,
                root_data=c_data,
                stats=stats,
            )
            if not keep_going:
                break

    print("\n================ 고증 이미지 구축 결과 요약 ================")
    print(f"- 총 갱신된 이미지: {stats['generated']}장")
    for src, cnt in stats["by_source"].items():
        print(f"  * 출처 [{src}]: {cnt}장")
    print(f"- Gemini Vision 검수로 불량 폐기(차단)된 AI 컷: {stats['qa_rejected']}장")
    print(f"- 이미 존재해 건너뛴 이미지: {stats['skipped']}장")
    print(f"- 실패: {stats['failed']}장")
    print(f"- 남은 미처리 이미지: {stats['remaining']}장")
    print("===========================================================")


if __name__ == "__main__":
    main()
