import base64
import glob
import io
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
import requests
from PIL import Image

KST = timezone(timedelta(hours=9))
NOW = datetime.now(KST)
VERSION_TAG = NOW.strftime("%Y%m%d%H%M")

CF_ACCOUNT_ID = os.environ.get("CF_ACCOUNT_ID", "").strip()
CF_API_TOKEN = os.environ.get("CF_API_TOKEN", "").strip()
COUNTRY_FILTER = os.environ.get("COUNTRY_FILTER", "all").strip().lower()
MAX_IMAGES = int(os.environ.get("MAX_IMAGES", "100") or "100")
INCLUDE_TODAY = os.environ.get("INCLUDE_TODAY", "true").strip().lower() == "true"
FORCE_REGENERATE = os.environ.get("FORCE_REGENERATE", "false").strip().lower() == "true"

FLUX_MODEL = "@cf/black-forest-labs/flux-1-schnell"


class QuotaExceededError(Exception):
    """Cloudflare 일일 무료 할당량(Neurons) 소진 시 안전 중단용 예외"""


def local_image_exists(image_ref: str) -> bool:
    if not image_ref or image_ref.startswith("http://") or image_ref.startswith("https://"):
        return False
    clean_path = image_ref.split("?")[0].lstrip("/")
    return os.path.isfile(clean_path) and os.path.getsize(clean_path) > 512


def build_fallback_prompt(slide: dict, context_label: str) -> str:
    headline = slide.get("headline", "historical scene")
    style = slide.get("style", "cinematic")
    if style == "illustration":
        return (
            f"Historical scene representing {context_label}: {headline}, "
            "warm storybook editorial illustration, charming detail, soft lighting, no text"
        )
    return (
        f"Historical scene representing {context_label}: {headline}, "
        "historical cinematic film still, realistic period costume, dramatic lighting, no text"
    )


def generate_webp_with_flux(prompt: str, out_path: str) -> bool:
    url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/{FLUX_MODEL}"
    headers = {"Authorization": f"Bearer {CF_API_TOKEN}"}
    payload = {"prompt": prompt, "steps": 4}

    backoffs = [3, 8, 15]
    for attempt in range(len(backoffs) + 1):
        try:
            res = requests.post(url, headers=headers, json=payload, timeout=75)

            if res.status_code == 200:
                content_type = res.headers.get("content-type", "")
                if content_type.startswith("image/"):
                    img_bytes = res.content
                else:
                    body = res.json()
                    b64_img = body.get("result", {}).get("image")
                    if not b64_img:
                        print(f"[WARN] 응답에 이미지 데이터 없음: {str(body)[:200]}")
                        return False
                    img_bytes = base64.b64decode(b64_img)

                os.makedirs(os.path.dirname(out_path), exist_ok=True)
                img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
                img.thumbnail((800, 800))
                img.save(out_path, "WEBP", quality=78, method=6)
                return True

            err_snippet = res.text[:250].replace("\n", " ")
            err_lower = err_snippet.lower()

            # 인증 오류는 즉시 안내 후 중단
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

            if res.status_code in (429, 500, 502, 503, 504) and attempt < len(backoffs):
                wait_sec = backoffs[attempt]
                print(f"[RETRY] HTTP {res.status_code} ({out_path}) -> {wait_sec}초 후 재시도...")
                time.sleep(wait_sec)
                continue

            if res.status_code == 429:
                raise QuotaExceededError(f"연속 HTTP 429 한도 초과: {err_snippet}")

            print(f"[WARN] 생성 실패 HTTP {res.status_code} ({out_path}): {err_snippet}")
            return False

        except (requests.Timeout, requests.ConnectionError) as exc:
            if attempt < len(backoffs):
                wait_sec = backoffs[attempt]
                print(f"[RETRY] 네트워크 지연 ({exc}) -> {wait_sec}초 후 재시도...")
                time.sleep(wait_sec)
                continue
            print(f"[WARN] 네트워크 실패 ({out_path}): {exc}")
            return False

    return False


def save_json(path: str, data: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def process_slides(
    slides: list,
    out_dir: str,
    file_prefix: str,
    context_label: str,
    json_path: str,
    root_data: dict,
    stats: dict,
) -> bool:
    """슬라이드 목록을 순회하며 빈 이미지를 생성. 한도/최대 개수 도달 시 False 반환."""
    for idx, slide in enumerate(slides, start=1):
        slide_no = slide.get("slide_no", idx)
        current_img = (slide.get("image") or "").strip()

        if not FORCE_REGENERATE and local_image_exists(current_img):
            stats["skipped"] += 1
            continue

        if stats["generated"] >= MAX_IMAGES:
            stats["remaining"] += 1
            continue

        prompt = (slide.get("image_prompt") or "").strip()
        if not prompt:
            prompt = build_fallback_prompt(slide, context_label)

        rel_path = f"{out_dir}/{file_prefix}_{slide_no}.webp"
        print(f"[GEN {stats['generated'] + 1}/{MAX_IMAGES}] {rel_path}")

        try:
            ok = generate_webp_with_flux(prompt, rel_path)
        except QuotaExceededError as qerr:
            print(f"[STOP] {qerr}")
            stats["quota_stopped"] = True
            stats["remaining"] += 1
            return False

        if ok:
            slide["image"] = f"{rel_path}?v={VERSION_TAG}"
            save_json(json_path, root_data)
            stats["generated"] += 1
            # 무료 티어 분당 요청 제한 방지를 위한 짧은 간격
            time.sleep(1.2)
        else:
            stats["failed"] += 1

    return True


def main():
    if not CF_ACCOUNT_ID or not CF_API_TOKEN:
        print(
            "[ERROR] GitHub Secrets에 CF_ACCOUNT_ID 또는 CF_API_TOKEN이 등록되지 않았습니다.\n"
            "Settings -> Secrets and variables -> Actions에서 두 키를 먼저 등록해 주세요."
        )
        sys.exit(1)

    stats = {
        "generated": 0,
        "skipped": 0,
        "failed": 0,
        "remaining": 0,
        "quota_stopped": False,
    }

    # 1) 선택적으로 data/today.json 빈 이미지 먼저 채우기
    if INCLUDE_TODAY and os.path.isfile("data/today.json"):
        with open("data/today.json", "r", encoding="utf-8") as f:
            today_data = json.load(f)
        slides = today_data.get("slides") or []
        keep_going = process_slides(
            slides=slides,
            out_dir="assets/cards",
            file_prefix="today",
            context_label=today_data.get("title", "today history"),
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
        print(f"\n=== 국가 처리 시작: {country_name} ({cid}, 사건 {len(events)}편) ===")

        for ev_idx, ev in enumerate(events, start=1):
            ev_id = (ev.get("id") or f"{cid}-ev{ev_idx}").strip()
            slides = ev.get("slides") or []
            keep_going = process_slides(
                slides=slides,
                out_dir=f"assets/cards/countries/{cid}",
                file_prefix=ev_id,
                context_label=f"{country_name} {ev.get('title', '')}",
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
    if stats["quota_stopped"]:
        print("- 안내: Cloudflare 일일 무료 한도에 도달해 중단했습니다. 지금까지 만든 이미지는 모두 자동 커밋되며, 내일 다시 실행하면 이어서 생성됩니다.")
    print("================================================")


if __name__ == "__main__":
    main()
