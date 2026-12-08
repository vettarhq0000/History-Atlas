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
MAX_IMAGES = int(os.environ.get("MAX_IMAGES", "24") or "24")
INCLUDE_TODAY = os.environ.get("INCLUDE_TODAY", "true").strip().lower() == "true"
FORCE_REGENERATE = os.environ.get("FORCE_REGENERATE", "false").strip().lower() == "true"
ENHANCE_WITH_GEMINI = os.environ.get("ENHANCE_WITH_GEMINI", "true").strip().lower() == "true"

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

COUNTRY_HISTORICAL_GUIDES = {
    "kr": (
        "Strictly authentic Korean historical visual accuracy. "
        "Match the exact Korean era: "
        "Gojoseon Bronze Age (lute-shaped bronze daggers, northern granite table dolmens, hemp tunics); "
        "Three Kingdoms / Silla (Korean iron lamellar armor chal-gap, Silla gold ornaments, mountain stone fortresses); "
        "Joseon Dynasty (authentic Korean Hanbok, red royal Gonryongpo dragon robe with black winged Ikseongwan cap for kings, "
        "white/pastel Dopo coats with black translucent horsehair Gat hats for Joseon scholars, "
        "Gyeongbokgung palace wooden architecture with vibrant red-green-blue Dancheong eaves and gently curved paljak tiled roofs, "
        "flat-bottomed Korean Panokseon wooden warships); "
        "1919/Modern Korea (white cotton hanbok, Korean Independence movement streets, 1960s-1980s Seoul Han River bridges and stadium). "
        "STRICTLY EXCLUDE Chinese Qing pigtails/Manchu queues, Chinese tiered pagodas, Japanese kimono, Japanese samurai kabuto armor, or fantasy anime styling."
    ),
    "jp": (
        "Strictly authentic Japanese historical visual accuracy. "
        "Match the exact Japanese era: "
        "Kofun/Yamato (keyhole-shaped earthen mounds with moats, terracotta Haniwa figurines, ancient Japanese hemp/silk robes); "
        "Kamakura/Sengoku/Edo (authentic Japanese o-yoroi or tosei-gusoku samurai armor with crescent kabuto helmets and sashimono back banners, "
        "white-plastered castle towers with curved teal-copper roofs and stone ramparts, sliding shoji screens and tatami rooms); "
        "Meiji Restoration (distinctive blend of traditional kimono and 19th-century Victorian wool suits/bowler hats, early brick stations and steam locomotives); "
        "Post-war/1964 Showa (0-series white-and-blue Shinkansen bullet train, red-and-white Tokyo Tower, 1964 Tokyo Olympic stadium). "
        "STRICTLY EXCLUDE Chinese imperial costumes, Korean hanbok/gat hats, or fantasy sci-fi elements."
    ),
    "fr": (
        "Strictly authentic French historical visual accuracy. "
        "Match the exact French era: "
        "Frankish/Carolingian (early medieval wool tunics, stone abbeys, royal banners); "
        "1429 Hundred Years' War (15th-century French Gothic articulated steel plate armor, short-haired Joan of Arc holding a white linen standard, medieval stone ramparts of Orleans); "
        "1682 Louis XIV Baroque (Versailles Hall of Mirrors gilded moldings, crystal chandeliers, 17th-century powdered wigs and silk coats); "
        "1789 Revolution (18th-century Parisian cobblestone streets, sans-culottes attire, tricolor cockades, stone Bastille fortress); "
        "1889 Belle Epoque (wrought-iron lattice Eiffel Tower construction, late 19th-century Parisian coats and hats); "
        "1944/Modern France (Champs-Elysees Liberation crowds, Arc de Triomphe, TGV high-speed train, Seine River). "
        "STRICTLY EXCLUDE anachronistic modern clothing in historical eras."
    ),
    "eg": (
        "Strictly authentic Egyptian historical visual accuracy. "
        "Match the exact Egyptian era: "
        "Early Dynastic / Old Kingdom (King Narmer wearing the unified red-and-white pschent double crown, linen shendyt kilts, "
        "Giza Great Pyramids clad in smooth gleaming white Tura limestone with golden electrum capstones—not ruined blocks when newly built, "
        "Nile papyrus reed boats and wooden felucca sailboats, mudbrick Memphis); "
        "New Kingdom (golden funerary treasures of Tutankhamun, colossal rock-cut Abu Simbel statues of Ramesses II, ancient wooden war chariots); "
        "Ptolemaic Alexandria (Hellenistic-Egyptian marble palace, Pharos lighthouse, scrolls in Great Library); "
        "1799/Modern Egypt (French bicorne-hat soldiers unearthing dark granodiorite Rosetta Stone, 1869 steamships crossing Suez Canal, 1956 Alexandria celebration). "
        "STRICTLY EXCLUDE fantasy sci-fi glowing pyramids or anachronistic medieval/Roman gear in Old Kingdom scenes."
    ),
}

DEFAULT_HISTORICAL_GUIDE = (
    "Strictly authentic historical accuracy matching the exact century, region, clothing, ethnicity, "
    "architecture, and everyday props of the era. Exclude modern anachronisms, fantasy elements, and any text."
)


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


def build_rule_based_prompt(slide: dict, country_id: str, context_label: str) -> str:
    base = (slide.get("image_prompt") or "").strip()
    if not base:
        base = f"Historical scene of {context_label}: {slide.get('headline', '')}"
    style = slide.get("style", "cinematic")
    style_tail = (
        "Warm museum-grade storybook editorial gouache and ink illustration, soft natural lighting, refined period detail, 16:10 horizontal composition, zero text, no letters, no watermark."
        if style == "illustration"
        else "Photorealistic 35mm historical epic film still, natural cinematic lighting, authentic fabric and architectural textures, 16:10 wide horizontal composition, zero text, no letters, no watermark."
    )
    guide = COUNTRY_HISTORICAL_GUIDES.get(country_id, DEFAULT_HISTORICAL_GUIDE)
    return f"{base}. {guide} {style_tail}"


def enhance_historical_prompt_with_gemini(
    slide: dict,
    country_id: str,
    country_name: str,
    year: str,
    era: str,
    event_title: str,
) -> str:
    """Gemini 2.5 Flash 무료 텍스트 API로 시대·국가 고증을 보강한 FLUX 전용 영문 프롬프트 생성"""
    cached = (slide.get("enhanced_image_prompt") or "").strip()
    if cached and not FORCE_REGENERATE:
        return cached

    if not (ENHANCE_WITH_GEMINI and GEMINI_API_KEY):
        return build_rule_based_prompt(slide, country_id, f"{country_name} {year} {event_title}")

    style = slide.get("style", "cinematic")
    guide = COUNTRY_HISTORICAL_GUIDES.get(country_id, DEFAULT_HISTORICAL_GUIDE)
    style_directive = (
        "STYLE: Warm, museum-grade historical storybook editorial illustration in refined gouache and delicate ink linework, harmonious warm palette, historically faithful silhouettes and architecture, 16:10 widescreen framing."
        if style == "illustration"
        else "STYLE: Photorealistic 35mm historical epic film still shot on cinema lens, authentic period textiles, weathered stone/wood textures, natural atmospheric lighting, historically accurate ethnicity and attire, 16:10 widescreen framing."
    )

    meta_prompt = f"""You are a museum historical art director writing a single English image generation prompt for FLUX.1-dev.

[Historical Scene Context]
- Country / Culture: {country_name} (code: {country_id})
- Year / Era: {year} ({era})
- Event: {event_title}
- Slide Headline: {slide.get('headline', '')}
- Slide Story: {strip_markup(slide.get('body', ''))}
- Original Draft Prompt: {slide.get('image_prompt', '')}

[Mandatory Historical Authenticity Rules]
{guide}

[Mandatory Art Direction]
{style_directive}

[Output Instructions]
1. Write ONE rich, vivid, concrete English paragraph (75 to 110 words) optimized for FLUX.1-dev.
2. Explicitly describe foreground subjects, historically exact clothing/headgear/weapons/tools, authentic architecture/landscape, lighting, and camera angle.
3. Keep the subject framed cleanly for a 16:10 horizontal card (avoid cutting off heads or roofs).
4. Include strict visual purity at the end: no text, no letters, no calligraphy words, no signs, no watermarks, no modern artifacts.
5. Output ONLY the final English prompt text with no markdown, no quotes, and no explanation."""

    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": meta_prompt}]}],
        "generationConfig": {"temperature": 0.45, "maxOutputTokens": 260},
    }

    backoffs = [4, 10, 20]
    for attempt in range(len(backoffs) + 1):
        try:
            res = requests.post(url, json=payload, timeout=35)
            if res.status_code == 200:
                data = res.json()
                text = (
                    data.get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [{}])[0]
                    .get("text", "")
                    .strip()
                )
                text = re.sub(r"^[\"']+|[\"']+$", "", text).replace("\n", " ").strip()
                text = re.sub(r"\s+", " ", text)
                if len(text) >= 40:
                    return text
                break

            if res.status_code in (429, 500, 502, 503, 504) and attempt < len(backoffs):
                wait_sec = backoffs[attempt]
                print(f"[GEMINI RETRY] HTTP {res.status_code} -> {wait_sec}초 후 재시도...")
                time.sleep(wait_sec)
                continue

            print(f"[GEMINI WARN] HTTP {res.status_code}: {res.text[:160]}")
            break
        except Exception as exc:
            if attempt < len(backoffs):
                time.sleep(backoffs[attempt])
                continue
            print(f"[GEMINI WARN] 프롬프트 보강 실패, 규칙 기반 보강으로 대체: {exc}")
            break

    return build_rule_based_prompt(slide, country_id, f"{country_name} {year} {event_title}")


def build_cf_payloads_for_model(model_id: str, prompt: str) -> list:
    """모델별 Cloudflare Workers AI 파라미터 규격(1차 고품질 -> 2차 호환용)"""
    lower = model_id.lower()
    if "flux-1-schnell" in lower:
        return [
            {"prompt": prompt, "steps": 8},
            {"prompt": prompt, "steps": 4},
        ]
    if "flux-1-dev" in lower:
        return [
            {"prompt": prompt, "num_steps": 20, "guidance": 3.5, "width": 1024, "height": 640},
            {"prompt": prompt, "steps": 20, "guidance": 3.5},
            {"prompt": prompt, "prompt_only_fallback": False, "num_steps": 16},
        ]
    if "lucid-origin" in lower:
        return [
            {"prompt": prompt, "num_steps": 20, "guidance": 4.5, "width": 1024, "height": 640},
            {"prompt": prompt, "num_steps": 20},
        ]
    return [
        {"prompt": prompt, "num_steps": 20, "width": 1024, "height": 640},
        {"prompt": prompt},
    ]


def save_webp_bytes(img_bytes: bytes, out_path: str) -> None:
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    # 16:10 카드 영역에 최적화된 선명도 유지
    img.thumbnail((960, 960), Image.Resampling.LANCZOS)
    img.save(out_path, "WEBP", quality=82, method=6)


def generate_webp_with_cloudflare(prompt: str, out_path: str) -> tuple[bool, str]:
    """FLUX.1-dev 우선 호출 + 스키마/모델 미지원 시 자동 폴백 체인 실행"""
    headers = {"Authorization": f"Bearer {CF_API_TOKEN}"}

    for model_id in MODEL_FALLBACK_CHAIN:
        if model_id in UNAVAILABLE_MODELS:
            continue

        url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/{model_id}"
        payload_variants = build_cf_payloads_for_model(model_id, prompt)
        backoffs = [4, 10, 18]

        for variant in payload_variants:
            clean_payload = {k: v for k, v in variant.items() if k != "prompt_only_fallback"}
            model_missing = False
            schema_rejected = False

            for attempt in range(len(backoffs) + 1):
                try:
                    res = requests.post(url, headers=headers, json=clean_payload, timeout=110)

                    if res.status_code == 200:
                        content_type = res.headers.get("content-type", "")
                        if content_type.startswith("image/"):
                            img_bytes = res.content
                        else:
                            body = res.json()
                            b64_img = body.get("result", {}).get("image")
                            if not b64_img:
                                print(f"[WARN] 응답에 이미지 없음 ({model_id}): {str(body)[:180]}")
                                break
                            img_bytes = base64.b64decode(b64_img)

                        save_webp_bytes(img_bytes, out_path)
                        return True, model_id

                    err_snippet = res.text[:260].replace("\n", " ")
                    err_lower = err_snippet.lower()

                    if res.status_code in (401, 403):
                        raise RuntimeError(
                            f"Cloudflare 인증 오류 (HTTP {res.status_code}). "
                            f"CF_ACCOUNT_ID 또는 CF_API_TOKEN(Workers AI 권한)을 확인하세요: {err_snippet}"
                        )

                    # 일일 무료 할당량(Neurons) 소진 감지
                    if res.status_code == 429 and any(
                        k in err_lower for k in ("neuron", "daily", "quota", "limit exceeded", "free tier")
                    ):
                        raise QuotaExceededError(f"Cloudflare 일일 무료 한도 도달: {err_snippet}")

                    # 모델 자체가 계정에 없거나 미지원인 경우
                    if res.status_code == 404 or any(
                        k in err_lower for k in ("no such model", "not found", "invalid model", "does not exist")
                    ):
                        print(f"[MODEL FALLBACK] {model_id} 미지원 -> 다음 모델로 자동 전환 ({err_snippet})")
                        UNAVAILABLE_MODELS.add(model_id)
                        model_missing = True
                        break

                    # 파라미터 스키마 오류(400)는 다음 payload variant 시도
                    if res.status_code == 400:
                        print(f"[PAYLOAD RETRY] {model_id} HTTP 400 -> 호환 파라미터로 재시도 ({err_snippet})")
                        schema_rejected = True
                        break

                    if res.status_code in (429, 500, 502, 503, 504) and attempt < len(backoffs):
                        wait_sec = backoffs[attempt]
                        print(f"[RETRY] {model_id} HTTP {res.status_code} ({out_path}) -> {wait_sec}초 후 재시도...")
                        time.sleep(wait_sec)
                        continue

                    if res.status_code == 429:
                        raise QuotaExceededError(f"연속 HTTP 429 한도 초과: {err_snippet}")

                    print(f"[WARN] {model_id} 실패 HTTP {res.status_code}: {err_snippet}")
                    break

                except (requests.Timeout, requests.ConnectionError) as exc:
                    if attempt < len(backoffs):
                        wait_sec = backoffs[attempt]
                        print(f"[RETRY] 네트워크 지연 ({exc}) -> {wait_sec}초 후 재시도...")
                        time.sleep(wait_sec)
                        continue
                    print(f"[WARN] 네트워크 실패 ({model_id}, {out_path}): {exc}")
                    break

            if model_missing:
                break
            if not schema_rejected:
                # 스키마 오류가 아닌 일반 실패면 다음 폴백 모델로 이동
                break

    return False, ""


def save_json(path: str, data: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def process_slides(
    slides: list,
    out_dir: str,
    file_prefix: str,
    country_id: str,
    country_name: str,
    year: str,
    era: str,
    event_title: str,
    json_path: str,
    root_data: dict,
    stats: dict,
) -> bool:
    for idx, slide in enumerate(slides, start=1):
        slide_no = slide.get("slide_no", idx)
        current_img = (slide.get("image") or "").strip()

        if not FORCE_REGENERATE and local_image_exists(current_img):
            stats["skipped"] += 1
            continue

        if stats["generated"] >= MAX_IMAGES:
            stats["remaining"] += 1
            continue

        enhanced_prompt = enhance_historical_prompt_with_gemini(
            slide=slide,
            country_id=country_id,
            country_name=country_name,
            year=str(year or ""),
            era=str(era or ""),
            event_title=str(event_title or ""),
        )

        rel_path = f"{out_dir}/{file_prefix}_{slide_no}.webp"
        print(f"[GEN {stats['generated'] + 1}/{MAX_IMAGES}] {rel_path}")

        try:
            ok, used_model = generate_webp_with_cloudflare(enhanced_prompt, rel_path)
        except QuotaExceededError as qerr:
            print(f"[STOP] {qerr}")
            stats["quota_stopped"] = True
            stats["remaining"] += 1
            return False

        if ok:
            slide["image"] = f"{rel_path}?v={VERSION_TAG}"
            slide["enhanced_image_prompt"] = enhanced_prompt
            slide["image_model"] = used_model
            save_json(json_path, root_data)
            stats["generated"] += 1
            stats["models_used"][used_model] = stats["models_used"].get(used_model, 0) + 1
            # Gemini 무료 티어 RPM 및 Cloudflare 안정화 간격
            time.sleep(2.5)
        else:
            stats["failed"] += 1

    return True


def main():
    if not CF_ACCOUNT_ID or not CF_API_TOKEN:
        print(
            "[ERROR] GitHub Secrets에 CF_ACCOUNT_ID 또는 CF_API_TOKEN이 등록되지 않았습니다.\n"
            "Settings -> Secrets and variables -> Actions에서 키를 먼저 등록해 주세요."
        )
        sys.exit(1)

    print(f"[CONFIG] 우선 이미지 모델: {PRIMARY_IMAGE_MODEL}")
    print(f"[CONFIG] 폴백 체인: {' -> '.join(MODEL_FALLBACK_CHAIN)}")
    print(
        f"[CONFIG] Gemini 고증 프롬프트 보강: "
        f"{'ON (gemini-2.5-flash)' if (ENHANCE_WITH_GEMINI and GEMINI_API_KEY) else 'OFF (규칙 기반 보강)'}"
    )

    stats = {
        "generated": 0,
        "skipped": 0,
        "failed": 0,
        "remaining": 0,
        "quota_stopped": False,
        "models_used": {},
    }

    # 1) data/today.json 처리
    if INCLUDE_TODAY and os.path.isfile("data/today.json"):
        with open("data/today.json", "r", encoding="utf-8") as f:
            today_data = json.load(f)
        keep_going = process_slides(
            slides=today_data.get("slides") or [],
            out_dir="assets/cards",
            file_prefix="today",
            country_id="world",
            country_name=today_data.get("country_name", "세계사"),
            year=str(today_data.get("year", "")),
            era=today_data.get("date", "오늘의 역사"),
            event_title=today_data.get("title", ""),
            json_path="data/today.json",
            root_data=today_data,
            stats=stats,
        )
        if not keep_going:
            print_summary(stats)
            return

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
        print(f"\n=== 국가 고증 이미지 생성 시작: {country_name} ({cid}, 사건 {len(events)}편) ===")

        for ev_idx, ev in enumerate(events, start=1):
            ev_id = (ev.get("id") or f"{cid}-ev{ev_idx}").strip()
            keep_going = process_slides(
                slides=ev.get("slides") or [],
                out_dir=f"assets/cards/countries/{cid}",
                file_prefix=ev_id,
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
                print_summary(stats)
                return

    print_summary(stats)


def print_summary(stats: dict) -> None:
    print("\n================ 실행 결과 요약 ================")
    print(f"- 새로 생성된 이미지: {stats['generated']}장")
    print(f"- 이미 존재해 건너뛴 이미지: {stats['skipped']}장")
    print(f"- 실패: {stats['failed']}장")
    print(f"- 남은 미생성 이미지(이번 실행 기준): {stats['remaining']}장")
    if stats["models_used"]:
        print("- 사용된 이미지 모델:")
        for m, cnt in stats["models_used"].items():
            print(f"  * {m}: {cnt}장")
    if stats["quota_stopped"]:
        print(
            "- 안내: Cloudflare 일일 무료 한도에 도달해 중단했습니다. "
            "지금까지 완성된 고증 이미지는 모두 자동 커밋되며, 내일 다시 실행하면 남은 장면부터 이어집니다."
        )
    print("================================================")


if __name__ == "__main__":
    main()
