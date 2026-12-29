"""News integration contract. Fixture data is explicitly synthetic, never production data."""
import json
import gc
import sqlite3
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from django.test import TestCase, override_settings
from django.db import connections
from . import news

class NewsTests(TestCase):
    def setUp(self):
        # SQLite fixture files must live outside the synced source tree on Windows.
        # OneDrive can retain a handle briefly after sqlite3 connections close.
        self.tmp = TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'fixture.sqlite3'
        with sqlite3.connect(self.path) as c:
            c.executescript('''CREATE TABLE articles(link TEXT PRIMARY KEY,title_ko TEXT,summary_ko TEXT,summary TEXT,source TEXT,original_source TEXT,region TEXT,category TEXT,post_status TEXT,published_at TEXT,image_url TEXT);
CREATE TABLE hidden_links(link TEXT);
CREATE TABLE filter_rules(id INTEGER PRIMARY KEY,enabled INTEGER);
CREATE TABLE filter_hits(link TEXT,rule_id INTEGER);
CREATE TABLE filter_keeps(link TEXT);
CREATE TABLE settings(name TEXT PRIMARY KEY,value TEXT);''')
        self.settings_override = override_settings(POST_NEWS_DB=str(self.path))
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        self.addCleanup(self.tmp.cleanup)
        # Close any deferred Django cursors before deleting the fixture on Windows.
        self.addCleanup(connections.close_all)
        self.addCleanup(gc.collect)
    def add(self, slug, **changes):
        from django.utils import timezone
        row = dict(link='https://example.org/'+slug,title_ko='검증용 태국 뉴스 '+slug,summary_ko='테스트 전용 한국어 요약입니다.',summary='Original summary',source='Fixture',original_source='',region='태국',category='생활',post_status='ready',published_at=timezone.now().isoformat(),image_url='')
        row.update(changes)
        with sqlite3.connect(self.path) as c:
            c.execute('INSERT INTO articles (link,title_ko,summary_ko,summary,source,original_source,region,category,post_status,published_at,image_url) VALUES (:link,:title_ko,:summary_ko,:summary,:source,:original_source,:region,:category,:post_status,:published_at,:image_url)',row)
        return row['link']
    def sql(self, statement, args=()):
        with sqlite3.connect(self.path) as c:
            c.execute(statement,args)
    def test_visibility_is_same_for_home_list_detail_api(self):
        public = self.add('public')
        self.add('legacy',post_status='legacy')
        global_article = self.add('global',region='글로벌')
        blocked = [self.add('pending',post_status='pending'),self.add('unknown',post_status='draft'),self.add('untitled',title_ko=''),self.add('untranslated',summary_ko=''),self.add('hidden'),self.add('rule'),self.add('off',source='Disabled')]
        self.sql('INSERT INTO hidden_links VALUES (?)',(blocked[-3],))
        self.sql('INSERT INTO filter_rules VALUES (1,1)')
        self.sql('INSERT INTO filter_hits VALUES (?,1)',(blocked[-2],))
        self.sql('INSERT INTO settings VALUES (?,?)',('hidden_sources',json.dumps(['Disabled'])))
        result = news.list_articles()
        self.assertEqual(result.total,2)
        for endpoint in ['/', '/newsroom/', '/api/v1/news/']:
            response = self.client.get(endpoint)
            self.assertEqual(response.status_code,200)
            self.assertContains(response,'검증용 태국 뉴스 public')
            for link in blocked:
                slug=link.rsplit('/',1)[-1]
                self.assertNotContains(response,'검증용 태국 뉴스 '+slug)
        for link in blocked:
            ident=sha256(link.encode()).hexdigest()
            self.assertEqual(self.client.get('/newsroom/'+ident+'/').status_code,404)
            self.assertEqual(self.client.get('/api/v1/news/'+ident+'/').status_code,404)
        global_id=sha256(global_article.encode()).hexdigest()
        self.assertEqual(self.client.get('/newsroom/'+global_id+'/').status_code,200)
        self.assertEqual(self.client.get('/api/v1/news/'+global_id+'/').status_code,200)
        ident=sha256(public.encode()).hexdigest()
        self.assertEqual(self.client.get('/newsroom/'+ident+'/').status_code,200)
        self.assertEqual(self.client.get('/api/v1/news/'+ident+'/').status_code,200)
        self.assertEqual(news.sitemap_article_count(),2)

    def test_visibility_requires_complete_body_and_summary_when_column_exists(self):
        with sqlite3.connect(self.path) as c:
            c.execute("ALTER TABLE articles ADD COLUMN full_text_ko TEXT DEFAULT ''")
        complete_body = '태국 현지에서 확인된 완성된 본문 기사 내용입니다. ' * 10
        short_body = '너무 짧은 본문입니다.'
        complete_link = self.add('complete-ready')
        title_only_link = self.add('title-only', summary_ko='')
        summary_only_link = self.add('summary-only')
        short_body_link = self.add('short-body')
        with sqlite3.connect(self.path) as c:
            c.execute('UPDATE articles SET full_text_ko=? WHERE link=?', (complete_body, complete_link))
            c.execute('UPDATE articles SET full_text_ko=? WHERE link=?', (short_body, short_body_link))
            c.commit()
        news.clear_news_cache()
        result = news.list_articles()
        self.assertEqual(result.total, 1)
        self.assertEqual([item['title'] for item in result.items], ['검증용 태국 뉴스 complete-ready'])
        for blocked_link in (title_only_link, summary_only_link, short_body_link):
            ident = sha256(blocked_link.encode()).hexdigest()
            self.assertEqual(self.client.get('/newsroom/' + ident + '/').status_code, 404)
            self.assertEqual(self.client.get('/api/v1/news/' + ident + '/').status_code, 404)
        ok_id = sha256(complete_link.encode()).hexdigest()
        self.assertEqual(self.client.get('/newsroom/' + ok_id + '/').status_code, 200)

    def test_sitemap_article_pages_use_stable_offsets(self):
        from datetime import timedelta

        from django.utils import timezone

        # Relative to now: a fixed date falls out of the 30-day visibility
        # window as real time passes.
        published = (timezone.now() - timedelta(days=1)).isoformat()
        links=[
            self.add(f'sitemap-{index}',published_at=published)
            for index in range(3)
        ]
        first=news.sitemap_articles(limit=2)
        second=news.sitemap_articles(limit=2,offset=2)
        self.assertEqual(news.sitemap_article_count(),3)
        self.assertEqual(len(first),2)
        self.assertEqual(len(second),1)
        self.assertEqual(
            [item['id'] for item in first+second],
            [sha256(link.encode()).hexdigest() for link in links],
        )

    def test_public_categories_filter_newsroom_and_stay_in_page_results(self):
        self.add('life-category', category='생활')
        self.add('visa-category', category='비자')
        self.add('pending-category', category='미공개', post_status='pending')

        page = news.list_articles(category='비자', include_categories=True)
        self.assertEqual(page.categories, ('비자', '생활'))
        self.assertEqual(page.category, '비자')
        self.assertEqual(page.total, 1)
        self.assertEqual([item['category'] for item in page.items], ['비자'])

        response = self.client.get('/newsroom/', {'q': '태국 뉴스', 'category': '비자'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '검증용 태국 뉴스 visa-category')
        self.assertNotContains(response, '검증용 태국 뉴스 life-category')
        self.assertContains(response, '<option value="비자" selected>비자</option>', html=True)

    def test_newsroom_regions_match_korean_places_in_headline_or_summary(self):
        self.add('north-city', title_ko='치앙마이 교통 소식')
        self.add('north-rai', title_ko='치앙라이 공항 안내')
        self.add('central-city', title_ko='오늘의 태국 소식', summary_ko='방콕과 파타야 지역 소식입니다.')
        self.add('central-chonburi', title_ko='촌부리 날씨 정보')
        self.add('central-nonthaburi', title_ko='논타부리 생활 소식')
        self.add('south-city', title_ko='푸껫 해변 소식')
        self.add('south-krabi', title_ko='끄라비 여행 정보')
        self.add('south-hatyai', title_ko='오늘의 남부 소식', summary_ko='핫야이와 송클라 지역 소식입니다.')
        self.add('other-city', title_ko='태국 전체 뉴스')
        self.add('hidden-city', title_ko='치앙라이 비공개 소식', post_status='pending')

        north = news.list_articles(region_group='north', include_categories=True)
        self.assertEqual(north.total, 2)
        self.assertEqual({item['title'] for item in north.items}, {'치앙마이 교통 소식', '치앙라이 공항 안내'})
        self.assertEqual(north.region_group, 'north')
        self.assertEqual(north.region_groups, (('north', '북부'), ('central', '중부'), ('south', '남부')))
        self.assertEqual(news.list_articles(region_group='central').total, 3)
        self.assertEqual(news.list_articles(region_group='south').total, 3)

        response = self.client.get('/newsroom/', {'q': '푸껫', 'category': '생활', 'region': 'south'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '푸껫 해변 소식')
        self.assertNotContains(response, '방콕과 파타야 지역 소식')
        self.assertContains(response, '<option value="south" selected>남부</option>', html=True)

        invalid = self.client.get('/newsroom/', {'region': 'unknown'})
        self.assertContains(invalid, '태국 전체')
        self.assertNotContains(invalid, 'value="unknown" selected', html=True)

    def test_newsroom_regions_match_region_names_and_common_place_variants(self):
        self.add('north-region-name', title_ko='북부 태국 배달 기사들 유가 지원 촉구')
        self.add('north-romanized', title_ko='Chiangmai 공항 운항 정보')
        self.add('central-region-name', title_ko='태국 중부 고속도로 보수 안내')
        self.add('central-province', title_ko='사뭇쁘라깐 산업단지 투자 소식')
        self.add('south-region-name', title_ko='태국 남부 폭우에 관광지 대피')
        self.add('south-province', title_ko='팡응아 해안 경보 발령')
        self.add('unlocated', title_ko='태국 전체 경제 전망')

        self.assertEqual(news.list_articles(region_group='north').total, 2)
        self.assertEqual(news.list_articles(region_group='central').total, 2)
        self.assertEqual(news.list_articles(region_group='south').total, 2)
        self.assertEqual(news.list_articles().total, 7)

    def test_newsroom_region_filter_is_preserved_in_pagination(self):
        for index in range(21):
            self.add(f'north-page-{index}', title_ko=f'치앙마이 지역 기사 {index}')
        response = self.client.get('/newsroom/', {'q': '기사', 'category': '생활', 'region': 'north'})
        self.assertContains(response, 'region=north&amp;page=2')

    def test_article_image_is_projected_and_rendered_on_home_news_detail_and_api(self):
        image='https://images.publisher.example/story.jpg'
        link=self.add('with-image',image_url=image)
        ident=sha256(link.encode()).hexdigest()
        self.assertEqual(news.get_article(ident)['image_url'],image)
        self.assertContains(self.client.get('/'),image)
        self.assertContains(self.client.get('/newsroom/'),image)
        self.assertContains(self.client.get('/newsroom/'+ident+'/'),image)
        payload=self.client.get('/api/v1/news/').json()
        self.assertEqual(payload['results'][0]['image_url'],image)

    def test_social_previews_are_stable_on_home_and_article_specific(self):
        from html.parser import HTMLParser
        class Meta(HTMLParser):
            def __init__(self):
                super().__init__(); self.tags = []
            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == 'meta': self.tags.append((attrs.get('property', attrs.get('name')), attrs.get('content')))
        def metadata(response):
            parser = Meta(); parser.feed(response.content.decode()); return parser.tags
        image = 'https://images.publisher.example/story.jpg'
        link = self.add('social-story', image_url=image)
        ident = sha256(link.encode()).hexdigest()
        home = metadata(self.client.get('/?utm_source=test'))
        branded = 'https://teemobkk.io/thai/static/assets/share-home-v1.jpg'
        self.assertEqual([v for k, v in home if k == 'og:image'], [branded])
        self.assertIn(('twitter:image', branded), home)
        self.assertIn(('og:url', 'https://teemobkk.io/thai/'), home)
        self.assertIn(('og:image:type', 'image/jpeg'), home)
        self.assertIn(('og:image:width', '1200'), home)
        self.assertIn(('og:image:height', '630'), home)
        detail = metadata(self.client.get('/newsroom/'+ident+'/'))
        article_html=self.client.get('/newsroom/'+ident+'/').content.decode()
        self.assertIn('itemscope itemtype="https://schema.org/NewsArticle"',article_html)
        self.assertIn('itemprop="headline"',article_html)
        self.assertIn('itemprop="datePublished"',article_html)
        self.assertIn('itemprop="image"',article_html)
        self.assertEqual([v for k, v in detail if k == 'og:image'], [image])
        self.assertIn(('twitter:image', image), detail)
        self.assertIn(('og:title', '검증용 태국 뉴스 social-story | 태국 뉴스 | TeemoBKK POST'), detail)
        self.assertIn(('og:url', 'https://teemobkk.io/thai/newsroom/'+ident+'/'), detail)
        no_image = self.add('social-no-image')
        missing = metadata(self.client.get('/newsroom/'+sha256(no_image.encode()).hexdigest()+'/'))
        self.assertEqual([v for k, v in missing if k == 'og:image'], [branded])
        self.assertIn(('twitter:image', branded), missing)
        self.assertIn(('og:title', '검증용 태국 뉴스 social-no-image | 태국 뉴스 | TeemoBKK POST'), missing)
        from PIL import Image
        from django.contrib.staticfiles import finders
        asset = Path(__file__).resolve().parent.parent / 'static/assets/share-home-v1.jpg'
        self.assertEqual(Path(finders.find('assets/share-home-v1.jpg')).resolve(), asset.resolve())
        with Image.open(asset) as graphic:
            self.assertEqual((graphic.format, graphic.size), ('JPEG', (1200, 630)))
            graphic.verify()

    def test_homepage_featured_story_is_the_newest_visible_article(self):
        from datetime import timedelta
        from django.utils import timezone

        now = timezone.now()
        self.add('older-home-story', published_at=(now - timedelta(hours=1)).isoformat())
        self.add('newest-home-story', published_at=now.isoformat())
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertEqual(html.count('home-news-card is-featured'), 1)
        self.assertLess(html.index('newest-home-story'), html.index('older-home-story'))

    def test_known_external_publisher_images_remain_rendered(self):
        hosts=['assets.aseannow.com','www.matichon.co.th','mpics2.mgronline.com']
        for index,host in enumerate(hosts):
            image=f'https://{host}/teemobkk-preview-{index}.jpg'
            link=self.add('publisher-image-'+str(index),image_url=image)
            ident=sha256(link.encode()).hexdigest()
            self.assertEqual(news.get_article(ident)['image_url'],image)
            for path in ['/', '/newsroom/', '/newsroom/'+ident+'/']:
                with self.subTest(host=host,path=path):
                    self.assertContains(self.client.get(path),image)
        payload=self.client.get('/api/v1/news/').json() or {}
        image_urls={row['image_url'] for row in payload.get('results',[]) if row.get('image_url')}
        self.assertTrue(all(any(url.startswith('https://'+host+'/') for url in image_urls) for host in hosts))

    def test_video_uses_static_poster_in_list_and_player_in_detail(self):
        poster='https://images.publisher.example/video-poster.jpg'
        video='https://video.publisher.example/story.mp4'
        self.sql('ALTER TABLE articles ADD COLUMN video_url TEXT')
        link=self.add('with-video',image_url=poster)
        self.sql('UPDATE articles SET video_url=? WHERE link=?',(video,link))
        ident=sha256(link.encode()).hexdigest()
        article=news.get_article(ident)
        self.assertEqual(article['video_kind'],'file')
        self.assertEqual(article['video_url'],video)
        listing=self.client.get('/newsroom/')
        self.assertContains(listing,poster)
        self.assertNotContains(listing,'<video')
        detail=self.client.get('/newsroom/'+ident+'/')
        self.assertContains(detail,'<video')
        self.assertContains(detail,'controls')
        self.assertContains(detail,'poster="'+poster+'"')
        self.assertContains(detail,video)

    def test_youtube_video_is_projected_to_a_privacy_enhanced_player(self):
        self.sql('ALTER TABLE articles ADD COLUMN video_url TEXT')
        link=self.add('with-youtube')
        self.sql('UPDATE articles SET video_url=? WHERE link=?',('https://www.youtube.com/watch?v=dQw4w9WgXcQ',link))
        article=news.get_article(sha256(link.encode()).hexdigest())
        self.assertEqual(article['video_kind'],'embed')
        self.assertEqual(article['video_embed_url'],'https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ')
        detail=self.client.get('/newsroom/'+sha256(link.encode()).hexdigest()+'/')
        self.assertContains(detail,'<iframe')
        self.assertContains(detail,article['video_embed_url'])

    def test_video_projection_rejects_untrusted_schemes_and_hosts(self):
        self.sql('ALTER TABLE articles ADD COLUMN video_url TEXT')
        for index,video in enumerate(('javascript:alert(1)','https://evil.example/embed/abc')):
            link=self.add('unsafe-video-'+str(index))
            self.sql('UPDATE articles SET video_url=? WHERE link=?',(video,link))
            article=news.get_article(sha256(link.encode()).hexdigest())
            self.assertEqual(article['video_kind'],'')
            self.assertEqual(article['video_url'],'')
            self.assertEqual(article['video_embed_url'],'')

    def test_article_image_rejects_non_https_and_credential_urls(self):
        unsafe=['http://images.publisher.example/story.jpg','https://user:pass@images.publisher.example/story.jpg','javascript:alert(1)']
        for index,image in enumerate(unsafe):
            with self.subTest(image=image):
                link=self.add('unsafe-image-'+str(index),image_url=image)
                self.assertEqual(news.get_article(sha256(link.encode()).hexdigest())['image_url'],'')

    def test_keep_and_disabled_rule_do_not_bypass_manual_hide(self):
        link=self.add('kept')
        self.sql('INSERT INTO filter_rules VALUES (1,1)')
        self.sql('INSERT INTO filter_hits VALUES (?,1)',(link,))
        self.assertEqual(news.list_articles().total,0)
        self.sql('INSERT INTO filter_keeps VALUES (?)',(link,))
        self.assertEqual(news.list_articles().total,1)
        self.sql('INSERT INTO hidden_links VALUES (?)',(link,))
        self.assertEqual(news.list_articles().total,0)
        self.sql('DELETE FROM hidden_links')
        self.sql('DELETE FROM filter_keeps')
        self.sql('UPDATE filter_rules SET enabled=0')
        self.assertEqual(news.list_articles().total,1)
    def test_read_only_open_and_no_source_modifications(self):
        self.add('readonly')
        before=self.path.read_bytes()
        with news.open_news() as c:
            with self.assertRaises(sqlite3.OperationalError):
                c.execute("UPDATE articles SET title_ko='bad'")
        news.list_articles()
        self.assertEqual(self.path.read_bytes(),before)
    def test_missing_or_invalid_policy_fails_closed(self):
        self.add('safe')
        self.sql("INSERT INTO settings VALUES ('hidden_sources','not-json')")
        with self.assertRaises(news.NewsUnavailable):news.list_articles()
        self.assertEqual(self.client.get('/newsroom/').status_code,503)
        self.assertEqual(self.client.get('/api/v1/news/').status_code,503)
        self.sql('DELETE FROM settings')
        self.sql('DROP TABLE filter_rules')
        with self.assertRaises(news.NewsUnavailable):news.list_articles()
    def test_missing_database_does_not_create_file(self):
        missing=Path(self.tmp.name)/'missing.db'
        with override_settings(POST_NEWS_DB=str(missing)):
            self.assertEqual(self.client.get('/newsroom/').status_code,503)
            self.assertEqual(self.client.get('/').status_code,200)
        self.assertFalse(missing.exists())
    def test_search_pagination_readonly_methods_and_payload(self):
        self.add('first')
        self.add('second',summary_ko='검색키워드 포함')
        result=self.client.get('/api/v1/news/',{'q':'검색키워드'}).json()
        self.assertEqual(result['count'],1)
        self.assertEqual(len(result['results']),1)
        self.assertNotIn('post_status',result['results'][0])
        self.assertNotIn('summary_ko',result['results'][0])
        self.assertEqual(self.client.get('/api/v1/news/?page=bad').status_code,400)
        self.assertEqual(self.client.get('/api/v1/news/?page=999').json()['results'],[])
        self.assertEqual(self.client.post('/api/v1/news/',{}).status_code,405)
        self.assertEqual(self.client.get('/api/v1/news/?q=%27%20OR%201=1--').json()['count'],0)
    def test_invalid_source_urls_dates_and_future_are_excluded(self):
        self.add('js',link='javascript:alert(1)')
        self.add('creds',link='https://user:secret@example.org/a')
        self.add('future',published_at='2099-01-01T00:00:00Z')
        self.add('badtime',published_at='invalid')
        self.add('old',published_at='2000-01-01T00:00:00Z')
        self.assertEqual(news.list_articles().total,0)
    def test_detail_list_return_preserves_filter_and_page(self):
        from urllib.parse import urlencode
        link=self.add('return')
        query='?q=검증&page=2'
        path='/newsroom/'+sha256(link.encode()).hexdigest()+'/'
        response=self.client.get(path,{'from':query})
        self.assertEqual(response.context['back_url'],'/newsroom/'+query)
        response=self.client.get(path,{'from':'https://evil.example/'})
        self.assertEqual(response.context['back_url'],'/newsroom/')
        response=self.client.get('/newsroom/',{'q':'검증','page':1})
        self.assertContains(response,'?from=')

    def test_unconfigured_and_escaped_output(self):
        with override_settings(POST_NEWS_DB=''):
            with self.assertRaises(news.NewsUnavailable):news.list_articles()
        link=self.add('escaped',title_ko='<script>alert(1)</script>테스트',summary_ko='<img src=x onerror=alert(2)>요약')
        response=self.client.get('/newsroom/'+sha256(link.encode()).hexdigest()+'/')
        self.assertEqual(response.status_code,200)
        self.assertNotContains(response,'<script>alert(1)</script>')
        self.assertNotContains(response,'<img src=x')
        self.assertContains(response,'rel="noopener noreferrer"')

    def test_article_detail_shows_share_like_count_and_comment_form(self):
        link=self.add('interactions')
        ident=sha256(link.encode()).hexdigest()
        response=self.client.get('/newsroom/'+ident+'/')
        self.assertEqual(response.status_code,200)
        self.assertContains(response,'공유하기')
        self.assertContains(response,'좋아요')
        self.assertContains(response,'댓글')
        self.assertContains(response,'로그인하고 댓글 쓰기')

    def test_news_like_is_member_only_and_toggles_for_current_user(self):
        from django.contrib.auth import get_user_model
        link=self.add('like')
        ident=sha256(link.encode()).hexdigest()
        self.assertEqual(self.client.post('/newsroom/'+ident+'/like/').status_code,302)
        user=get_user_model().objects.create_user(username='news-liker')
        self.client.force_login(user)
        self.assertEqual(self.client.post('/newsroom/'+ident+'/like/').status_code,302)
        response=self.client.get('/newsroom/'+ident+'/')
        self.assertContains(response,'aria-pressed="true"')
        self.assertContains(response,'좋아요 1')
        self.assertEqual(self.client.post('/newsroom/'+ident+'/like/').status_code,302)
        response=self.client.get('/newsroom/'+ident+'/')
        self.assertContains(response,'aria-pressed="false"')
        self.assertContains(response,'좋아요 0')

    def test_news_comment_is_member_only_saved_and_escaped(self):
        from django.contrib.auth import get_user_model
        from .models import NewsComment
        link=self.add('comment')
        ident=sha256(link.encode()).hexdigest()
        payload={'body':'<script>alert(1)</script>태국 뉴스에 남기는 검증 댓글입니다.'}
        self.assertEqual(self.client.post('/newsroom/'+ident+'/comments/',payload).status_code,302)
        user=get_user_model().objects.create_user(username='news-commenter')
        self.client.force_login(user)
        self.assertEqual(self.client.post('/newsroom/'+ident+'/comments/',payload).status_code,302)
        self.assertEqual(NewsComment.objects.get().article_id,ident)
        detail=self.client.get('/newsroom/'+ident+'/')
        self.assertContains(detail,'&lt;script&gt;alert(1)&lt;/script&gt;')
        self.assertNotContains(detail,'<script>alert(1)</script>')

    def test_hidden_news_comments_are_not_rendered_publicly(self):
        from django.contrib.auth import get_user_model
        from .models import NewsComment
        link=self.add('hidden-comment')
        ident=sha256(link.encode()).hexdigest()
        author=get_user_model().objects.create_user(username='hidden-news-comment-author')
        NewsComment.objects.create(
            article_id=ident,
            author=author,
            body='This hidden comment must not be public.',
            status=NewsComment.Status.HIDDEN,
        )
        response=self.client.get('/newsroom/'+ident+'/')
        self.assertEqual(response.status_code,200)
        self.assertNotContains(response,'This hidden comment must not be public.')

    def test_news_comment_rejects_short_and_hidden_article_writes(self):
        from django.contrib.auth import get_user_model
        from .models import NewsComment
        link=self.add('comment-validation')
        ident=sha256(link.encode()).hexdigest()
        user=get_user_model().objects.create_user(username='news-comment-validation')
        self.client.force_login(user)
        invalid=self.client.post('/newsroom/'+ident+'/comments/',{'body':'too'})
        self.assertEqual(invalid.status_code,400)
        self.assertContains(invalid,'aria-invalid="true"',status_code=400)
        self.assertContains(invalid,'aria-describedby="news-comment-error"',status_code=400)
        self.assertEqual(NewsComment.objects.count(),0)
        self.sql('INSERT INTO hidden_links VALUES (?)',(link,))
        self.assertEqual(self.client.post('/newsroom/'+ident+'/comments/',{'body':'이 뉴스는 공개 대상이 아니므로 댓글이 저장되면 안 됩니다.'}).status_code,404)
        self.assertEqual(NewsComment.objects.count(),0)

    def test_operator_can_hide_and_restore_news_article(self):
        from django.contrib.auth import get_user_model
        from django.test import Client
        from .models import AuditEvent, HiddenNewsArticle

        User = get_user_model()
        staff = User.objects.create_user(username='news-operator', is_staff=True)
        member = User.objects.create_user(username='news-member')
        inactive_staff = User.objects.create_user(username='news-inactive-staff', is_staff=True, is_active=False)

        link = self.add('operator-hide-target', title_ko='운영자 숨김 테스트 기사')
        ident = sha256(link.encode()).hexdigest()
        global_link = self.add('operator-hide-global', region='글로벌', title_ko='운영자 숨김 글로벌 기사')
        global_ident = sha256(global_link.encode()).hexdigest()

        for user in (None, member, inactive_staff):
            if user:
                self.client.force_login(user)
            else:
                self.client.logout()
            self.assertNotContains(self.client.get('/newsroom/'), '숨긴 기사 관리')
            self.assertNotContains(self.client.get(f'/newsroom/{ident}/'), '기사 삭제(숨김)')
            self.assertEqual(self.client.get('/newsroom/operator/hidden/').status_code, 403)
            self.assertEqual(self.client.post(f'/newsroom/{ident}/operator/', {'action': 'hide'}).status_code, 403)
            self.assertEqual(self.client.post(f'/newsroom/{ident}/operator/', {'action': 'restore'}).status_code, 403)

        self.client.force_login(staff)
        self.assertContains(self.client.get('/newsroom/'), '숨긴 기사 관리')
        self.assertContains(self.client.get(f'/newsroom/{ident}/'), '기사 삭제(숨김)')
        self.assertContains(self.client.get(f'/newsroom/{ident}/'), '숨긴 기사 관리')

        hide_response = self.client.post(f'/newsroom/{ident}/operator/', {'action': 'hide'})
        self.assertRedirects(hide_response, '/newsroom/', fetch_redirect_response=False)
        self.assertTrue(HiddenNewsArticle.objects.filter(article_id=ident, hidden_by=staff).exists())
        self.assertTrue(AuditEvent.objects.filter(actor=staff, action='news.hide', target_type='newsarticle', target_id=ident).exists())

        self.assertNotContains(self.client.get('/'), '운영자 숨김 테스트 기사')
        self.assertNotContains(self.client.get('/newsroom/'), '운영자 숨김 테스트 기사')
        self.assertNotContains(self.client.get('/api/v1/news/'), '운영자 숨김 테스트 기사')
        self.assertEqual(self.client.get(f'/newsroom/{ident}/').status_code, 404)
        self.assertEqual(self.client.get(f'/api/v1/news/{ident}/').status_code, 404)
        self.assertEqual(news.sitemap_article_count(), 0)
        self.assertEqual(news.sitemap_articles(), [])
        self.assertEqual(
            self.client.post(f'/newsroom/{ident}/comments/', {'body': '숨겨진 기사에는 댓글이 달리면 안 됩니다.'}).status_code,
            404,
        )
        self.assertContains(self.client.get('/newsroom/operator/hidden/'), '운영자 숨김 테스트 기사')

        global_hide = self.client.post(f'/newsroom/{global_ident}/operator/?from=%3Ffeed%3Dglobal', {'action': 'hide'})
        self.assertRedirects(global_hide, '/economic-news/', fetch_redirect_response=False)
        self.assertEqual(self.client.get(f'/newsroom/{global_ident}/').status_code, 404)

        restore_response = self.client.post(f'/newsroom/{ident}/operator/', {'action': 'restore'})
        self.assertRedirects(restore_response, '/newsroom/operator/hidden/', fetch_redirect_response=False)
        self.assertFalse(HiddenNewsArticle.objects.filter(article_id=ident).exists())
        self.assertTrue(AuditEvent.objects.filter(actor=staff, action='news.restore', target_type='newsarticle', target_id=ident).exists())
        self.assertEqual(self.client.get(f'/newsroom/{ident}/').status_code, 200)
        self.assertContains(self.client.get('/newsroom/'), '운영자 숨김 테스트 기사')
        self.assertEqual(news.sitemap_article_count(), 1)

        self.assertEqual(self.client.post(f'/newsroom/{ident}/operator/', {'action': 'unknown'}).status_code, 400)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(staff)
        self.assertEqual(csrf_client.post(f'/newsroom/{ident}/operator/', {'action': 'hide'}).status_code, 403)
        self.assertEqual(csrf_client.get(f'/newsroom/{ident}/operator/').status_code, 405)

    def test_visibility_uses_string_range_and_index(self):
        import inspect
        from django.utils import timezone

        for index in range(20):
            self.add(f'plan-{index}')
        self.sql('CREATE INDEX idx_articles_region_status_published ON articles(region, post_status, published_at DESC)')
        self.sql('ANALYZE')
        source = inspect.getsource(news.visibility)
        self.assertNotIn('julianday', source)
        self.assertNotIn('safe_url(a.link)', source)
        with news.open_news() as conn:
            conditions, params = news.visibility(conn)
            plan = conn.execute(
                'EXPLAIN QUERY PLAN SELECT a.link FROM articles a WHERE '
                + ' AND '.join(conditions)
                + ' ORDER BY a.published_at DESC,a.link LIMIT ?',
                params + [20],
            ).fetchall()
            detail = ' '.join(row[3] for row in plan)
        self.assertIn('SEARCH a USING INDEX idx_articles_region_status_published', detail)
        self.assertIn('published_at>', detail)
        self.assertIn('published_at<', detail)

    def test_string_range_keeps_security_and_window_contract(self):
        from datetime import timedelta

        from django.utils import timezone

        now = timezone.now()
        z_now = self.add('window-z-now', published_at=now.strftime('%Y-%m-%dT%H:%M:%SZ'))
        in_window = self.add('window-in', published_at=(now - timedelta(days=29)).strftime('%Y-%m-%dT%H:%M:%SZ'))
        grace = self.add('window-grace', published_at=(now + timedelta(seconds=30)).isoformat())
        creds = self.add('window-creds', link='https://user:secret@example.org/a2')
        spaced = self.add('window-space', link='https://example.org/a b')
        self.add('window-useronly', link='https://user@example.org/a3')
        self.add('window-future', published_at=(now + timedelta(minutes=5)).isoformat())
        self.add('window-old', published_at=(now - timedelta(days=31)).strftime('%Y-%m-%dT%H:%M:%SZ'))

        result = news.list_articles()
        self.assertEqual(result.total, 3)
        self.assertEqual(
            {item['id'] for item in result.items},
            {sha256(link.encode()).hexdigest() for link in (z_now, in_window, grace)},
        )
        self.assertIsNone(news.get_article(sha256(creds.encode()).hexdigest()))
        self.assertIsNone(news.get_article(sha256(spaced.encode()).hexdigest()))

    def test_get_article_uses_public_id_mapping_then_falls_back(self):
        mapped = self.add('mapped')
        unbackfilled = self.add('unbackfilled')
        hidden = self.add('mapped-hidden')
        self.sql('INSERT INTO hidden_links VALUES (?)', (hidden,))
        self.sql('CREATE TABLE article_public_ids(public_id TEXT PRIMARY KEY, link TEXT)')
        self.sql(
            'INSERT INTO article_public_ids VALUES (?,?)',
            (sha256(mapped.encode()).hexdigest(), mapped),
        )
        self.sql(
            'INSERT INTO article_public_ids VALUES (?,?)',
            (sha256(hidden.encode()).hexdigest(), hidden),
        )

        found = news.get_article(sha256(mapped.encode()).hexdigest())
        self.assertIsNotNone(found)
        self.assertEqual(found['source_url'], mapped)
        self.assertIsNone(news.get_article(sha256(hidden.encode()).hexdigest()))
        # Not backfilled into the mapping yet: the old UDF lookup still finds it.
        self.assertIsNotNone(news.get_article(sha256(unbackfilled.encode()).hexdigest()))

    def test_get_article_uses_public_id_column_when_present(self):
        link = self.add('column-mapped')
        ident = sha256(link.encode()).hexdigest()
        self.sql('ALTER TABLE articles ADD COLUMN public_id TEXT')
        self.sql('UPDATE articles SET public_id=? WHERE link=?', (ident, link))
        self.sql('CREATE INDEX idx_articles_public_id ON articles(public_id)')

        found = news.get_article(ident)
        self.assertIsNotNone(found)
        self.assertEqual(found['id'], ident)

    def test_list_cache_invalidates_when_db_changes_and_clears(self):
        self.add('cache-first')
        self.assertEqual(news.list_articles().total, 1)
        news.clear_news_cache()
        self.add('cache-second')
        self.assertEqual(news.list_articles().total, 2)
        # No explicit clear: the DB file stat is part of the cache key.
        self.add('cache-third')
        self.assertEqual(news.list_articles().total, 3)

    def test_duplicate_summary_is_cleaned(self):
        self.add('dup-summary', title_ko='중복 제목 뉴스', summary_ko='중복 제목 뉴스')
        self.add('prefix-summary', title_ko='실제 제목', summary_ko='실제 제목 실제 요약 내용입니다')
        self.add('normal-summary', title_ko='일반 제목', summary_ko='일반 요약 내용입니다')

        items = {item['title']: item for item in news.list_articles().items}
        self.assertEqual(items['중복 제목 뉴스']['summary'], '')
        self.assertEqual(items['실제 제목']['summary'], '실제 요약 내용입니다')
        self.assertEqual(items['일반 제목']['summary'], '일반 요약 내용입니다')
        self.assertEqual(news.clean_summary('제목 입니다.', '제목입니다'), '')

    def test_perf_index_script_is_idempotent_and_supports_dry_run(self):
        from django.utils import timezone

        script = Path(__file__).resolve().parents[2] / 'deploy' / 'scripts' / 'add_news_perf_indexes.py'
        db = Path(self.tmp.name) / 'perf.sqlite3'
        recent_link = 'https://example.org/recent'
        with sqlite3.connect(db) as conn:
            conn.execute('CREATE TABLE articles(link TEXT, region TEXT, post_status TEXT, published_at TEXT)')
            conn.execute('INSERT INTO articles VALUES (?,?,?,?)', (recent_link, '태국', 'ready', timezone.now().isoformat()))
            conn.execute('INSERT INTO articles VALUES (?,?,?,?)', ('https://example.org/old', '태국', 'ready', '2000-01-01T00:00:00Z'))

        dry = subprocess.run(
            [sys.executable, str(script), str(db), '--dry-run'],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn('dry-run', dry.stdout)
        with sqlite3.connect(db) as conn:
            names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn('article_public_ids', names)

        for _ in range(2):
            run = subprocess.run(
                [sys.executable, str(script), str(db)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(run.returncode, 0, run.stderr)
        with sqlite3.connect(db) as conn:
            rows = conn.execute('SELECT public_id, link FROM article_public_ids').fetchall()
            indexes = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
            mode = conn.execute('PRAGMA journal_mode').fetchone()[0]
        self.assertEqual(rows, [(sha256(recent_link.encode()).hexdigest(), recent_link)])
        self.assertIn('idx_articles_region_status_published', indexes)
        self.assertEqual(mode, 'wal')

    def test_global_economic_news_balances_crypto_geo_macro_and_dedupes(self):
        from datetime import timedelta
        from django.utils import timezone

        now = timezone.now()
        with sqlite3.connect(self.path) as c:
            c.execute("ALTER TABLE articles ADD COLUMN asset TEXT DEFAULT '시장'")
        for i in range(15):
            self.add(
                f'crypto-{i}',
                region='글로벌',
                category='이더리움·알트' if i < 6 else '시장·가격',
                source='Bitcoin Magazine' if i < 5 else f'CryptoSource{i % 4}',
                title_ko=(
                    f'미국 판사, CFTC 단일 주식 영구 선물 승인 차단 {i} - 비트코인 매거진'
                    if i < 3 else f'비트코인 급등 분석 리포트 {i}호 - 비트코인 매거진'
                ),
                published_at=(now - timedelta(minutes=i)).isoformat(),
            )
            with sqlite3.connect(self.path) as c:
                c.execute("UPDATE articles SET asset='BTC' WHERE link=?", (f'https://example.org/crypto-{i}',))
        macro_titles = [
            '연준 기준금리 동결 전망과 국채 수익률 반등',
            '일본은행 추가 인상 가능성에 엔화 강세 전환',
            '유럽중앙은행 인플레이션 둔화 보고서 발표',
            '미국 10년물 국채 입찰 수요 예상치 상회',
            '중국 제조업 구매관리자지수 회복세 뚜렷',
            '국제유가 원유 재고 감소에 배럴당 2% 상승',
            '금값 달러 약세와 안전자산 선호로 사상 최고',
            '뉴욕증시 나스닥 빅테크 실적 기대에 강보합',
            '독일 자동차 수출 감소로 무역흑자 축소',
            '글로벌 해운 운임지수 3주 연속 하락세',
            '영국 소비자물가 상승률 목표치 근접 확인',
            '호주 원자재 철광석 가격 반등과 광산주 상승',
        ]
        for i, title in enumerate(macro_titles):
            self.add(
                f'macro-{i}',
                region='글로벌',
                category='거시경제',
                source=f'MacroSource{i % 6}',
                title_ko=title,
                published_at=(now - timedelta(minutes=30 + i)).isoformat(),
            )
        geo_titles = [
            '중동 외교 회담 재개 움직임과 휴전 논의',
            '유엔 안보리 긴급 회의 소집 및 결의안 표결',
            '동남아 해양 안보 협력 강화 합의문 채택',
            '북대서양조약기구 방위비 증액 계획 발표',
            '남미 주요국 통상 갈등 완화 협의 진행',
            '유럽 에너지 공급망 다변화 정상회담 개최',
        ]
        for i, title in enumerate(geo_titles):
            self.add(
                f'geo-{i}',
                region='글로벌',
                category='지정학',
                source='SBHNews' if i < 4 else 'Al Jazeera',
                title_ko=title,
                published_at=(now - timedelta(minutes=60 + i)).isoformat(),
            )
        news.clear_news_cache()
        page = news.list_articles(page=1, page_size=20, region='글로벌')
        self.assertEqual(len(page.items), 20)
        crypto_count = sum(1 for item in page.items if '비트코인' in item['title'] or 'CFTC' in item['title'])
        geo_count = sum(1 for item in page.items if item['category'] == '지정학')
        macro_count = sum(1 for item in page.items if item['category'] == '거시경제')
        self.assertLessEqual(crypto_count, 4)
        self.assertLessEqual(geo_count, 4)
        self.assertGreaterEqual(macro_count, 12)
        for item in page.items:
            self.assertNotIn(' - 비트코인 매거진', item['title'])
        from collections import Counter
        self.assertLessEqual(max(Counter(item['source'] for item in page.items).values()), 2)
        # Explicit category filter bypasses the balanced cap.
        filtered = news.list_articles(page=1, page_size=20, region='글로벌', category='이더리움·알트', include_categories=True)
        self.assertEqual(filtered.total, 6)
        self.assertEqual(len(filtered.items), 6)
        # Page 2 does not repeat Page 1 articles.
        page2 = news.list_articles(page=2, page_size=20, region='글로벌')
        self.assertFalse({x['id'] for x in page.items} & {x['id'] for x in page2.items})

    def test_hidden_sources_blocks_regional_variants_and_reclassifies_general(self):
        self.sql('INSERT INTO settings VALUES (?,?)', ('hidden_sources', json.dumps(['Yahoo Finance'])))
        self.add('yf-main', region='글로벌', source='Yahoo Finance', original_source='Yahoo Finance', title_ko='야후 메인 기사')
        self.add('yf-au', region='글로벌', source='Google News · ETF', original_source='Yahoo Finance Australia', title_ko='야후 호주 기사')
        self.add('yf-ca', region='글로벌', source='Google News · ETF', original_source='Yahoo! Finance Canada', title_ko='야후 캐나다 기사')
        self.add('yf-uk', region='글로벌', source='Google News · ETF', original_source='Yahoo Finance UK', title_ko='야후 영국 기사')
        self.add('keep-fed', region='글로벌', source='Federal Reserve', original_source='Federal Reserve', category='일반', title_ko='연준 기준금리 동결 시사 및 국채 수익률 변동')
        news.clear_news_cache()
        page = news.list_articles(page=1, page_size=20, region='글로벌')
        self.assertEqual([item['title'] for item in page.items], ['연준 기준금리 동결 시사 및 국채 수익률 변동'])
        self.assertEqual(page.items[0]['category'], '금리')
