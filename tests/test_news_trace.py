import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ai_daily import report, service, sources, store, traceback_news as trace


class TraceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.mock(store, 'data_dir', self.path)
        self.now = datetime.now(sources.TZ)
        self.cfg = SimpleNamespace(ENABLE_OFFICIAL=True, ENABLE_TENCENT=True, TAVILY_API_KEY='dummy',
                                   MAX_OFFICIAL_ENTRIES=32, MAX_REPORT_CHARS=4000, LOOKBACK_HOURS=48,
                                   EVENT_STAMPS_ENABLED=False, PUSH_CHAT_KEYS='')
        self.url = 'https://about.fb.com/news/2026/12/introducing-muse/'
        self.ref = dict(date=self.now.strftime('%Y%m%d'), text='一、Meta 发布 Muse Video 2\n1.短片生成。')
        self.identity = ('Meta','musevideo2')
        self.stats = dict(requests=0, errors=0, verified=0)
        self.page = ('<meta property="article:published_time" content="'+(self.now-timedelta(hours=1)).isoformat()+'">'
                     '<h1>Introducing Muse Video 2</h1><p>Muse Video 2 ' + 'video generation. '*10 + '</p>')

    def mock(self, obj, name, value):
        p = patch.object(obj, name, return_value=value)
        self.addCleanup(p.stop)
        return p.start()

    def resolve(self):
        return asyncio.run(trace.enrich(self.cfg,self.now,None,self.ref,[],{},self.stats))

    def test_different_events_and_versions(self):
        known=set(trace.models('Gemini Decision 2 / Lyria 4 / Gemini Titanium'))
        lines=['谷歌上线音乐模型Lyria 4，单首最长5分钟','谷歌推出决策模型Gemini Decision 2','谷歌发布网络安全模型Gemini Titanium，在Chrome中找出漏洞',
               'Lyria 4 API 开放','谷歌发布 Lyria 4.1','Lyria 4 降价','发布 Lyria 4 Pro','谷歌发布 Gemini Titanium，开放 API','发布 Lyria 4 和 Seedance 2.6']
        original={'text':'\n'.join(f'{i}、{x}\n1.正文' for i,x in zip('一二三四五六七八九',lines))}
        filtered,count=trace.filter_issue(original,known)
        self.assertEqual(count,3)
        for title in lines[3:]:self.assertIn(title,filtered['text'])
        self.assertEqual(original['text'].count('正文'),9)
        self.assertFalse(trace.release_keys('GPT-6.3 Astra满分通过ARC-AGI-3'))

    def test_official_post_filter_keeps_followup(self):
        data=dict(items=[dict(official_refs=['O1'],model_name='Lyria 4',event_type='major_version')],
                  tencent_only=[dict(title='谷歌推出 Lyria 4'),dict(title='谷歌发布 Lyria 4 定价公布')],unverified=[])
        trace.filter_reprints(data,set())
        self.assertEqual(len(data['items']),1)
        self.assertEqual(len(data['tencent_only']),1)
        self.assertIn('定价',data['tencent_only'][0]['title'])

    def test_search_cache_and_limits(self):
        api=self.mock(trace,'_urls',[self.url]);self.mock(trace,'_request',self.page)
        self.assertEqual(self.resolve()[0]['ref'],'O1');self.assertEqual(self.resolve()[0]['url'],self.url)
        api.assert_called_once_with('dummy','Meta','Muse Video 2')
        for n in range(7):self.assertTrue(trace._reserve(('test',str(n))))
        self.assertFalse(trace._reserve(('test','8')))
        self.assertNotIn('dummy',(self.path/'trace_budget.json').read_text())
        self.assertNotIn('dummy',(self.path/'trace_cache.json').read_text())

    def test_monthly_cap_and_corrupt_budget(self):
        ledger=self.path/'trace_budget.json';ledger.write_text(json.dumps({self.now.strftime('%Y-%m-01'):['x']*300}))
        api=self.mock(trace,'_urls',[]);self.assertEqual(self.resolve(),[])
        ledger.write_text('bad');self.assertEqual(self.resolve(),[]);api.assert_not_called()
        self.assertEqual(ledger.read_text(),'bad')

    def test_no_key_or_disabled(self):
        api=self.mock(trace,'_urls',[]);self.cfg.TAVILY_API_KEY='';self.resolve()
        self.cfg.TAVILY_API_KEY='dummy';self.cfg.ENABLE_OFFICIAL=False;self.resolve();api.assert_not_called()

    def test_refuse_untrusted_links(self):
        self.mock(trace,'_urls',['http://about.fb.com/news/1','https://about.fb.com.evil.example/news/x',
            'https://about.fb.com:443/news/x','https://about.fb.com/news/../x','https://about.fb.com/news/?next=foo',
            'https://about.fb.com/login/','https://192.0.2.1/news/x'])
        fetch=self.mock(trace,'_request',self.page);self.assertEqual(self.resolve(),[]);fetch.assert_not_called()
        self.assertIsNone(trace._NoRedirect().redirect_request(None,None,302,'',{},'https://example.org'))

    def test_reject_old_wrong_or_empty_source(self):
        for page in [self.page.replace('Video 2','Video 2.1'),self.page.replace('Video 2','Video 2 Pro'),
                     self.page.replace('article:published_time','modified_time'),self.page.split('<p>')[0],
                     self.page.replace('Introducing','Benchmark'),self.page.replace('Introducing','Review')]:
            self.assertIsNone(trace.verify(self.url,page,self.identity,self.now,self.now-timedelta(days=1)))
        self.assertIsNone(trace.verify(self.url,self.page,self.identity,self.now,self.now-timedelta(minutes=1)))

    def test_redirect_must_stay_on_official_article(self):
        from urllib.error import HTTPError
        request=self.mock(trace,'_request',None)
        request.side_effect=[HTTPError(self.url,301,'redirect',{'Location':self.url},None),self.page]
        self.assertEqual(trace._fetch_article(self.url.rstrip('/'),'Meta'),(self.url,self.page))
        request.reset_mock();request.side_effect=HTTPError(self.url,302,'redirect',{'Location':'https://example.org/news/x'},None)
        with self.assertRaises(ValueError):trace._fetch_article(self.url,'Meta')
        request.assert_called_once_with(self.url)

    def test_reject_misattributed_numbers_and_version(self):
        self.mock(trace,'_urls',[self.url]);self.mock(trace,'_request',self.page);rows=self.resolve()
        for name,claim in [('Muse Video 2','满分通过 ARC-AGI-3'),('Muse Video 2','效率提升20倍'),('Muse Video 3','发布')]:
            obj={'items':[dict(model_name=name,what_it_does=claim,official_refs=['O1'])]}
            self.assertEqual(report.validate_report(obj,rows,None)['items'],[])

    def test_omitted_headline_needs_slug_lead_and_body(self):
        page=self.page.replace('Introducing Muse Video 2','Introducing new Muse features')
        page='<meta property="og:description" content="Introducing Muse Video 2">'+page
        url=self.url.replace('muse/','muse-video-2/')
        args=(self.identity,self.now,self.now-timedelta(days=1))
        self.assertTrue(trace.verify(url,page,*args))
        self.assertIsNone(trace.verify(self.url,page,*args))
        self.assertIsNone(trace.verify(url,page.replace('<p>Muse Video 2','<p>Muse Video 1'),*args))

    def test_all_old_skips_both_calls_and_keeps_history(self):
        old=(self.now-timedelta(days=1)).date().isoformat()
        store.save_report(dict(date=old,items=[dict(model_name='Muse Video 2',event_type='major_version',official_sources=[dict(title='Muse Video 2',url=self.url)])]),old)
        self.mock(service,'get_config',self.cfg);self.mock(sources,'collect_official',[]);self.mock(sources,'find_tencent_article',self.ref)
        api=self.mock(trace,'_urls',[]);model=self.mock(report,'call_llm',None);push=self.mock(service,'push_report',[])
        result=asyncio.run(service.run_once(push=True,trigger='auto'))
        self.assertTrue(result['skipped']);self.assertEqual(store.load_latest()['date'],old)
        api.assert_not_called();model.assert_not_called();push.assert_not_called()

    def test_meta_feed_excludes_non_ai_and_untrusted_urls(self):
        source=next(x for x in sources.OFFICIAL_SOURCES if x['id']=='meta')
        feed='<rss><channel>'+''.join(f'<item><title>{title}</title><link>{url}</link><pubDate>{self.now.isoformat()}</pubDate></item>' for title,url in [('Introducing Muse Video 2',self.url),('Holiday greetings',self.url),('AI release','https://example.org/')])+'</channel></rss>'
        self.mock(sources,'_http_get_text',feed);self.cfg.FETCH_TIMEOUT=5
        self.assertEqual(len(sources._fetch_rss(source,self.now,self.cfg)),1)

    def test_daily_one_model_call_and_no_send(self):
        self.mock(service,'get_config',self.cfg);self.mock(sources,'collect_official',[]);self.mock(sources,'find_tencent_article',self.ref)
        self.mock(trace,'_urls',[self.url]);self.mock(trace,'_request',self.page);self.mock(service.card_mod,'render_cards',[])
        push=self.mock(service,'push_report',[])
        model=self.mock(report,'call_llm',(json.dumps({'items':[dict(model_name='Muse Video 2',official_refs=['O1'],event_type='major_version')]}),'mock'))
        result=asyncio.run(service.run_once(push=False))['report'];model.assert_awaited_once();push.assert_not_called()
        self.assertEqual(result['items'][0]['official_sources'][0]['url'],self.url)
        self.assertEqual(result['provenance']['verified'],1)
        self.assertNotIn('dummy',model.call_args.args[0]);self.assertNotIn('dummy',json.dumps(result))

    def test_outage_preserves_secondary_and_never_retries_search(self):
        self.mock(service,'get_config',self.cfg);self.mock(sources,'collect_official',[]);self.mock(sources,'find_tencent_article',self.ref)
        api=self.mock(trace,'_urls',[]);api.side_effect=TimeoutError('test');self.mock(service.card_mod,'render_cards',[])
        model=self.mock(report,'call_llm',(json.dumps({'tencent_only':[dict(title='Meta 发布 Muse Video 2',tencent_quote='短片生成')]}),'mock'))
        result=asyncio.run(service.run_once())['report'];self.assertEqual(len(result['tencent_only']),1)
        self.assertEqual(result['provenance']['errors'],1);self.resolve();api.assert_called_once();model.assert_awaited_once()
