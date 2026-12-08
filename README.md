# 🧭 히스토리 아틀라스 (History Atlas)

0원 서버리스(GitHub Pages + GitHub Actions)로 운영하는 3D 지구본·디오라마 오픈소스 역사 대백과 베이스 프로젝트입니다.

## 📁 포함된 파일 구조
- `index.html` : 3D 지구본 + 4개국 아이소메트릭 디오라마(`GLTFLoader` 자동 정규화·폴백 포함) + 스와이프 바텀시트 + 가로 스와이프 카드뉴스 뷰어
- `data/manifest.json` : 국가 목록·좌표·3D 모델 경로 마스터 파일
- `data/today.json` : 오늘의 역사 초기 샘플 (자동화 실행 시 매일 자동 갱신)
- `data/countries/*.json` : 대한민국·일본·프랑스·이집트 초기 카드뉴스 샘플
- `.github/workflows/daily_update.yml` : 매일 한국시간 00:10 자동 업데이트 + 수동 실행 워크플로우
- `scripts/generate_daily.py` : 위키피디아 수집 + Gemini 카드뉴스 작성 + Cloudflare FLUX 이미지 생성 스크립트
- `assets/models/` : ImageFX + TRELLIS.2로 만든 `kr.glb`, `jp.glb`, `fr.glb`, `eg.glb`를 넣는 폴더 (넣기만 하면 자동 적용)

## 🚀 5분 만에 배포 & 자동화 켜기
1. GitHub에서 새 **Public** 레포지토리(`history-atlas`) 생성 후, 압축 해제한 파일들을 그대로 업로드합니다.
2. `Settings` → `Pages` → Source를 `Deploy from a branch`, Branch를 `main` / `/ (root)`로 저장합니다.
3. `Settings` → `Secrets and variables` → `Actions` → `New repository secret`에서 아래 키를 등록합니다.
   - `GEMINI_API_KEY` (필수: Google AI Studio 무료 키)
   - `CF_ACCOUNT_ID` (선택: Cloudflare 계정 ID — 이미지 AI 자동 생성용)
   - `CF_API_TOKEN` (선택: Cloudflare Workers AI 토큰 — 이미지 AI 자동 생성용)
4. `Actions` 탭 → `Daily History CardNews Auto-Update` → `Run workflow`를 눌러 첫 자동 생성을 테스트합니다.
