import base64
import glob
import io
import json
import os
import re
import shutil
import time
from datetime import datetime, timedelta, timezone
import requests
from PIL import Image

KST = timezone(timedelta(hours=9))
NOW = datetime.now(KST)
VERSION_TAG = NOW.strftime("%Y%m%d%H%M")

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
COUNTRY_FILTER = os.environ.get("COUNTRY_FILTER", "all").strip().lower()
MAX_IMAGES = int(os.environ.get("MAX_IMAGES", "0") or "0")  # 0 = 전체 국가 무제한 완료
INCLUDE_TODAY = os.environ.get("INCLUDE_TODAY", "true").strip().lower() == "true"
FORCE_REGENERATE = os.environ.get("FORCE_REGENERATE", "true").strip().lower() == "true"
STRICT_MIN_SCORE = int(os.environ.get("STRICT_MIN_SCORE", "7") or "7")
VISION_QUOTA_EXHAUSTED = False

WIKI_HEADERS = {
    "User-Agent": "HistoryAtlasBot/3.0 (https://github.com/history-atlas; educational-open-encyclopedia)"
}

# =====================================================================
# 4개국 24편 96슬라이드 1:1 정밀 매핑 테이블
# - en_articles / ko_articles: 위키백과 문서에 검증 등재된 대표 사료 이미지 직접 추출
# - queries: 위키미디어 공용 정밀 검색어 (intitle 우선 + 일반 검색)
# - visual_target: Gemini Vision이 슬라이드 설명과 대조할 핵심 시각 요소
# (향후 추가되는 새 국가·사건은 Gemini 2.5 Flash가 슬라이드 본문을 분석해 동일 구조로 자동 추출)
# =====================================================================
SLIDE_SPECS = {
    # ===================== 대한민국 (KR) =====================
    "kr-2333bc_1": {
        "en_articles": ["Dangun", "Paektu Mountain", "Gojoseon"],
        "ko_articles": ["단군", "단군 신화", "백두산"],
        "queries": ["Dangun portrait painting Korea", "Baekdu Mountain Heaven Lake", "Chonji Baekdu Mountain"],
        "visual_target": "단군 초상화·단군신화 관련 사료 또는 백두산 천지 풍경",
    },
    "kr-2333bc_2": {
        "en_articles": ["Liaoning bronze dagger culture", "Gochang, Hwasun and Ganghwa Dolmen Sites"],
        "ko_articles": ["비파형 동검", "고인돌"],
        "queries": ["Lute-shaped bronze dagger Korea", "Gojoseon bronze dagger", "Ganghwa dolmen Korea", "Gochang dolmen"],
        "visual_target": "비파형 동검 유물 사진 또는 한반도 북방식 고인돌(지석묘)",
    },
    "kr-2333bc_3": {
        "en_articles": ["Gojoseon", "Mumun pottery period"],
        "ko_articles": ["고조선", "고조선의 8조법"],
        "queries": ["Bronze mirror Korea Gojoseon National Museum", "Gojoseon bronze artifacts National Museum of Korea", "Hwasun dolmen"],
        "visual_target": "고조선 청동기 유물(거친무늬거울, 청동 유물, 고대 토기 등 박물관 소장품)",
    },
    "kr-2333bc_4": {
        "en_articles": ["Wiman Joseon", "Paektu Mountain", "Gaecheonjeol"],
        "ko_articles": ["위만조선", "개천절", "백두산"],
        "queries": ["Mount Paektu Heaven Lake sunrise", "Chamseongdan Ganghwa Korea", "Manisan Chamseongdan"],
        "visual_target": "백두산 천지 또는 강화도 마니산 참성단(개천절 제천 유적)",
    },
    "kr-676_1": {
        "en_articles": ["Silla–Tang War", "Munmu of Silla", "Silla"],
        "ko_articles": ["나당전쟁", "문무왕", "신라"],
        "queries": ["Silla gold crown National Museum of Korea", "Gyeongju Silla royal tomb", "Gyeongju Wolseong"],
        "visual_target": "신라 왕권·신라 유물(금관, 경주 왕릉, 석조 유적)",
    },
    "kr-676_2": {
        "en_articles": ["Three Kingdoms of Korea", "Silla", "Baekje"],
        "ko_articles": ["삼국 시대", "사비성", "부소산성"],
        "queries": ["Busosanseong Buyeo Baekje", "Silla armor helmet National Museum of Korea", "Gyeongju Cheomseongdae"],
        "visual_target": "삼국시대 성곽(부소산성 등) 또는 신라·고구려·백제 고대 갑옷·무기 유물",
    },
    "kr-676_3": {
        "en_articles": ["Battle of Maeso", "Silla–Tang War", "Unified Silla"],
        "ko_articles": ["매소성 전투", "기벌포 해전", "통일 신라"],
        "queries": ["Bulguksa Gyeongju Unified Silla", "Donggung Palace Wolji Gyeongju", "Seokguram Gyeongju"],
        "visual_target": "통일신라의 대표 유적(경주 월지·불국사 등) 또는 나당전쟁 관련 성곽·유적",
    },
    "kr-676_4": {
        "en_articles": ["Tomb of King Munmu", "Munmu of Silla"],
        "ko_articles": ["문무대왕릉", "대왕암"],
        "queries": ["Tomb of King Munmu Daewangam Gyeongju", "Daewangam underwater tomb Gyeongju"],
        "visual_target": "경주 앞바다의 수중릉 문무대왕릉(대왕암) 실제 사진",
    },
    "kr-1443_1": {
        "en_articles": ["Sejong the Great"],
        "ko_articles": ["세종", "세종대왕"],
        "queries": ["Statue of King Sejong Gwanghwamun", "King Sejong the Great portrait"],
        "visual_target": "세종대왕 초상화(표준영정) 또는 광화문 세종대왕 동상",
    },
    "kr-1443_2": {
        "en_articles": ["Hunminjeongeum Haerye", "Hunminjeongeum"],
        "ko_articles": ["훈민정음 해례본", "훈민정음"],
        "queries": ["Hunminjeongeum Haerye", "Hunminjeongeum manuscript page"],
        "visual_target": "훈민정음 해례본 실제 고문서 페이지 사진",
    },
    "kr-1443_3": {
        "en_articles": ["Geunjeongjeon", "Gyeongbokgung"],
        "ko_articles": ["근정전", "경복궁"],
        "queries": ["Geunjeongjeon Hall Gyeongbokgung interior throne", "Geunjeongjeon Gyeongbokgung Seoul"],
        "visual_target": "경복궁 근정전 외관 또는 근정전 내부 어좌(일월오봉도)",
    },
    "kr-1443_4": {
        "en_articles": ["Hangul", "Hunminjeongeum"],
        "ko_articles": ["훈민정음 언해", "한글"],
        "queries": ["Hunminjeongeum Eonhae", "National Hangeul Museum Seoul", "Gyeonghoeru Gyeongbokgung"],
        "visual_target": "훈민정음 언해본 고문서 또는 한글 관련 박물관·경복궁 풍경",
    },
    "kr-1592_1": {
        "en_articles": ["Panokseon", "Imjin War", "Yi Sun-sin"],
        "ko_articles": ["판옥선", "임진왜란"],
        "queries": ["Panokseon Korean warship", "Joseon navy Panokseon model", "Yi Sun-sin statue Seoul"],
        "visual_target": "조선 수군 판옥선 모형/기록화 또는 이순신 장군 관련 사료",
    },
    "kr-1592_2": {
        "en_articles": ["Battle of Hansan Island", "Hansando"],
        "ko_articles": ["한산도 대첩", "한산도"],
        "queries": ["Hansando Island Tongyeong sea", "Tongyeong sea islands Korea", "Jeseungdang Hansando"],
        "visual_target": "통영 한산도 앞바다 다도해 풍경 또는 한산도 제승당",
    },
    "kr-1592_3": {
        "en_articles": ["Turtle ship", "Battle of Hansan Island"],
        "ko_articles": ["거북선", "한산도 대첩"],
        "queries": ["Turtle ship Geobukseon replica Korea", "Geobukseon Tongyeong", "Battle of Hansando painting"],
        "visual_target": "거북선(귀선) 복원선 또는 한산도 대첩 해전 기록화",
    },
    "kr-1592_4": {
        "en_articles": ["Yi Sun-sin", "Nanjung Ilgi"],
        "ko_articles": ["이순신", "난중일기", "제승당"],
        "queries": ["Nanjung Ilgi Yi Sun-sin diary", "Hyeonchungsa Asan Yi Sun-sin", "Tongyeong Hansando sunset"],
        "visual_target": "이순신 장군 난중일기, 현충사, 또는 한산도 바다 풍경",
    },
    "kr-1919_1": {
        "en_articles": ["March 1st Movement", "Tapgol Park"],
        "ko_articles": ["3·1 운동", "탑골공원"],
        "queries": ["March 1st Movement 1919 Korea", "Tapgol Park Palgakjeong Seoul", "Declaration of Independence 1919 Korea"],
        "visual_target": "1919년 3·1 운동 당시 만세 시위 기록 사진, 독립선언서, 또는 서울 탑골공원 팔각정",
    },
    "kr-1919_2": {
        "en_articles": ["Yu Gwan-sun", "March 1st Movement"],
        "ko_articles": ["유관순", "데니 태극기", "진관사 태극기"],
        "queries": ["Yu Gwan-sun portrait 1919", "Denny Taegeukgi", "Jingwansa Taegeukgi", "March 1st Movement protest 1919"],
        "visual_target": "유관순 열사 사진, 데니 태극기/진관사 태극기 실물 유물, 또는 1919년 만세 시위 사진",
    },
    "kr-1919_3": {
        "en_articles": ["Provisional Government of the Republic of Korea"],
        "ko_articles": ["대한민국 임시정부", "대한민국 임시정부 청사"],
        "queries": ["Provisional Government of the Republic of Korea Shanghai 1919", "Provisional Government of Korea members Shanghai"],
        "visual_target": "1919년 상하이 대한민국 임시정부 요인 단체 사진 또는 상하이 임시정부 청사",
    },
    "kr-1919_4": {
        "en_articles": ["Dongnimmun", "Seodaemun Prison"],
        "ko_articles": ["독립문", "서대문형무소"],
        "queries": ["Independence Gate Dongnimmun Seoul", "Seodaemun Prison History Hall Seoul"],
        "visual_target": "서울 독립문 또는 서대문형무소 역사관 실제 사진",
    },
    "kr-1988_1": {
        "en_articles": ["Miracle on the Han River", "Seoul"],
        "ko_articles": ["한강의 기적", "6·25 전쟁"],
        "queries": ["Seoul 1950s 1960s reconstruction street", "Han River Bridge Seoul historical photo"],
        "visual_target": "1950~60년대 서울 거리 또는 한강 다리 건설·재건 당시 흑백/컬러 기록 사진",
    },
    "kr-1988_2": {
        "en_articles": ["Gyeongbu Expressway", "Miracle on the Han River", "POSCO"],
        "ko_articles": ["경부고속도로", "포항제철소"],
        "queries": ["Gyeongbu Expressway Korea", "Ulsan shipyard Korea", "Silicon wafer semiconductor chip"],
        "visual_target": "경부고속도로, 한국 조선소/제철소, 또는 반도체 웨이퍼 사진",
    },
    "kr-1988_3": {
        "en_articles": ["1988 Summer Olympics", "Seoul Olympic Stadium"],
        "ko_articles": ["1988년 하계 올림픽", "서울올림픽주경기장"],
        "queries": ["1988 Summer Olympics Seoul opening ceremony", "Seoul Olympic Stadium Jamsil 1988"],
        "visual_target": "1988 서울올림픽 개막식 또는 잠실 올림픽 주경기장 사진",
    },
    "kr-1988_4": {
        "en_articles": ["Seoul", "N Seoul Tower", "Lotte World Tower"],
        "ko_articles": ["서울특별시", "N서울타워", "롯데월드타워"],
        "queries": ["Seoul skyline Han River sunset", "N Seoul Tower Lotte World Tower skyline"],
        "visual_target": "한강과 N서울타워·롯데월드타워가 어우러진 현대 서울 파노라마 야경/전경",
    },

    # ===================== 일본 (JP) =====================
    "jp-300_1": {
        "en_articles": ["Daisen Kofun", "Kofun"],
        "ko_articles": ["다이센 고분", "전방후원분"],
        "queries": ["Daisenryo Kofun Sakai aerial", "Nintoku-tenno-ryo Kofun aerial"],
        "visual_target": "오사카 사카이시 열쇠구멍 모양 다이센 고분(전방후원분) 항공 사진",
    },
    "jp-300_2": {
        "en_articles": ["Sue ware", "Kofun period", "Toraijin"],
        "ko_articles": ["스에키", "고훈 시대"],
        "queries": ["Sue ware pottery Kofun Tokyo National Museum", "Kofun period armor sword museum Japan"],
        "visual_target": "고분 시대 스에키 토기 또는 고대 일본 철기·도래인 문화 유물",
    },
    "jp-300_3": {
        "en_articles": ["Hōryū-ji", "Prince Shōtoku", "Asuka period"],
        "ko_articles": ["호류지", "아스카 시대"],
        "queries": ["Horyu-ji temple Kondo pagoda Nara", "Horyuji Nara Japan"],
        "visual_target": "나라 호류지(법륭사) 목조 전각 및 오층목탑 실제 사진",
    },
    "jp-300_4": {
        "en_articles": ["Haniwa"],
        "ko_articles": ["하니와"],
        "queries": ["Haniwa terracotta figurine Tokyo National Museum", "Haniwa dancing people Kofun"],
        "visual_target": "고분 시대 흙인형 하니와(춤추는 사람, 말, 무사 등) 박물관 실물 사진",
    },
    "jp-1192_1": {
        "en_articles": ["Battle of Dan-no-ura", "Genpei War"],
        "ko_articles": ["단노우라 전투", "겐페이 전쟁"],
        "queries": ["Battle of Dan-no-ura folding screen painting", "Genpei War emaki painting"],
        "visual_target": "단노우라 해전 또는 겐페이 전쟁 병풍화/에마키(일본 전통 기록화)",
    },
    "jp-1192_2": {
        "en_articles": ["Minamoto no Yoritomo", "Kamakura shogunate"],
        "ko_articles": ["미나모토노 요리토모", "가마쿠라 막부"],
        "queries": ["Minamoto no Yoritomo portrait Jingo-ji", "Tsurugaoka Hachimangu Kamakura"],
        "visual_target": "미나모토노 요리토모 초상화 또는 가마쿠라 쓰루가오카 하치만구 신사",
    },
    "jp-1192_3": {
        "en_articles": ["Mongol invasions of Japan", "Mōko Shūrai Ekotoba"],
        "ko_articles": ["여몽연합군의 일본 원정"],
        "queries": ["Moko Shurai Ekotoba samurai Mongol", "Mongol invasion Japan scroll painting"],
        "visual_target": "몽골 침략 그림두루마리(모코 슈라이 에코토바) 실제 역사 기록화",
    },
    "jp-1192_4": {
        "en_articles": ["Kōtoku-in", "Kamakura"],
        "ko_articles": ["고토쿠인", "가마쿠라 대불"],
        "queries": ["Great Buddha Kotoku-in Kamakura Japan", "Kamakura Daibutsu"],
        "visual_target": "가마쿠라 고토쿠인 대불 실제 사진",
    },
    "jp-1600_1": {
        "en_articles": ["Battle of Sekigahara"],
        "ko_articles": ["세키가하라 전투"],
        "queries": ["Battle of Sekigahara folding screen", "Sekigahara Gifu battlefield Japan"],
        "visual_target": "세키가하라 전투 병풍화(세키가하라 합전도 병풍) 실제 사료",
    },
    "jp-1600_2": {
        "en_articles": ["Ishida Mitsunari", "Samurai"],
        "ko_articles": ["이시다 미쓰나리", "사무라이"],
        "queries": ["Ishida Mitsunari portrait", "Sengoku samurai armor museum Japan"],
        "visual_target": "이시다 미쓰나리 초상화 또는 전국시대 사무라이 갑옷(도세이구소쿠)",
    },
    "jp-1600_3": {
        "en_articles": ["Tokugawa Ieyasu", "Battle of Sekigahara"],
        "ko_articles": ["도쿠가와 이에야스"],
        "queries": ["Tokugawa Ieyasu portrait Kano Tan'yu", "Tokugawa Ieyasu armor museum"],
        "visual_target": "도쿠가와 이에야스 초상화 또는 도쿠가와 이에야스 갑옷 유물",
    },
    "jp-1600_4": {
        "en_articles": ["Osaka Castle", "Edo period"],
        "ko_articles": ["오사카성", "에도 막부"],
        "queries": ["Osaka Castle tenshukaku cherry blossom", "Edo-zu byobu folding screen Tokyo"],
        "visual_target": "오사카성 천수각 실제 사진 또는 에도 시대 도시 병풍화",
    },
    "jp-1868_1": {
        "en_articles": ["Black Ships", "Perry Expedition"],
        "ko_articles": ["흑선 내항"],
        "queries": ["Black Ships Perry Expedition Japanese woodblock print", "Kurofune 1854 Japanese print"],
        "visual_target": "1853~54년 페리 제독 흑선(구로후네) 당시 일본 목판화 기록",
    },
    "jp-1868_2": {
        "en_articles": ["Sakamoto Ryōma", "Satchō Alliance"],
        "ko_articles": ["사카모토 료마", "삿초 동맹"],
        "queries": ["Sakamoto Ryoma photograph", "Tokugawa Yoshinobu photograph"],
        "visual_target": "사카모토 료마 실제 역사 사진 또는 대정봉환 관련 사료",
    },
    "jp-1868_3": {
        "en_articles": ["Meiji Restoration", "Rail transport in Japan"],
        "ko_articles": ["메이지 유신", "신바시역"],
        "queries": ["Steam train Yokohama 1872 Hiroshige III woodblock print", "Meiji railway Shimbashi Yokohama print"],
        "visual_target": "1872년 신바시~요코하마 첫 증기기관차 개통 당시 메이지 우키요에 판화/사진",
    },
    "jp-1868_4": {
        "en_articles": ["Tonkatsu", "Japanese curry", "Yōshoku"],
        "ko_articles": ["돈가스", "일본 카레"],
        "queries": ["Tonkatsu Japanese pork cutlet", "Japanese curry rice Kare Raisu", "Ginza bricktown Meiji print"],
        "visual_target": "돈가스·일본식 카레라이스 또는 메이지 시대 긴자 양식 거리 풍경",
    },
    "jp-1945_1": {
        "en_articles": ["Surrender of Japan", "Jewel Voice Broadcast"],
        "ko_articles": ["일본의 항복", "옥음방송"],
        "queries": ["Japanese people listening to Hirohito surrender radio 1945", "Surrender of Japan USS Missouri 1945"],
        "visual_target": "1945년 8월 15일 라디오 방송을 듣는 일본 시민들 또는 일본 항복 역사 사진",
    },
    "jp-1945_2": {
        "en_articles": ["Occupation of Japan", "Women's suffrage in Japan"],
        "ko_articles": ["연합군 점령하 일본"],
        "queries": ["Japanese women voting 1946 election", "Postwar Tokyo street 1946 1947"],
        "visual_target": "1946년 일본 여성 첫 투표 사진 또는 전후 도쿄 재건 거리 기록 사진",
    },
    "jp-1945_3": {
        "en_articles": ["Constitution of Japan", "National Diet Building"],
        "ko_articles": ["일본국 헌법", "국회의사당 (일본)"],
        "queries": ["National Diet Building Tokyo Japan", "Promulgation of Constitution of Japan 1946"],
        "visual_target": "일본 도쿄 국회의사당 또는 1946~47년 일본국 헌법 공포 기록 사진",
    },
    "jp-1945_4": {
        "en_articles": ["Tokyo Tower"],
        "ko_articles": ["도쿄 타워"],
        "queries": ["Tokyo Tower construction 1958", "Tokyo Tower sunset cityscape Japan"],
        "visual_target": "1958년 도쿄타워 건설 당시 사진 또는 도쿄타워 전경",
    },
    "jp-1964_1": {
        "en_articles": ["0 Series Shinkansen", "Tōkaidō Shinkansen"],
        "ko_articles": ["신칸센 0계 전동차", "도카이도 신칸센"],
        "queries": ["0 Series Shinkansen bullet train", "Tokaido Shinkansen 1964 Mount Fuji"],
        "visual_target": "1964년 0계 신칸센(둥근 흰색·파란색 초대 고속열차) 실제 사진",
    },
    "jp-1964_2": {
        "en_articles": ["1964 Summer Olympics", "National Stadium (Tokyo, 1958)"],
        "ko_articles": ["1964년 하계 올림픽"],
        "queries": ["1964 Summer Olympics Tokyo opening ceremony", "1964 Tokyo Olympics stadium"],
        "visual_target": "1964 도쿄 올림픽 개막식 또는 국립경기장 기록 사진",
    },
    "jp-1964_3": {
        "en_articles": ["Walkman", "Japanese economic miracle"],
        "ko_articles": ["워크맨", "일본의 고도경제성장"],
        "queries": ["Sony Walkman TPS-L2", "Ginza Tokyo 1980s neon street"],
        "visual_target": "소니 워크맨(TPS-L2) 실물 사진 또는 1980년대 도쿄 도심 사진",
    },
    "jp-1964_4": {
        "en_articles": ["Tokyo", "Shibuya Crossing"],
        "ko_articles": ["도쿄도", "시부야 스크램블 교차로"],
        "queries": ["Tokyo skyline Mount Fuji Shinkansen", "Shibuya Crossing Tokyo modern"],
        "visual_target": "후지산과 신칸센, 또는 전통과 현대가 공존하는 오늘날 도쿄 풍경",
    },

    # ===================== 프랑스 (FR) =====================
    "fr-481_1": {
        "en_articles": ["Clovis I", "Baptism of Clovis"],
        "ko_articles": ["클로비스 1세", "프랑크 왕국"],
        "queries": ["Baptism of Clovis Reims painting", "Clovis I king of the Franks painting"],
        "visual_target": "클로비스 1세의 랭스 세례 또는 프랑크 왕국 건국 역사 명화",
    },
    "fr-481_2": {
        "en_articles": ["Charlemagne"],
        "ko_articles": ["카롤루스 대제"],
        "queries": ["Charlemagne Albrecht Durer portrait", "Coronation of Charlemagne Raphael"],
        "visual_target": "샤를마뉴(카롤루스 대제) 초상화(뒤러) 또는 황제 대관식 명화",
    },
    "fr-481_3": {
        "en_articles": ["Treaty of Verdun", "Carolingian Empire"],
        "ko_articles": ["베르됭 조약"],
        "queries": ["Treaty of Verdun 843 painting", "Aachen Cathedral Palatine Chapel Charlemagne"],
        "visual_target": "843년 베르됭 조약 중세 사료·명화 또는 카롤링거 아헨 대성당",
    },
    "fr-481_4": {
        "en_articles": ["Île de la Cité", "Notre-Dame de Paris"],
        "ko_articles": ["시테섬", "노트르담 드 파리"],
        "queries": ["Ile de la Cite Notre-Dame de Paris Seine", "Notre-Dame de Paris Seine river"],
        "visual_target": "센강 한가운데 시테섬과 노트르담 대성당 전경 사진",
    },
    "fr-1429_1": {
        "en_articles": ["Siege of Orléans", "Hundred Years' War"],
        "ko_articles": ["오를레앙 포위전", "백년 전쟁"],
        "queries": ["Siege of Orleans 1429 manuscript painting", "Hundred Years War illuminated manuscript"],
        "visual_target": "1429년 오를레앙 공성전 또는 백년전쟁 중세 세밀화·역사 명화",
    },
    "fr-1429_2": {
        "en_articles": ["Joan of Arc", "Charles VII of France"],
        "ko_articles": ["잔 다르크", "샤를 7세"],
        "queries": ["Joan of Arc Chinon Charles VII painting", "Joan of Arc Ingres coronation Reims"],
        "visual_target": "왕세자 샤를을 알현하거나 랭스 대관식에 선 잔 다르크 역사 명화",
    },
    "fr-1429_3": {
        "en_articles": ["Joan of Arc", "Siege of Orléans"],
        "ko_articles": ["잔 다르크"],
        "queries": ["Joan of Arc at the Siege of Orleans Jules Eugene Lenepveu", "Joan of Arc white banner battle painting"],
        "visual_target": "갑옷을 입고 하얀 깃발을 들고 오를레앙으로 돌격하는 잔 다르크 명화(르뇌뵈 등)",
    },
    "fr-1429_4": {
        "en_articles": ["Statue of Joan of Arc (Paris)", "Joan of Arc"],
        "ko_articles": ["잔 다르크"],
        "queries": ["Statue of Joan of Arc Place des Pyramides Paris", "Joan of Arc golden equestrian statue Paris"],
        "visual_target": "파리 피라미드 광장의 황금빛 잔 다르크 기마상 실제 사진",
    },
    "fr-1682_1": {
        "en_articles": ["Hall of Mirrors", "Palace of Versailles"],
        "ko_articles": ["거울의 방", "베르사유궁"],
        "queries": ["Hall of Mirrors Palace of Versailles", "Palace of Versailles facade courtyard"],
        "visual_target": "베르사유 궁전 거울의 방 또는 베르사유 궁전 외관 사진",
    },
    "fr-1682_2": {
        "en_articles": ["Louis XIV"],
        "ko_articles": ["루이 14세"],
        "queries": ["Louis XIV Hyacinthe Rigaud 1701", "Versailles palace court party painting Louis XIV"],
        "visual_target": "이아생트 리고가 그린 태양왕 루이 14세 초상화 또는 베르사유 궁정 연회 명화",
    },
    "fr-1682_3": {
        "en_articles": ["Louis XIV", "Ballet de cour", "Palace of Versailles"],
        "ko_articles": ["루이 14세", "베르사유궁"],
        "queries": ["Louis XIV Ballet de la Nuit Apollo", "Royal Opera of Versailles interior"],
        "visual_target": "태양왕 발레 의상(밤의 발레) 사료 또는 베르사유 왕립 오페라 극장 내부",
    },
    "fr-1682_4": {
        "en_articles": ["Gardens of Versailles", "Palace of Versailles"],
        "ko_articles": ["베르사유 정원"],
        "queries": ["Gardens of Versailles Grand Canal fountains", "Versailles Gardens aerial view"],
        "visual_target": "베르사유 궁전 정원과 대운하·분수 전경 실제 사진",
    },
    "fr-1789_1": {
        "en_articles": ["French Revolution", "Estates General of 1789"],
        "ko_articles": ["프랑스 혁명"],
        "queries": ["Estates General 1789 Versailles painting", "French Revolution Paris 1789 crowd painting"],
        "visual_target": "1789년 프랑스 대혁명 직전 파리 시민 또는 삼부회 역사 명화",
    },
    "fr-1789_2": {
        "en_articles": ["Storming of the Bastille"],
        "ko_articles": ["바스티유 습격"],
        "queries": ["Prise de la Bastille Jean-Pierre Houel", "Storming of the Bastille 1789 painting"],
        "visual_target": "1789년 7월 14일 바스티유 감옥 습격 명화(장피에르 우엘 등)",
    },
    "fr-1789_3": {
        "en_articles": ["Declaration of the Rights of Man and of the Citizen", "Louis XVI"],
        "ko_articles": ["인간과 시민의 권리선언", "루이 16세"],
        "queries": ["Declaration of the Rights of Man and of the Citizen 1789 painting", "Louis XVI portrait Callet"],
        "visual_target": "1789년 인간과 시민의 권리 선언 원본 그림 또는 루이 16세 초상화",
    },
    "fr-1789_4": {
        "en_articles": ["Pont de la Concorde", "Bastille Day"],
        "ko_articles": ["콩코르드 다리", "프랑스 혁명 기념일"],
        "queries": ["Pont de la Concorde Paris Seine", "Bastille Day fireworks Eiffel Tower Paris"],
        "visual_target": "바스티유 돌로 지어진 파리 센강 콩코르드 다리 또는 7월 14일 파리 불꽃놀이",
    },
    "fr-1889_1": {
        "en_articles": ["Exposition Universelle (1889)", "Eiffel Tower"],
        "ko_articles": ["1889년 파리 만국 박람회", "에펠탑"],
        "queries": ["Exposition Universelle 1889 Eiffel Tower Paris", "Eiffel Tower 1889 Champ de Mars"],
        "visual_target": "1889년 파리 만국박람회 당시 에펠탑 기록 사진 또는 당시 일러스트",
    },
    "fr-1889_2": {
        "en_articles": ["Eiffel Tower"],
        "ko_articles": ["에펠탑"],
        "queries": ["Construction of the Eiffel Tower 1888", "Eiffel Tower under construction 1887 1888"],
        "visual_target": "1888년 에펠탑 철골 조립 공사 당시 실제 역사 사진",
    },
    "fr-1889_3": {
        "en_articles": ["Gustave Eiffel", "Eiffel Tower"],
        "ko_articles": ["귀스타브 에펠"],
        "queries": ["Gustave Eiffel portrait", "Eiffel Tower radio antenna 1914"],
        "visual_target": "귀스타브 에펠 초상 사진 또는 에펠탑 꼭대기 무선 통신 안테나 역사 사진",
    },
    "fr-1889_4": {
        "en_articles": ["Eiffel Tower", "Bateaux Mouches"],
        "ko_articles": ["에펠탑", "바토무슈"],
        "queries": ["Eiffel Tower Seine River Bateaux Mouches Paris", "Eiffel Tower blue sky Paris"],
        "visual_target": "파란 하늘 아래 에펠탑과 센강 바토무슈 유람선 실제 사진",
    },
    "fr-1944_1": {
        "en_articles": ["Liberation of Paris", "Charles de Gaulle"],
        "ko_articles": ["파리 해방", "샤를 드골"],
        "queries": ["Liberation of Paris August 1944 Champs-Elysees", "Charles de Gaulle Champs-Elysees 1944"],
        "visual_target": "1944년 8월 파리 해방 당시 샹젤리제 거리의 드골 장군과 환호하는 시민 사진",
    },
    "fr-1944_2": {
        "en_articles": ["Schuman Declaration", "European Union"],
        "ko_articles": ["쉬망 선언", "유럽 연합"],
        "queries": ["Robert Schuman 1950 declaration", "European Parliament Strasbourg"],
        "visual_target": "로베르 쉬망 또는 스트라스부르 유럽의회 사진",
    },
    "fr-1944_3": {
        "en_articles": ["TGV", "Airbus"],
        "ko_articles": ["TGV"],
        "queries": ["TGV high speed train France", "TGV Sud-Est orange 1981"],
        "visual_target": "프랑스 고속철도 TGV 열차 실제 사진",
    },
    "fr-1944_4": {
        "en_articles": ["2024 Summer Olympics", "Paris"],
        "ko_articles": ["2024년 하계 올림픽", "파리 (프랑스)"],
        "queries": ["Paris Seine River twilight Eiffel Tower", "Arc de Triomphe Champs-Elysees Paris"],
        "visual_target": "현대 파리 센강·에펠탑 또는 개선문 전경 사진",
    },

    # ===================== 이집트 (EG) =====================
    "eg-3100bc_1": {
        "en_articles": ["Nile", "Upper and Lower Egypt"],
        "ko_articles": ["나일강", "상이집트와 하이집트"],
        "queries": ["Nile River valley green desert Egypt", "Nile River Aswan palm trees Egypt"],
        "visual_target": "사막 사이로 푸르게 흐르는 이집트 나일강 계곡 풍경 사진",
    },
    "eg-3100bc_2": {
        "en_articles": ["Narmer Palette", "Narmer"],
        "ko_articles": ["나르메르의 팔레트", "나르메르"],
        "queries": ["Narmer Palette Cairo Museum", "Narmer Palette front back"],
        "visual_target": "카이로 박물관 소장 '나르메르의 팔레트' 돌판 실물 유물 사진",
    },
    "eg-3100bc_3": {
        "en_articles": ["Pschent", "Memphis, Egypt"],
        "ko_articles": ["프쉥트", "멤피스 (이집트)"],
        "queries": ["Pharaoh double crown Pschent statue Egypt", "Memphis Egypt ancient ruins statue"],
        "visual_target": "이중 왕관(프쉥트)을 쓴 파라오 석상 또는 고대 멤피스 유적 사진",
    },
    "eg-3100bc_4": {
        "en_articles": ["Papyrus", "Egyptian calendar"],
        "ko_articles": ["파피루스", "이집트력"],
        "queries": ["Ancient Egyptian papyrus Book of the Dead", "Papyrus plant Nile Egypt"],
        "visual_target": "고대 이집트 파피루스 두루마리 문서(사자의 서 등) 실물 유물 사진",
    },
    "eg-2560bc_1": {
        "en_articles": ["Great Pyramid of Giza"],
        "ko_articles": ["기자의 대피라미드"],
        "queries": ["Great Pyramid of Giza Khufu", "Giza Pyramid Complex Egypt"],
        "visual_target": "이집트 기자의 쿠푸왕 대피라미드 실제 사진",
    },
    "eg-2560bc_2": {
        "en_articles": ["Ancient Egyptian cuisine", "Giza pyramid complex"],
        "ko_articles": ["고대 이집트"],
        "queries": ["Ancient Egyptian tomb painting baking bread beer", "Ancient Egyptian wooden model bakery brewery museum"],
        "visual_target": "빵을 굽고 맥주를 빚는 고대 이집트 벽화 또는 박물관 노동자 목조 모형 유물",
    },
    "eg-2560bc_3": {
        "en_articles": ["Pyramid of Khafre", "Felucca"],
        "ko_articles": ["카프레의 피라미드", "펠루카"],
        "queries": ["Pyramid of Khafre limestone casing top Giza", "Felucca sailboat Nile River Egypt"],
        "visual_target": "꼭대기에 하얀 석회암 외벽이 남은 피라미드 또는 나일강 펠루카 돛단배 사진",
    },
    "eg-2560bc_4": {
        "en_articles": ["Great Sphinx of Giza"],
        "ko_articles": ["기자의 대스핑크스"],
        "queries": ["Great Sphinx of Giza and Great Pyramid", "Sphinx Giza Egypt"],
        "visual_target": "대스핑크스와 뒤쪽 기자 피라미드가 함께 보이는 실제 사진",
    },
    "eg-1279bc_1": {
        "en_articles": ["Mask of Tutankhamun", "Tutankhamun"],
        "ko_articles": ["투탕카멘의 황금 가면", "투탕카멘"],
        "queries": ["Mask of Tutankhamun Cairo Museum", "Howard Carter Tutankhamun tomb 1922"],
        "visual_target": "투탕카멘의 순금 황금 마스크 실물 유물 또는 1922년 하워드 카터 발굴 사진",
    },
    "eg-1279bc_2": {
        "en_articles": ["Abu Simbel", "Ramesses II"],
        "ko_articles": ["아부 심벨 신전", "람세스 2세"],
        "queries": ["Abu Simbel Great Temple Ramesses II", "Abu Simbel colossal statues Egypt"],
        "visual_target": "바위산을 깎아 만든 아부심벨 대선전 람세스 2세 거대 석상 4기 사진",
    },
    "eg-1279bc_3": {
        "en_articles": ["Egyptian–Hittite peace treaty", "Battle of Kadesh"],
        "ko_articles": ["카데시 전투", "이집트-히타이트 평화 조약"],
        "queries": ["Treaty of Kadesh clay tablet Istanbul", "Battle of Kadesh Ramesses II chariot relief"],
        "visual_target": "인류 최초 평화조약 카데시 점토판 유물 또는 람세스 2세 전차 부조",
    },
    "eg-1279bc_4": {
        "en_articles": ["Ramesses II", "Luxor Temple"],
        "ko_articles": ["람세스 2세", "룩소르 신전"],
        "queries": ["Luxor Temple Ramesses II statues", "Ramesses II statue Memphis Egypt"],
        "visual_target": "람세스 2세 석상 또는 룩소르 신전 전경 사진",
    },
    "eg-30bc_1": {
        "en_articles": ["Cleopatra"],
        "ko_articles": ["클레오파트라 7세"],
        "queries": ["Cleopatra VII bust Altes Museum Berlin", "Cleopatra and Caesar Jean-Leon Gerome painting"],
        "visual_target": "클레오파트라 7세 고대 흉상 또는 카펫에서 나온 클레오파트라와 카이사르 명화(제롬)",
    },
    "eg-30bc_2": {
        "en_articles": ["Lighthouse of Alexandria", "Ptolemaic Kingdom"],
        "ko_articles": ["알렉산드리아의 등대"],
        "queries": ["Lighthouse of Alexandria illustration", "Dendera temple Cleopatra relief Egypt"],
        "visual_target": "알렉산드리아 파로스 등대 복원도/판화 또는 덴데라 신전 클레오파트라 부조",
    },
    "eg-30bc_3": {
        "en_articles": ["Battle of Actium"],
        "ko_articles": ["악티움 해전"],
        "queries": ["Battle of Actium Lorenzo Castro painting", "Battle of Actium 31 BC"],
        "visual_target": "기원전 31년 악티움 해전 역사 명화(로렌초 카스트로 등)",
    },
    "eg-30bc_4": {
        "en_articles": ["Library of Alexandria", "Bibliotheca Alexandrina"],
        "ko_articles": ["알렉산드리아 도서관", "신 알렉산드리아 도서관"],
        "queries": ["Bibliotheca Alexandrina Egypt", "Great Library of Alexandria engraving"],
        "visual_target": "신 알렉산드리아 도서관 실제 사진 또는 고대 알렉산드리아 대도서관 역사 판화",
    },
    "eg-1799_1": {
        "en_articles": ["Rosetta Stone"],
        "ko_articles": ["로제타석"],
        "queries": ["Rosetta Stone British Museum", "Rosetta Stone inscription close up"],
        "visual_target": "대영박물관 소장 검은 화강암 로제타석 실물 유물 사진",
    },
    "eg-1799_2": {
        "en_articles": ["Jean-François Champollion", "Thomas Young (scientist)"],
        "ko_articles": ["장프랑수아 샹폴리옹"],
        "queries": ["Jean-Francois Champollion portrait Leon Cogniet", "Egyptian hieroglyphs cartouche"],
        "visual_target": "장프랑수아 샹폴리옹 초상화 또는 이집트 상형문자 카르투슈 사진",
    },
    "eg-1799_3": {
        "en_articles": ["Decipherment of Egyptian hieroglyphs", "Jean-François Champollion"],
        "ko_articles": ["이집트 상형문자 해독"],
        "queries": ["Champollion Lettre a M Dacier hieroglyphs", "Rosetta Stone hieroglyphs script"],
        "visual_target": "샹폴리옹 상형문자 해독표 원고 또는 로제타석 상형문자·그리스어 비문 근접 사진",
    },
    "eg-1799_4": {
        "en_articles": ["Karnak", "Egyptian hieroglyphs"],
        "ko_articles": ["카르나크 신전", "이집트 신성문자"],
        "queries": ["Karnak Temple Great Hypostyle Hall hieroglyphs", "Egyptian hieroglyphs carved temple wall Luxor"],
        "visual_target": "상형문자가 가득 새겨진 이집트 카르나크/룩소르 신전 기둥·벽면 사진",
    },
    "eg-1956_1": {
        "en_articles": ["Suez Canal"],
        "ko_articles": ["수에즈 운하"],
        "queries": ["Opening of the Suez Canal 1869 ships", "Suez Canal 1869 Port Said photograph"],
        "visual_target": "1869년 수에즈 운하 개통 당시 증기선 행렬 기록 사진/판화",
    },
    "eg-1956_2": {
        "en_articles": ["Suez Canal"],
        "ko_articles": ["수에즈 운하"],
        "queries": ["Suez Canal aerial view ships desert", "Suez Canal Egypt ship"],
        "visual_target": "사막 사이를 가로지르는 수에즈 운하와 통과 선박 사진",
    },
    "eg-1956_3": {
        "en_articles": ["Suez Crisis", "Gamal Abdel Nasser"],
        "ko_articles": ["수에즈 위기", "가말 압델 나세르"],
        "queries": ["Gamal Abdel Nasser 1956 Alexandria speech", "Gamal Abdel Nasser portrait Egypt"],
        "visual_target": "1956년 가말 압델 나세르 대통령 연설 또는 수에즈 운하 국유화 당시 기록 사진",
    },
    "eg-1956_4": {
        "en_articles": ["2021 Suez Canal obstruction", "Grand Egyptian Museum"],
        "ko_articles": ["2021년 수에즈 운하 마비 사고", "대이집트 박물관"],
        "queries": ["Ever Given Suez Canal 2021", "Grand Egyptian Museum Giza Cairo", "Cairo skyline Pyramids sunset"],
        "visual_target": "수에즈 운하 대형 컨테이너선(에버기븐호 등) 또는 대이집트 박물관·현대 카이로 전경",
    },
}


def is_verified_wikimedia_slide(slide: dict) -> bool:
    """기존 AI 이미지(flux/lucid 또는 출처 미표기)는 FORCE_REGENERATE=false여도 절대 건너뛰지 않음"""
    image_ref = (slide.get("image") or "").strip()
    if not image_ref or image_ref.startswith("http://") or image_ref.startswith("https://"):
        return False
    if slide.get("image_source") != "wikimedia":
        return False
    if slide.get("image_model") != "wikimedia-commons-verified":
        return False
    clean_path = image_ref.split("?")[0].lstrip("/")
    return os.path.isfile(clean_path) and os.path.getsize(clean_path) > 512


def strip_markup(text: str) -> str:
    text = re.sub(r"~~(.*?)~~", r"\1", text or "")
    text = re.sub(r"\*\*(.*?)\*\*", r"\1", text)
    return text.strip()


def clean_html_text(raw: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw or "")).strip()[:140]


def save_webp_bytes(img_bytes: bytes, out_path: str, max_dim: int = 960) -> None:
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    img.save(out_path, "WEBP", quality=82, method=6)


def is_valid_archival_file(title: str, info: dict, allow_historic_flag: bool = False) -> bool:
    """아이콘·지도·도표·안내판·저해상도·비정상 비율 파일 사전 차단"""
    lower_t = (title or "").lower()
    mime = (info.get("mime") or "").lower()
    if mime not in ("image/jpeg", "image/png", "image/webp", "image/tiff"):
        return False

    bad_tokens = (
        ".svg", ".pdf", ".djvu", ".ogg", ".webm", ".ogv", ".gif", ".tif.pdf",
        "icon", "logo", "symbol", "coat_of_arms", "coat of arms", "emblem", "seal_of",
        "locator_map", "blank_map", "location_map", "map_of", "diagram", "chart", "graph",
        "wikibooks", "commons-logo", "question_book", "signature", "autograph",
        "plaque", "signboard", "info_sign", "information_board", "gravestone", "headstone",
        "cemetery", "qr_code", "barcode", "stub", "disambig", "ambox", "edit-clear",
        "flag_of_", "flag map", "naval_ensign", "roundel",
    )
    if allow_historic_flag and any(k in lower_t for k in ("taegeukgi", "denny", "jingwansa")):
        pass
    elif any(tok in lower_t for tok in bad_tokens):
        return False

    w = info.get("width") or 0
    h = info.get("height") or 0
    if w < 420 or h < 260:
        return False
    ratio = w / max(1, h)
    return 0.55 <= ratio <= 2.8


def extract_metadata_info(title: str, info: dict) -> dict | None:
    thumb_url = info.get("thumburl") or info.get("url")
    if not thumb_url:
        return None
    meta = info.get("extmetadata") or {}
    return {
        "title": title,
        "thumb_url": thumb_url,
        "page_url": info.get("descriptionurl", ""),
        "artist": clean_html_text((meta.get("Artist") or {}).get("value", "")),
        "license": clean_html_text((meta.get("LicenseShortName") or {}).get("value", "Wikimedia Commons")),
        "description": clean_html_text((meta.get("ImageDescription") or {}).get("value", "")),
        "categories": clean_html_text((meta.get("Categories") or {}).get("value", "")),
        "width": info.get("width") or 0,
        "height": info.get("height") or 0,
    }


def fetch_wikipedia_article_images(
    article_title: str, lang: str = "en", limit: int = 5, allow_historic_flag: bool = False
) -> list[dict]:
    """
    위키백과 문서에 사람이 직접 엄선해 넣은 대표 이미지(pageimage)와 본문 삽화 추출.
    Commons 단순 텍스트 검색보다 엉뚱한 사진이 섞일 확률이 극도로 낮음.
    """
    if not article_title:
        return []

    api_url = f"https://{lang}.wikipedia.org/w/api.php"
    file_titles = []

    # 1) 문서 대표 이미지(pageimage) + 본문 images 목록 조회
    try:
        res = requests.get(
            api_url,
            params={
                "action": "query",
                "format": "json",
                "redirects": 1,
                "titles": article_title,
                "prop": "pageimages|images",
                "piprop": "name",
                "imlimit": 12,
            },
            headers=WIKI_HEADERS,
            timeout=15,
        )
        if res.status_code != 200:
            return []
        pages = res.json().get("query", {}).get("pages") or {}
        for p in pages.values():
            if p.get("missing") is not None:
                continue
            lead_img = p.get("pageimage")
            if lead_img:
                file_titles.append(f"File:{lead_img}")
            for im in (p.get("images") or []):
                t = im.get("title", "")
                if t and t not in file_titles:
                    # 한국어 위키는 '파일:' 접두어를 'File:'로 정규화
                    norm_t = re.sub(r"^파일:", "File:", t)
                    if norm_t not in file_titles:
                        file_titles.append(norm_t)
    except Exception:
        return []

    if not file_titles:
        return []

    # 2) 파일명 사전 필터 후 Wikimedia Commons(우선) 및 로컬 위키에서 imageinfo 조회
    filtered_titles = []
    for ft in file_titles:
        low = ft.lower()
        if low.endswith((".svg", ".ogg", ".webm", ".gif", ".pdf", ".djvu")):
            continue
        if any(x in low for x in ("commons-logo", "wikibooks", "ambox", "question_book", "icon", "flag_of_")):
            continue
        filtered_titles.append(ft)
        if len(filtered_titles) >= 8:
            break

    if not filtered_titles:
        return []

    results = []
    for endpoint in ("https://commons.wikimedia.org/w/api.php", api_url):
        try:
            r2 = requests.get(
                endpoint,
                params={
                    "action": "query",
                    "format": "json",
                    "titles": "|".join(filtered_titles),
                    "prop": "imageinfo",
                    "iiprop": "url|size|mime|extmetadata",
                    "iiurlwidth": 960,
                },
                headers=WIKI_HEADERS,
                timeout=18,
            )
            if r2.status_code != 200:
                continue
            pages2 = r2.json().get("query", {}).get("pages") or {}
            # 원래 위키백과 배치 순서(대표 이미지 우선) 보존
            order_map = {t.replace("_", " ").lower(): i for i, t in enumerate(filtered_titles)}
            for p in sorted(pages2.values(), key=lambda x: order_map.get(x.get("title", "").replace("_", " ").lower(), 99)):
                title = p.get("title", "")
                infos = p.get("imageinfo") or []
                if not infos or not is_valid_archival_file(title, infos[0], allow_historic_flag=allow_historic_flag):
                    continue
                item = extract_metadata_info(title, infos[0])
                if item and not any(x["title"] == item["title"] for x in results):
                    item["origin_boost"] = 3.0 if order_map.get(title.replace("_", " ").lower(), 99) == 0 else 1.5
                    results.append(item)
                    if len(results) >= limit:
                        return results
        except Exception:
            continue
    return results


def search_wikimedia_commons(
    query: str, limit: int = 6, intitle_mode: bool = False, allow_historic_flag: bool = False
) -> list[dict]:
    if not query:
        return []
    url = "https://commons.wikimedia.org/w/api.php"
    if intitle_mode:
        # 주요 단어 2~3개로 파일 제목 직접 매칭 (뜬금없는 본문 언급 파일 차단)
        tokens = [w for w in re.findall(r"[A-Za-z0-9-]+", query) if len(w) >= 3][:3]
        if not tokens:
            return []
        search_expr = " ".join(f'intitle:"{t}"' for t in tokens) + " filetype:bitmap"
    else:
        search_expr = f"{query} filetype:bitmap"

    try:
        res = requests.get(
            url,
            params={
                "action": "query",
                "format": "json",
                "generator": "search",
                "gsrnamespace": 6,
                "gsrsearch": search_expr,
                "gsrlimit": limit,
                "prop": "imageinfo",
                "iiprop": "url|size|mime|extmetadata",
                "iiurlwidth": 960,
            },
            headers=WIKI_HEADERS,
            timeout=20,
        )
        if res.status_code != 200:
            return []
        pages = res.json().get("query", {}).get("pages") or {}
    except Exception:
        return []

    out = []
    for p in sorted(pages.values(), key=lambda x: x.get("index", 999)):
        title = p.get("title", "")
        infos = p.get("imageinfo") or []
        if not infos or not is_valid_archival_file(title, infos[0], allow_historic_flag=allow_historic_flag):
            continue
        item = extract_metadata_info(title, infos[0])
        if item:
            item["origin_boost"] = 1.2 if intitle_mode else 0.5
            out.append(item)
    return out


def extract_dynamic_spec_with_gemini(
    country_name: str,
    year: str,
    era: str,
    event_title: str,
    slide: dict,
    avoid_queries: list[str] | None = None,
) -> dict:
    """
    신규 추가 국가·사건 또는 1차 매칭 실패(재검색) 시,
    Gemini 2.5 Flash가 슬라이드 본문 키워드를 분석해 위키백과 문서명과 공용 검색어를 정밀 추출.
    """
    fallback_spec = {
        "en_articles": [],
        "ko_articles": [],
        "queries": [f"{country_name} {year} {event_title}"],
        "visual_target": f"{country_name} {year} {slide.get('headline', '')}",
    }
    if not GEMINI_API_KEY:
        return fallback_spec

    avoid_note = ""
    if avoid_queries:
        avoid_note = f"\nPrevious queries that returned poor/unrelated results (DO NOT repeat these): {', '.join(avoid_queries)}"

    prompt = f"""You are a museum archivist finding an EXACT historically accurate Wikimedia Commons / Wikipedia photograph, painting, or artifact for a history card slide.

[Slide Explanation]
- Country: {country_name}
- Year / Era: {year} ({era})
- Event: {event_title}
- Headline: {slide.get('headline', '')}
- Story: {strip_markup(slide.get('body', ''))}
- TMI: {strip_markup(slide.get('tmi', ''))}{avoid_note}

Return ONLY valid JSON matching this schema:
{{
  "en_articles": ["1 to 2 exact English Wikipedia article titles depicting the concrete subject of THIS slide"],
  "ko_articles": ["1 to 2 exact Korean Wikipedia article titles for THIS slide"],
  "queries": ["2 to 3 crisp English Wikimedia Commons search queries (3-5 concrete nouns each, e.g. monument/artifact/painting/person name)"],
  "visual_target": "한 줄 한국어 설명: 이 슬라이드와 정확히 일치하려면 사진 속에 무엇이 반드시 보여야 하는지"
}}"""

    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    try:
        res = requests.post(
            url,
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2, "maxOutputTokens": 260},
            },
            timeout=30,
        )
        if res.status_code == 200:
            raw = res.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
            if raw.startswith("```"):
                raw = raw.split("```")[1]
                if raw.startswith("json"):
                    raw = raw[4:]
            parsed = json.loads(raw.strip())
            if isinstance(parsed, dict) and (parsed.get("queries") or parsed.get("en_articles")):
                return {
                    "en_articles": list(parsed.get("en_articles") or [])[:2],
                    "ko_articles": list(parsed.get("ko_articles") or [])[:2],
                    "queries": list(parsed.get("queries") or [])[:3],
                    "visual_target": str(parsed.get("visual_target") or fallback_spec["visual_target"]),
                }
    except Exception as exc:
        print(f"  [SPEC WARN] Gemini 키워드 추출 실패: {exc}")
    return fallback_spec


def rank_candidates_by_keywords(candidates: list[dict], queries: list[str]) -> list[dict]:
    """메타데이터(제목+설명+카테고리) 키워드 일치 점수로 상위 후보 정렬"""
    kw_set = set()
    for q in queries:
        for w in re.findall(r"[A-Za-z0-9가-힣]{3,}", q.lower()):
            if w not in ("the", "and", "for", "with", "from", "painting", "photo", "photograph", "image"):
                kw_set.add(w)

    def score_fn(c: dict) -> float:
        haystack = f"{c['title']} {c['description']} {c['categories']}".lower()
        hits = sum(1 for kw in kw_set if kw in haystack)
        # 가로(16:10~4:3) 비율에 가까울수록 카드 레이아웃에 적합
        w, h = max(1, c.get("width", 1)), max(1, c.get("height", 1))
        ratio = w / h
        ratio_bonus = 1.0 if 1.1 <= ratio <= 2.0 else 0.0
        return float(c.get("origin_boost", 0.0)) + hits * 1.4 + ratio_bonus

    return sorted(candidates, key=score_fn, reverse=True)


def gather_candidates_for_spec(
    spec: dict, used_titles: set, allow_historic_flag: bool = False, max_pool: int = 5
) -> list[dict]:
    pool = []
    seen = set(used_titles)

    def add_items(items: list[dict]) -> None:
        for it in items:
            t = it["title"]
            if t not in seen:
                seen.add(t)
                pool.append(it)

    # 1순위: 영어/한국어 위키백과 문서에 사람이 직접 선별한 이미지
    for art in spec.get("en_articles") or []:
        add_items(fetch_wikipedia_article_images(art, lang="en", limit=4, allow_historic_flag=allow_historic_flag))
    for art in spec.get("ko_articles") or []:
        add_items(fetch_wikipedia_article_images(art, lang="ko", limit=3, allow_historic_flag=allow_historic_flag))

    # 2순위: Wikimedia Commons 파일명 직접 매칭(intitle:)
    queries = spec.get("queries") or []
    for q in queries[:2]:
        if len(pool) >= max_pool + 3:
            break
        add_items(search_wikimedia_commons(q, limit=4, intitle_mode=True, allow_historic_flag=allow_historic_flag))

    # 3순위: Wikimedia Commons 일반 정밀 검색
    for q in queries:
        if len(pool) >= max_pool + 4:
            break
        add_items(search_wikimedia_commons(q, limit=5, intitle_mode=False, allow_historic_flag=allow_historic_flag))

    ranked = rank_candidates_by_keywords(pool, queries)
    return ranked[:max_pool]


def download_candidate_bytes(candidates: list[dict], max_download: int = 4) -> list[tuple[dict, bytes]]:
    downloaded = []
    for cand in candidates:
        if len(downloaded) >= max_download:
            break
        try:
            r = requests.get(cand["thumb_url"], headers=WIKI_HEADERS, timeout=22)
            if r.status_code != 200 or len(r.content) < 1500:
                continue
            # 이미지 정상 디코딩 검증
            Image.open(io.BytesIO(r.content)).verify()
            downloaded.append((cand, r.content))
        except Exception:
            continue
    return downloaded


def select_best_image_with_gemini_vision(
    downloaded: list[tuple[dict, bytes]],
    country_name: str,
    year: str,
    era: str,
    event_title: str,
    slide: dict,
    visual_target: str,
    min_score: int = 7,
) -> tuple[dict | None, bytes | None, int, str]:
    """
    후보 이미지 최대 4장을 한 번의 Gemini 2.5 Flash Vision 호출로 나란히 비교하여
    슬라이드 설명·키워드와 가장 정확하게 일치하는 최고의 사료 1장을 선택.
    설명과 무관하거나 고증이 틀린 사진만 있으면 과감히 거절(None 반환)해 뜬금없는 사진 방지!
    """
    if not downloaded:
        return None, None, 0, "no_candidates"

    global VISION_QUOTA_EXHAUSTED
    if not GEMINI_API_KEY or VISION_QUOTA_EXHAUSTED:
        cand0, raw0 = downloaded[0]
        if cand0.get("origin_boost", 0) >= 1.2:
            return cand0, raw0, 7, "wikipedia_curated_direct"
        return cand0, raw0, 6, "commons_top_direct"

    parts = []
    cand_desc_lines = []
    for idx, (cand, raw) in enumerate(downloaded, start=1):
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        img.thumbnail((512, 512), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=76)
        b64_jpg = base64.b64encode(buf.getvalue()).decode("ascii")
        cand_desc_lines.append(
            f"- Image {idx}: title='{cand['title'].replace('File:', '')}', desc='{cand['description'][:80]}'"
        )
        parts.append({"text": f"[Image {idx}] {cand['title'].replace('File:', '')}"})
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64_jpg}})

    instruction = f"""You are a strict museum curator selecting the SINGLE BEST Wikimedia archival image for a history card slide.

[Slide Explanation — The image MUST match this!]
- Country: {country_name}
- Year / Era: {year} ({era})
- Event: {event_title}
- Slide Headline: {slide.get('headline', '')}
- Slide Body: {strip_markup(slide.get('body', ''))}
- Expected Visual Subject: {visual_target}

[Candidates]
{chr(10).join(cand_desc_lines)}

[STRICT SELECTION RULES]
1. Evaluate EVERY candidate image visually against the Slide Explanation and Expected Visual Subject.
2. Give a score from 0 to 10 for EACH image:
   - 8~10: Iconic, visually clear archival photo / historical painting / museum artifact / historic landmark that DIRECTLY matches the slide's exact explanation & keywords.
   - 6~7: Historically authentic and clearly relevant to the slide's era/event.
   - 0~5 (REJECT): Unrelated/random photo, wrong country or wrong flag (e.g., Japanese flag in Korean independence), modern tourist selfie, unreadable signboard/plaque, blank map/chart/logo, or blurry junk.
3. Choose `best_index` (1 to {len(downloaded)}) ONLY if the winning image scores >= {min_score} and directly fits the slide without historical errors.
4. If NONE of the images accurately match the slide explanation (all < {min_score}), you MUST return `"best_index": -1`. NEVER force-pick an unrelated photo!

Respond ONLY in valid JSON:
{{"best_index": 1, "best_score": 9, "scores": [9, 4], "reason": "한국어 한 줄 선정/탈락 사유"}}"""

    parts.insert(0, {"text": instruction})

    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.1,
            "maxOutputTokens": 240,
        },
    }

    for attempt in range(3):
        try:
            res = requests.post(url, json=payload, timeout=45)
            if res.status_code == 200:
                raw_txt = res.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                if raw_txt.startswith("```"):
                    raw_txt = raw_txt.split("```")[1]
                    if raw_txt.startswith("json"):
                        raw_txt = raw_txt[4:]
                verdict = json.loads(raw_txt.strip())
                best_idx = int(verdict.get("best_index", -1))
                best_score = int(verdict.get("best_score", 0) or 0)
                reason = str(verdict.get("reason", ""))

                if 1 <= best_idx <= len(downloaded) and best_score >= min_score:
                    cand, img_bytes = downloaded[best_idx - 1]
                    return cand, img_bytes, best_score, reason
                return None, None, best_score, reason or "all_candidates_rejected"

            if res.status_code == 429:
                err_low = res.text[:220].lower()
                if "per_day" in err_low or "daily" in err_low or attempt == 2:
                    print(f"  [VISION QUOTA] Gemini 무료 한도 도달 -> 위키백과 검증 대표 사료 직통 모드로 전환")
                    VISION_QUOTA_EXHAUSTED = True
                    break
                time.sleep(4 * (attempt + 1))
                continue
            if res.status_code in (500, 502, 503, 504) and attempt < 2:
                time.sleep(4 * (attempt + 1))
                continue
            print(f"  [VISION WARN] HTTP {res.status_code}: {res.text[:140]}")
            break
        except Exception as exc:
            if attempt < 2:
                time.sleep(3)
                continue
            print(f"  [VISION WARN] 판별 예외: {exc}")
            break

    # Vision API 장애/한도 소진 시 1순위 위키백과 검증 문서 이미지 우선 사용
    cand0, raw0 = downloaded[0]
    if cand0.get("origin_boost", 0) >= 1.2:
        return cand0, raw0, 7, "vision_fallback_wikipedia_curated"
    return None, None, 0, "vision_unavailable"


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
    used_country_titles: set,
    stats: dict,
) -> None:
    limit_label = "ALL" if MAX_IMAGES <= 0 else str(MAX_IMAGES)

    for idx, slide in enumerate(slides, start=1):
        slide_no = slide.get("slide_no", idx)
        slide_key = f"{event_id}_{slide_no}"
        if not FORCE_REGENERATE and is_verified_wikimedia_slide(slide):
            stats["skipped"] += 1
            continue

        if MAX_IMAGES > 0 and stats["updated"] >= MAX_IMAGES:
            stats["remaining"] += 1
            continue

        rel_path = f"{out_dir}/{slide_key}.webp"
        allow_flag = slide_key in ("kr-1919_1", "kr-1919_2") or ("태극기" in (slide.get("headline", "") + slide.get("body", "")))
        print(f"[{stats['updated'] + 1}/{limit_label}] {rel_path} — {slide.get('headline', '')}")

        # --- Round 1: 슬라이드 전용 정밀 매핑(또는 동적 Gemini 추출) ---
        spec1 = SLIDE_SPECS.get(slide_key)
        if not spec1:
            spec1 = extract_dynamic_spec_with_gemini(
                country_name=country_name,
                year=str(year or ""),
                era=str(era or ""),
                event_title=str(event_title or ""),
                slide=slide,
            )

        cands1 = gather_candidates_for_spec(spec1, used_country_titles, allow_historic_flag=allow_flag, max_pool=5)
        dl1 = download_candidate_bytes(cands1, max_download=4)
        chosen, img_bytes, score, reason = select_best_image_with_gemini_vision(
            downloaded=dl1,
            country_name=country_name,
            year=str(year or ""),
            era=str(era or ""),
            event_title=str(event_title or ""),
            slide=slide,
            visual_target=spec1.get("visual_target", slide.get("headline", "")),
            min_score=STRICT_MIN_SCORE,
        )

        # --- Round 2: 1차 후보가 전부 설명과 안 맞으면 Gemini가 대안 키워드로 정밀 재검색 ---
        if not chosen:
            stats["round2_retries"] += 1
            print(f"  [ROUND 1 REJECTED] (최고점={score}, {reason}) -> 설명 키워드 재추출 후 2차 정밀 검색")
            spec2 = extract_dynamic_spec_with_gemini(
                country_name=country_name,
                year=str(year or ""),
                era=str(era or ""),
                event_title=str(event_title or ""),
                slide=slide,
                avoid_queries=spec1.get("queries") or [],
            )
            cands2 = gather_candidates_for_spec(spec2, used_country_titles, allow_historic_flag=allow_flag, max_pool=5)
            dl2 = download_candidate_bytes(cands2, max_download=4)
            chosen, img_bytes, score, reason = select_best_image_with_gemini_vision(
                downloaded=dl2,
                country_name=country_name,
                year=str(year or ""),
                era=str(era or ""),
                event_title=str(event_title or ""),
                slide=slide,
                visual_target=spec2.get("visual_target", slide.get("headline", "")),
                min_score=max(6, STRICT_MIN_SCORE - 1),
            )

        if chosen and img_bytes:
            save_webp_bytes(img_bytes, rel_path)
            used_country_titles.add(chosen["title"])
            credit = chosen["artist"] or chosen["title"].replace("File:", "")

            slide["image"] = f"{rel_path}?v={VERSION_TAG}"
            slide["image_source"] = "wikimedia"
            slide["image_model"] = "wikimedia-commons-verified"
            slide["image_credit"] = f"{credit} ({chosen['license']})"
            slide["image_source_url"] = chosen["page_url"]
            slide["qa_score"] = score
            slide["qa_verdict"] = reason
            # 구버전 AI 프롬프트 잔여 필드 정리
            slide.pop("enhanced_image_prompt", None)

            save_json(json_path, root_data)
            stats["updated"] += 1
            stats["by_country"][country_id] = stats["by_country"].get(country_id, 0) + 1
            print(f"  [MATCH OK] score={score}/10 | {chosen['title']} | {reason}")
            time.sleep(1.2)
        else:
            # 뜬금없는 사진이나 기존 AI 잔재 이미지를 절대 남기지 않고 깨끗하게 제거
            if FORCE_REGENERATE or slide.get("image_source") != "wikimedia":
                slide["image"] = ""
                slide["image_source"] = "none"
                slide.pop("image_model", None)
                slide.pop("image_credit", None)
                slide.pop("image_source_url", None)
                slide.pop("enhanced_image_prompt", None)
                save_json(json_path, root_data)
                if os.path.isfile(rel_path):
                    os.remove(rel_path)
            stats["rejected_no_match"] += 1
            print(f"  [SKIPPED - NO ACCURATE MATCH] 엉뚱한 사진 방지를 위해 보류 ({reason})")


def main():
    print(f"[CONFIG] 100% Wikimedia Archival Mode | COUNTRY_FILTER={COUNTRY_FILTER} | MAX={'무제한' if MAX_IMAGES <= 0 else MAX_IMAGES}")
    print(f"[CONFIG] Gemini Vision 정밀 매칭: {'ON (최소 기준 ' + str(STRICT_MIN_SCORE) + '/10)' if GEMINI_API_KEY else 'OFF'}")

    stats = {
        "updated": 0,
        "skipped": 0,
        "round2_retries": 0,
        "rejected_no_match": 0,
        "remaining": 0,
        "by_country": {},
    }

    # 1) data/today.json 처리
    if INCLUDE_TODAY and os.path.isfile("data/today.json"):
        with open("data/today.json", "r", encoding="utf-8") as f:
            today_data = json.load(f)
        print("\n=== 오늘의 역사 (data/today.json) 정밀 사료 매칭 ===")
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
            used_country_titles=set(),
            stats=stats,
        )

    # 2) data/countries/*.json 전체 국가 자동 순회 (현재 4개국 + 향후 추가 모든 국가)
    target_codes = None
    if COUNTRY_FILTER and COUNTRY_FILTER != "all":
        target_codes = {c.strip() for c in COUNTRY_FILTER.split(",") if c.strip()}

    # 대한민국(kr)을 맨 마지막이 아닌 1순위로 처리 (할당량/타임아웃 보호)
    priority_order = {"kr": 0, "jp": 1, "fr": 2, "eg": 3}
    country_files = sorted(
        glob.glob("data/countries/*.json"),
        key=lambda p: (
            priority_order.get(os.path.splitext(os.path.basename(p))[0].lower(), 50),
            os.path.basename(p).lower(),
        ),
    )
    if not country_files:
        print("[WARN] data/countries/ 폴더에 국가 JSON 파일이 없습니다.")
        return

    for json_path in country_files:
        cid = os.path.splitext(os.path.basename(json_path))[0].lower()
        if target_codes is not None and cid not in target_codes:
            continue

        # FORCE_REGENERATE=true일 때 기존 AI 이미지 폴더를 먼저 완전히 비워 잔재 차단
        country_img_dir = f"assets/cards/countries/{cid}"
        if FORCE_REGENERATE and os.path.isdir(country_img_dir):
            shutil.rmtree(country_img_dir)
            print(f"[PURGE] 기존 {country_img_dir}/ 폴더 완전 초기화 완료")

        with open(json_path, "r", encoding="utf-8") as f:
            c_data = json.load(f)

        country_name = c_data.get("country_name", cid)
        events = c_data.get("events") or []
        used_country_titles = set()
        print(f"\n=== 국가 정밀 사료 매칭 시작: {country_name} ({cid}, 사건 {len(events)}편) ===")

        for ev_idx, ev in enumerate(events, start=1):
            ev_id = (ev.get("id") or f"{cid}-ev{ev_idx}").strip()
            process_slides(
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
                used_country_titles=used_country_titles,
                stats=stats,
            )

    print("\n================ 전체 국가 위키미디어 정밀 매칭 요약 ================")
    print(f"- 고증 매칭 완료(저장됨): {stats['updated']}장")
    for cid, cnt in sorted(stats["by_country"].items()):
        print(f"  * 국가 [{cid}]: {cnt}장")
    print(f"- 1차 부적합 판정 -> 2차 정밀 재검색 횟수: {stats['round2_retries']}회")
    print(f"- 설명 불일치로 뜬금없는 사진 차단(보류): {stats['rejected_no_match']}장")
    print(f"- 이미 존재해 건너뜀: {stats['skipped']}장")
    print("====================================================================")


if __name__ == "__main__":
    main()
