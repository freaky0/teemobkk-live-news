"""Thai-resident curation checks (WP-04).

Boundary tests for the Thai taxonomy in pipeline/category_rules.py:
20 resident-relevant headlines (KO/EN/TH) must land in their exact category
(never 일반) with noise=False, and 10 live-feed noise shapes must be blocked
with noise=True. Expected categories are written out here, not derived from
the rule table, so a wrong table cannot prove itself correct.

    python -m unittest tests.test_thai_curation
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from pipeline import category_rules as taxonomy  # noqa: E402

# (title, summary, source, link, expected first category)
POSITIVE_CASES = [
    # 비자·이민
    ("태국 DTV 비자 신청 자격과 체류 기간 안내", "장기 체류자를 위한 안내", "Bangkok Post",
     "https://www.bangkokpost.com/thailand/dtv-guide", "비자·이민"),
    ("Thailand ETA and TDAC arrival rules explained for residents",
     "New arrival requirements for long-stay visitors in Thailand", "The Thaiger",
     "https://thethaiger.com/news/thailand/eta-tdac-rules", "비자·이민"),
    ("ประเทศไทยออกมาตรการวีซ่า DTV ใหม่สำหรับชาวต่างชาติ", "วีซ่าระยะยาว", "Matichon",
     "https://www.matichon.co.th/news/dtv", "비자·이민"),
    ("방콕 콘도 거주자 TM30 신고와 90일 신고 주의사항", "콘도 임대 거주자 신고 안내", "Thairath",
     "https://www.thairath.co.th/news/tm30", "비자·이민"),
    ("태국 이민국, 외국인 워크퍼밋 갱신 절차 변경", "추방 대상자 단속 강화 예고", "Khaosod English",
     "https://www.khaosodenglish.com/news/immigration-work-permit", "비자·이민"),
    # 사고·재난
    ("푸켓 홍수 경보, 해안가 침수 피해 잇따라", "기상당국 경보 유지", "Bangkok Post",
     "https://www.bangkokpost.com/thailand/phuket-flood", "사고·재난"),
    ("Bangkok flood warning after crash on expressway, police arrest driver",
     "Officers closed flooded roads overnight", "The Thaiger",
     "https://thethaiger.com/news/bangkok/flood-crash", "사고·재난"),
    ("น้ำท่วมกรุงเทพ บ้านเรือนเสียหาย ตำรวจจับผู้ต้องสงสัย", "เจ้าหน้าที่เร่งช่วยเหลือ", "Thairath",
     "https://www.thairath.co.th/news/flood-bangkok", "사고·재난"),
    ("태국 보이스피싱 사기 조직 적발, 치안 강화", "경찰이 조직을 적발했다", "Matichon",
     "https://www.matichon.co.th/news/scam-arrest", "사고·재난"),
    # 태국 생활
    ("방콕 미세먼지 PM2.5 농도 상승, 마스크 착용 권고", "실외 활동 자제 권고", "Bangkok Post",
     "https://www.bangkokpost.com/thailand/pm25-bangkok", "태국 생활"),
    ("방콕 BTS 요금 인상안 발표, 통근자 부담 우려", "출퇴근 혼잡 우려", "The Thaiger",
     "https://thethaiger.com/news/bangkok/bts-fare", "태국 생활"),
    ("태국 전기요금과 수도요금 동시 인상 예고", "가계 부담 커질 전망", "Matichon",
     "https://www.matichon.co.th/news/utilities-price", "태국 생활"),
    ("กรุงเทพฯ รถไฟฟ้าค่าโดยสารปรับขึ้น ค่าไฟก็พุ่งเช่นกัน", "ผู้โดยสารกังวล", "Thairath",
     "https://www.thairath.co.th/news/train-fare", "태국 생활"),
    # 태국 경제
    ("태국 바트 환율 상승, 수출 기업 환차익 기대", "수출업체 채산성 개선", "Bangkok Post Business",
     "https://www.bangkokpost.com/business/baht-rate", "태국 경제"),
    ("태국 고령화로 세수 감소 우려, BOT 금리 인하 논의", "금리 회의 결과 주목", "Khaosod English",
     "https://www.khaosodenglish.com/business/ageing-tax-bot", "태국 경제"),
    ("เงินบาทแข็งค่า ธปท. ส่งสัญญาณลดดอกเบี้ย", "เศรษฐกิจไทยฟื้นตัว", "Matichon",
     "https://www.matichon.co.th/business/baht-bot", "태국 경제"),
    # 태국 관광
    ("수완나품 공항 입국세 도입 검토, 관광객 영향 주목", "항공업계 반응 주목", "The Thaiger",
     "https://thethaiger.com/news/travel/suvarnabhumi-arrival-fee", "태국 관광"),
    ("Phuket Songkran festival draws tourists, hotels fully booked",
     "Resort bookings surge for the holiday", "Bangkok Post",
     "https://www.bangkokpost.com/travel/phuket-songkran", "태국 관광"),
    # 태국 보건
    ("태국 보건부, 뎅기열 환자 급증에 공중보건 비상대책 발표", "모기 방역 강화", "Matichon",
     "https://www.matichon.co.th/news/dengue-health", "태국 보건"),
    # 태국 정치·사회
    ("태국 총리, 의회 법안 통과 촉구... 캄보디아 국경 협상 보고", "내각 회의에서 논의", "Bangkok Post",
     "https://www.bangkokpost.com/thailand/pm-parliament-bill", "태국 정치·사회"),
]

# (title, summary, source, link) — live-feed noise shapes, all must be blocked.
NOISE_CASES = [
    ("왜 마야게즈 작전이 미국과 태국 간 관계를 긴장시켰는가? - 브리태니커",
     "1975년 사건을 백과사전이 해설한다", "Britannica",
     "https://www.britannica.com/event/Mayaguez-incident"),
    ("Mayaguez incident", "The Mayaguez incident of 1975, an encyclopaedia entry",
     "Wikipedia", "https://en.wikipedia.org/wiki/Mayaguez_incident"),
    ("1975: Mayaguez Operation and US-Thailand Relations",
     "A history lesson on the final operation of the Vietnam era",
     "History.com", "https://www.history.com/this-day-in-history/mayaguez"),
    ("마르순, 오만 왕립 해군을 위한 첫 두 대의 LCM 선박 명명",
     "해외 방산 수주 납품 소식", "Defense Today",
     "https://defense.example.test/oman-lcm"),
    ("Marsun names first two LCM vessels for Royal Navy of Oman",
     "A shipbuilding naming ceremony for the foreign navy",
     "Naval News", "https://naval.example.test/oman-lcm-vessels"),
    ("베트남·태국, 문화 유산을 통해 우정 엮다 - Vietnam+",
     "문화 교류 행사 보도", "Vietnam+",
     "https://www.vietnamplus.vn/posts/culture-friendship"),
    ("Vietnam and Thailand strengthen friendship through cultural heritage",
     "A ceremonial exchange event was held this week",
     "VietnamPlus", "https://www.vietnamplus.vn/news/cultural-heritage-friendship"),
    ("Oman navy receives newly built landing craft vessels",
     "The first vessel was delivered at a naming ceremony",
     "Defence Monitor", "https://defence.example.test/oman-landing-craft"),
    ("Thailand | History, Geography, and Culture",
     "Encyclopaedia country profile", "Britannica",
     "https://www.britannica.com/place/Thailand"),
    ("History of Thailand", "An encyclopaedia-style overview of Thai history",
     "Wikipedia", "https://en.wikipedia.org/wiki/History_of_Thailand"),
]


class ThaiResidentsClassify(unittest.TestCase):
    def test_twenty_resident_cases_classify_exactly_and_are_not_noise(self):
        self.assertEqual(len(POSITIVE_CASES), 20)
        for title, summary, source, link, expected in POSITIVE_CASES:
            with self.subTest(title=title):
                self.assertEqual(taxonomy.classify_article(title, summary), expected)
                self.assertNotEqual(taxonomy.classify_article(title, summary),
                                    taxonomy.GENERIC_CATEGORY)
                self.assertFalse(taxonomy.is_thai_noise_article(title, summary, source, link))

    def test_ten_noise_cases_are_blocked(self):
        self.assertEqual(len(NOISE_CASES), 10)
        for title, summary, source, link in NOISE_CASES:
            with self.subTest(title=title):
                self.assertTrue(taxonomy.is_thai_noise_article(title, summary, source, link))

    def test_noise_rules_do_not_over_block_resident_news(self):
        guards = [
            # Thai Navy news is not foreign-navy vessel publicity.
            ("태국 해군, 푸켓 인근에서 실종자 수색 작업 벌여", "Royal Thai Navy search continues",
             "Bangkok Post", "https://www.bangkokpost.com/thailand/navy-search"),
            # A Bangkok Post travel item about Vietnam is not a VietnamPlus promo.
            ("베트남 여행객이 늘어난 태국 관광지", "Vietnamese tourists visit Bangkok landmarks",
             "Bangkok Post", "https://www.bangkokpost.com/travel/vietnam-tourists"),
            # Merely mentioning Wikipedia in a current story is not an encyclopaedia entry.
            ("태국 뉴스 포털이 위키백과 인용을 늘렸다", "언론의 인용 방식이 바뀌고 있다",
             "Bangkok Post", "https://www.bangkokpost.com/thailand/media-wikipedia"),
        ]
        for title, summary, source, link in guards:
            with self.subTest(title=title):
                self.assertFalse(taxonomy.is_thai_noise_article(title, summary, source, link))

    def test_explicit_ads_and_travel_promos_are_blocked_without_overblocking_news(self):
        ads = [
            ("[방콕/파타야] 노팁/노옵션 $230상당혜택 - 판다랭크", "", "판다랭크", "https://example.test/ad1"),
            ("EGCO Group นำ AI เพิ่มประสิทธิภาพโรงไฟฟ้า [ADVERTORIAL]", "", "The Standard", "https://example.test/ad2"),
            ("태국 기업은 어떻게 수출을 시작할까? KBank 로드맵 [광고성 기사]", "", "The Standard", "https://example.test/ad3"),
            ("블랙 프라이데이 항공권 특가 모음: 몰디브, 태국, 모리셔스", "", "Turning Left For Less", "https://example.test/ad4"),
            ("에카차이 골프장, 12월 프로모션 진행", "주말 라운드 그린피 할인", "MGR Online", "https://example.test/ad5"),
            ("노랑풍선, 태국관광청 손잡고 특별 프로모션", "", "열린뉴스통신", "https://example.test/ad6"),
            ("✨[D-3] 압구정 1타 특강, 최대 40만원 할인 받는 법?!", "", "뉴스케이", "https://example.test/ad7"),
        ]
        for title, summary, source, link in ads:
            with self.subTest(ad=title):
                self.assertTrue(taxonomy.is_thai_noise_article(title, summary, source, link))

        real_news = [
            ("정부, 노후차 보상판매 신형 픽업트럭 8만 바트 할인 재확인", "", "MGR Online", "https://example.test/n1"),
            ("우돈타니 경찰, 할인 교환 게임 유도 사기범 검거", "", "MGR Online", "https://example.test/n2"),
            ("태국관광청, '100바트로 태국 전국 여행' 2차 진행", "", "MGR Online", "https://example.test/n3"),
            ("Anutin and US diplomat discuss trade deal to boost bilateral investment", "", "Nation Thailand", "https://example.test/n4"),
            ("태국 골프 대표팀, 아시안게임 금메달 획득", "", "Bangkok Post", "https://example.test/n5"),
        ]
        for title, summary, source, link in real_news:
            with self.subTest(news=title):
                self.assertFalse(taxonomy.is_thai_noise_article(title, summary, source, link))

    def test_spec_dictionary_terms_are_present(self):
        rules = dict(taxonomy.THAI_RULES)
        required = {
            "비자·이민": ["dtv", "ltr", "tm30", "90일 신고", "비자런", "워크퍼밋", "이민국",
                        "추방", "오버스테이", "무비자", "eta", "tdac", "immigration", "visa",
                        "work permit", "ตม.", "วีซ่า", "ใบอนุญาตทำงาน"],
            "사고·재난": ["교통사고", "화재", "홍수", "지진", "산사태", "추락", "총격", "범죄",
                        "사기", "보이스피싱", "마약 단속", "치안", "경보", "flood", "earthquake",
                        "crash", "scam", "police arrest", "น้ำท่วม", "แผ่นดินไหว", "อุบัติเหตุ",
                        "ตำรวจจับ"],
            "태국 생활": ["bts", "mrt", "스카이트레인", "지하철", "공항철도", "미세먼지", "pm2.5",
                        "폭염", "전기요금", "수도요금", "통신", "ais", "true", "dtac", "은행",
                        "프롬프트페이", "promptpay", "임대", "콘도", "병원", "학교", "국제학교",
                        "운전면허", "소비세", "최저임금", "electricity tariff", "condo", "rent",
                        "ค่าไฟ", "ฝุ่น pm2.5", "รถไฟฟ้า"],
            "태국 경제": ["바트", "환율", "bot", "중앙은행", "금리", "물가", "인플레이션", "gdp",
                        "수출", "부동산", "증시", "set", "세금", "관세", "boi", "고용", "고령화",
                        "세수", "baht", "bank of thailand", "inflation", "tax", "เงินบาท", "ธปท.",
                        "เศรษฐกิจ", "ภาษี"],
            "태국 관광": ["수완나품", "돈므앙", "항공", "노선", "푸켓", "치앙마이", "파타야", "크라비",
                        "코사무이", "송크란", "러이끄라통", "축제", "관광객", "입국세", "호텔", "리조트",
                        "suvarnabhumi", "don mueang", "tat", "tourist", "ท่องเที่ยว", "สุวรรณภูมิ"],
            "태국 보건": ["뎅기열", "코로나", "독감", "식중독", "병원", "보건부", "백신", "공중보건",
                        "dengue", "flu", "ministry of public health", "สาธารณสุข", "ไข้เลือดออก"],
            "태국 정치·사회": ["총리", "내각", "의회", "국회", "선거", "법원", "시위", "국경", "법안",
                            "prime minister", "parliament", "cabinet", "election",
                            "นายกรัฐมนตรี", "รัฐบาล", "รัฐสภา"],
        }
        for category, terms in required.items():
            with self.subTest(category=category):
                self.assertIn(category, rules)
                for term in terms:
                    self.assertIn(term, rules[category], "%s missing %r" % (category, term))

    def test_classify_article_accepts_a_dict_row(self):
        row = {"title": "방콕 BTS 요금 인상안 발표", "summary": "", "source": "The Thaiger"}
        self.assertEqual(taxonomy.classify_article(row), "태국 생활")


if __name__ == "__main__":
    unittest.main(verbosity=2)
