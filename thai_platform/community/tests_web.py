from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from .models import Post, FreePost, LivingPost, Comment, Report, Helpful, Bookmark, Notification

class WebTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = get_user_model().objects.create_user(username="owner")
        self.other = get_user_model().objects.create_user(username="other")
        self.post = Post.objects.create(author=self.owner, title="방콕 첫 생활 준비 질문입니다", body="개인정보 없는 검증용 질문입니다. 동네를 정할 때 어떤 기준을 살펴볼지 질문합니다.", region="bangkok", category="housing")
        LivingPost.objects.create(post=self.post, title=self.post.title, body=self.post.body)
    def test_public_html_and_google_unconfigured(self):
        for url in ["/", "/community/", reverse("post-detail", args=[self.post.pk]), "/accounts/login/"]:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, url)
            self.assertContains(response, "TEEMOBKK")
            self.assertIn("script-src 'self'", response.headers["Content-Security-Policy"])
            self.assertIn("media-src 'self' https:", response.headers["Content-Security-Policy"])
            self.assertIn("frame-src 'self' https://www.youtube-nocookie.com https://player.vimeo.com", response.headers["Content-Security-Policy"])
        self.assertContains(self.client.get("/accounts/login/"), "Google 인증 설정 전")
        self.assertContains(self.client.get("/accounts/login/options/"), "이메일 인증 링크로 로그인 / 가입")
        self.assertEqual(self.client.post("/accounts/google/login/").status_code, 503)
    def test_home_activity_link_only_for_signed_in_member(self):
        self.assertNotContains(self.client.get('/'), 'class="home-my-activity"')
        self.client.force_login(self.owner)
        response = self.client.get('/')
        self.assertContains(response, 'class="home-my-activity" href="/community/activity/"')
        activity = self.client.get('/community/activity/')
        self.assertEqual(activity.status_code, 200)
        self.assertContains(activity, self.post.title)

    def test_home_shows_private_member_activity_and_unread_answers(self):
        answer = Comment.objects.create(post=self.post, author=self.owner, body='내 답변을 남겼습니다.')
        Bookmark.objects.create(user=self.owner, post=self.post)
        Notification.objects.create(recipient=self.owner, kind=Notification.Kind.REPLY,
                                    post=self.post, comment=answer)
        self.client.force_login(self.owner)
        response = self.client.get('/')
        summary = response.context['member_home']
        self.assertEqual(summary['questions'], 1)
        self.assertEqual(summary['answers'], 1)
        self.assertEqual(summary['saved'], 1)
        self.assertEqual(summary['unread_answers'], 1)
        self.assertContains(response, '내 활동 한눈에 보기')
        self.assertContains(response, '새 답변 알림')
        self.assertContains(response, self.post.title)
        self.assertContains(response, 'community/notifications/')

    def test_home_helpful_questions_use_public_real_votes_only(self):
        home = self.client.get('/')
        self.assertContains(home, '도움을 받은 글')
        empty_helpful = self.client.get('/?feed=helpful')
        self.assertContains(empty_helpful, '아직 도움을 받은 글이 없어요')
        Helpful.objects.create(user=self.other, post=self.post)
        hidden = Post.objects.create(author=self.owner, title='숨겨진 질문입니다', body='숨겨진 게시글입니다.', region='bangkok', category='living', status=Post.Status.HIDDEN)
        Helpful.objects.create(user=self.other, post=hidden)
        response = self.client.get('/?feed=helpful')
        self.assertContains(response, '도움을 받은 글')
        self.assertContains(response, self.post.title)
        self.assertNotContains(response, hidden.title)
        self.assertEqual(list(response.context['helpful_posts']), [self.post])
        self.assertEqual(list(response.context['community_posts']), [self.post])

    def test_home_recent_feed_shows_public_posts_when_no_questions_exist(self):
        self.post.delete()
        food = Post.objects.create(
            author=self.owner,
            title='방콕 수쿰빗 로컬 국수 맛집 후기',
            body='직접 다녀온 방콕 로컬 맛집 추천 후기입니다.',
            region='bangkok',
            category='foodtravel',
        )
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '이웃의 최근 이야기')
        self.assertContains(response, food.title)
        self.assertNotContains(response, '아직 이웃의 이야기가 없어요')
        self.assertEqual(list(response.context['community_posts']), [food])

    def test_desktop_header_links_to_profile_only_when_signed_in(self):
        self.assertNotContains(self.client.get('/'), 'class="account-profile"')
        self.client.force_login(self.owner)
        self.assertContains(self.client.get('/'), 'class="account-profile" href="/accounts/profile/"')

    def test_question_login_links_preserve_query(self):
        url = reverse('post-detail', args=[self.post.pk])
        response = self.client.get(url + '?page=2')
        target = f'/accounts/login/?next={url}%3Fpage%3D2'
        self.assertContains(response, f'href="{target}">로그인하고 답변하기')
        self.assertContains(response, f'href="{target}">로그인하고 반응·스크랩하기')

    def test_anonymous_cannot_write(self):
        before = Post.objects.count()
        self.assertEqual(self.client.post("/community/new/", {"title": "몰래 등록 시도"}).status_code, 302)
        self.assertEqual(Post.objects.count(), before)

    def test_create_form_uses_board_name_and_hides_unrelated_sections(self):
        self.client.force_login(self.owner)
        boards = (
            ("notice", "공지", ""),
            ("free", "자유게시판", ""),
            ("questions", "질문/답변", ""),
            ("market", "중고게시판", "market"),
            ("jobs", "구인구직", "job"),
            ("foodtravel", "맛집/여행지", "place"),
            ("living", "생활 질문", ""),
            ("visa", "비자·체류", ""),
            ("travel", "교통·여행", ""),
        )
        for category, label, active_section in boards:
            with self.subTest(category=category):
                response = self.client.get("/community/new/", {"category": category})
                self.assertEqual(response.context["board_name"], label)
                self.assertContains(response, response.context["board_guide"]["title"])
                self.assertContains(response, f'<h1 data-board-heading>{label}</h1>', html=True)
                self.assertNotContains(response, "이웃에게 질문하기")
                self.assertNotContains(response, "질문은 서버 DB에 저장됩니다.")
                self.assertContains(response, 'data-classification-fields')
                self.assertNotContains(response, 'class="classification-fields" data-classification-fields open')
                for section in ("market", "job", "place"):
                    marker = f'data-{section}-fields'
                    if section == active_section:
                        self.assertIn(marker + ' open', response.content.decode())
                        self.assertNotIn(marker + ' hidden', response.content.decode())
                    else:
                        self.assertIn(marker + ' hidden', response.content.decode())
        response = self.client.get("/community/new/")
        self.assertEqual(response.context["form"]["category"].value(), "questions")
        self.assertEqual(response.context["board_name"], "질문/답변")
        self.assertContains(response, 'id="id_body_hint"')
        self.assertContains(response, 'aria-describedby="id_body_hint"')

    def test_edit_form_uses_canonical_board_name_for_legacy_life_post(self):
        from .forms import CATEGORIES
        self.client.force_login(self.owner)
        response = self.client.get(reverse("post-edit", args=[self.post.pk]))
        expected = dict(CATEGORIES)["living"]
        self.assertEqual(response.context["form"]["category"].value(), "living")
        self.assertEqual(response.context["board_name"], expected)
        self.assertContains(response, f'<h1 data-board-heading>{expected}</h1>', html=True)

    def test_notice_pin_control_is_only_rendered_for_staff_on_notice_board(self):
        staff = get_user_model().objects.create_user(username="notice-staff", is_staff=True)
        self.client.force_login(staff)
        notice = self.client.get("/community/new/", {"category": "notice"})
        self.assertContains(notice, 'data-notice-fields')
        self.assertNotContains(notice, 'data-notice-fields hidden')
        free = self.client.get("/community/new/", {"category": "free"})
        self.assertContains(free, 'data-notice-fields hidden')
        self.client.force_login(self.owner)
        member_notice = self.client.get("/community/new/", {"category": "notice"})
        self.assertNotContains(member_notice, 'data-notice-fields')
        self.assertNotContains(member_notice, '공지 상단 고정')

    def test_create_edit_delete_server_persistence(self):
        self.client.force_login(self.owner)
        payload = {"title": "서버에 실제로 저장되는 질문", "body": "개인정보가 없는 테스트 게시글입니다. 서버 데이터베이스 저장과 권한을 확인하는 질문입니다.", "region": "phuket", "category": "living", "privacy": "on"}
        result = self.client.post("/community/new/", payload)
        self.assertEqual(result.status_code, 302)
        post = Post.objects.get(livingpost__title=payload["title"])
        self.assertEqual(post.author_id, self.owner.pk)
        other_browser = Client()
        self.assertContains(other_browser.get(result.url), payload["title"])
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(reverse("post-edit", args=[post.pk]), payload).status_code, 403)
        self.assertEqual(self.client.post(reverse("post-delete", args=[post.pk])).status_code, 403)
        self.client.force_login(self.owner)
        payload["title"] = "정상 작성자 수정 질문입니다"
        payload['board_data_version'] = self.client.get(reverse('post-edit', args=[post.pk])).context['form']['board_data_version'].value()
        self.assertEqual(self.client.post(reverse("post-edit", args=[post.pk]), payload).status_code, 302)
        post.refresh_from_db()
        self.assertEqual(post.livingpost.title, payload["title"])
        self.assertEqual(self.client.post(reverse("post-delete", args=[post.pk])).status_code, 302)
        self.assertEqual(other_browser.get(reverse("post-detail", args=[post.pk])).status_code, 404)
    def test_csrf_and_private_report(self):
        c = Client(enforce_csrf_checks=True)
        c.force_login(self.owner)
        self.assertEqual(c.post("/community/new/", {}).status_code, 403)
        c.get("/community/new/")
        token = c.cookies["csrftoken"].value
        result = c.post(reverse("report-create", args=[self.post.pk]), {"reason": "privacy", "details": "공개해서는 안 되는 개인정보가 있는지 검토해 주세요.", "csrfmiddlewaretoken": token})
        self.assertEqual(result.status_code, 302)
        self.assertEqual(Report.objects.count(), 1)
        self.assertNotContains(Client().get(reverse("post-detail", args=[self.post.pk])), "공개해서는 안 되는")
    def test_xss_and_validation(self):
        self.post.livingpost.title = '<script>alert("test")</script>'
        self.post.livingpost.save()
        self.assertContains(self.client.get(reverse("post-detail", args=[self.post.pk])), "&lt;script&gt;")
        self.client.force_login(self.owner)
        response = self.client.post("/community/new/", {"title": "짧음", "body": "짧음", "region": "bangkok", "category": "living"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'role="alert"')
        self.assertEqual(Post.objects.count(), 1)
    def test_comment_and_filter(self):
        self.client.force_login(self.other)
        response = self.client.post(reverse("comment-create", args=[self.post.pk]), {"body": "도움이 되는 답변을 남기는 서버 검증입니다."})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Comment.objects.get().author_id, self.other.pk)
        self.assertContains(Client().get(reverse("post-detail", args=[self.post.pk])), "도움이 되는 답변")
        self.assertNotContains(self.client.get("/community/?region=phuket"), self.post.title)
        self.assertContains(self.client.get("/community/?q=방콕"), self.post.title)
    def test_homepage_keeps_hero_actions_and_latest_news_hierarchy_explicit(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        for markup in [
            '<section class="hero home-hero" aria-labelledby="home-title">',
            '<h1 id="home-title" class="home-title">',
            '<div class="actions home-actions">',
            'class="btn primary home-primary-action"',
            'class="btn home-secondary-action"',
            '<section class="section home-news" aria-labelledby="home-news-title">',
            '<h2 id="home-news-title">태국 주요 소식</h2>',
            '<div class="news-list home-news-list">',
            'class="btn home-news-more"',
        ]:
            with self.subTest(markup=markup):
                self.assertContains(response, markup)

    def test_homepage_guides_first_time_visitors_to_life_boards(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<section class="home-start" aria-labelledby="home-start-title">')
        self.assertContains(response, "태국 생활, 무엇이 궁금하세요?")
        for category in ["visa", "living", "market", "foodtravel", "jobs"]:
            with self.subTest(category=category):
                self.assertContains(response, f"?category={category}")
        self.assertContains(response, "중고거래")
        self.assertContains(response, "태국 생활 필수 바로가기")
        self.assertContains(response, "방금 올라온 태국 주요 소식 · 최신순")
        self.assertContains(response, "이웃의 최근 이야기")
        self.assertNotContains(response, "공개 조건을 충족한 뉴스")
        self.assertNotContains(response, "뉴스에서 생활로")
        self.assertNotContains(response, "읽기 전용 뉴스 연결")

    def test_guest_write_actions_explain_login_and_preserve_selected_board(self):
        home = self.client.get("/")
        self.assertContains(home, 'class="btn home-secondary-action" href="/community/">생활정보 찾기</a>')
        self.assertContains(home, 'class="btn primary" href="/community/new/">로그인 후 글쓰기</a>')
        self.assertContains(home, 'class="btn" href="/community/">커뮤니티 보기</a>')
        self.assertNotContains(home, "질문 쓰기")

        board = self.client.get(reverse("post-list"), {"category": "visa"})
        self.assertContains(board, 'href="/community/new/?category=visa">로그인 후 글쓰기</a>')
        self.assertContains(board, 'class="nav-write" href="/community/new/?category=visa"')
        detail = self.client.get(reverse("post-detail", args=[self.post.pk]))
        self.assertContains(detail, 'class="nav-write" href="/community/new/?category=living"')
        self.assertNotContains(detail, "반응 수는 정보의 정확성이나 전문성을 보증하지 않습니다")

        protected = self.client.get(f'{reverse("post-create")}?category=visa')
        self.assertEqual(protected.status_code, 302)
        redirect = urlsplit(protected.url)
        self.assertEqual(redirect.path, reverse("member-login"))
        self.assertEqual(parse_qs(redirect.query).get("next"), [f'{reverse("post-create")}?category=visa'])

        self.client.force_login(self.owner)
        signed_in_home = self.client.get("/")
        self.assertNotContains(signed_in_home, "질문 쓰기")

    def test_homepage_hero_copy_wraps_without_forced_line_breaks(self):
        response = self.client.get("/")
        self.assertContains(response, '<h1 id="home-title" class="home-title">')
        self.assertNotRegex(response.content.decode(), r'<h1 id="home-title"[^>]*>[^<]*<br')

    def test_community_filter_controls_remain_named_and_grouped_for_compact_layout(self):
        response = self.client.get("/community/")
        self.assertContains(response, '<form class="filters" method="get" aria-label="게시글 검색과 필터">')
        self.assertContains(response, 'class="field filter-more classification-fields grow"')
        self.assertContains(response, 'class="field filter-status"')
        self.assertContains(response, '<input type="hidden" id="category" name="category" value="">')
        self.assertNotContains(response, '<select id="category"')
        self.assertNotContains(response, '<label for="category">주제</label>')
        for tab_label in ["비자·체류", "집·생활", "맛집·여행", "중고거래", "구인·구직"]:
            with self.subTest(tab_label=tab_label):
                self.assertContains(response, tab_label)
        for control in ['id="q"', 'id="region"', 'id="category"', 'id="resolution"']:
            with self.subTest(control=control):
                self.assertContains(response, control)
        for label in [
            '<label for="q">제목·내용 검색</label>',
            '<label for="region">지역</label>',
            '<label for="resolution">해결 상태</label>',
        ]:
            with self.subTest(label=label):
                self.assertContains(response, label)
        self.assertContains(response, 'href="/community/">초기화</a>')

    def test_resolution_filter_and_badge_are_limited_to_question_boards(self):
        free = Post.objects.create(
            author=self.owner,
            title="자유게시판의 생활 경험을 나눕니다",
            body="이 글은 질문형 해결 상태를 사용하지 않는 게시판의 글입니다.",
            category="free",
        )
        FreePost.objects.create(post=free, title=free.title, body=free.body)
        questions = self.client.get("/community/", {"resolution": "unresolved"})
        self.assertEqual(questions.context["page_obj"].paginator.count, 1)
        self.assertContains(questions, "미해결")

        discussion = self.client.get("/community/", {"category": "free", "resolution": "resolved"})
        self.assertEqual(discussion.context["page_obj"].paginator.count, 1)
        self.assertContains(discussion, free.title)
        self.assertNotContains(discussion, 'id="resolution"')
        self.assertNotContains(discussion, "작성자 해결 확인")
    @override_settings(GOOGLE_CONFIGURED=True)
    def test_google_login_page_has_real_provider_form(self):
        # Only template wiring is exercised. This does not prove external OAuth.
        from django.contrib.sites.models import Site
        from allauth.socialaccount.models import SocialApp
        app = SocialApp.objects.create(provider="google", name="Test-only OAuth configuration", client_id="test-client-id", secret="test-fixture-not-a-real-secret")
        app.sites.add(Site.objects.get(pk=1))
        response = self.client.get("/accounts/login/")
        html = response.content.decode()
        self.assertContains(response, "/accounts/google/login/")
        self.assertContains(response, '<button class="btn primary" type="submit">Google로 계속하기</button>')
        self.assertNotContains(response, "공개 오픈 테스트")
        self.assertLess(html.index("Google로 계속하기"), html.index("password-login-toggle"))
