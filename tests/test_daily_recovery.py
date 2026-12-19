import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from ai_daily import service, store, sources


class Recovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cfg = SimpleNamespace(ENABLE_OFFICIAL=True, ENABLE_TENCENT=False, MAX_OFFICIAL_ENTRIES=32,
                              MAX_REPORT_CHARS=4000, EVENT_STAMPS_ENABLED=False, PUSH_CHAT_KEYS='a,b')
        self.cfg = cfg
        self.now = datetime.now(sources.TZ)
        item = dict(ref='O1', title='Release', url='https://example.org/a', summary='sample')
        raw = json.dumps({'items': [dict(official_refs=['O1'], model_name='Release')]})
        def mock(mod, key, value):
            p = patch.object(mod, key, return_value=value)
            self.addCleanup(p.stop)
            return p.start()
        mock(store, 'data_dir', Path(temp.name))
        mock(service, 'get_config', cfg)
        mock(service.card_mod, 'render_cards', [])
        self.fetch = mock(sources, 'collect_official', [item])
        self.model = mock(service.report_mod, 'call_llm', (raw, 'fake'))
        self.push = mock(service, 'push_report', [])
        store.save_seen({'initialized':True, 'urls':{}, 'titles':{}})

    def run_daily(self):
        return asyncio.run(service.run_once(push=True, trigger='auto'))

    def test_503_preserves_material_and_reuses_without_publishing_error(self):
        self.model.side_effect = RuntimeError('503')
        with self.assertRaises(RuntimeError): self.run_daily()
        state = store.load_state()
        self.assertNotIn('last_success_ts', state)
        self.assertNotIn('last_run_date', state)
        self.assertFalse(store.load_latest())
        self.assertFalse(store.load_seen()['urls'])
        self.push.assert_not_called()
        self.assertTrue(self.run_daily()['skipped'])
        state['last_failure_ts'] = 0
        store.save_state(state)
        self.model.side_effect = None
        self.run_daily()
        self.assertEqual(self.fetch.await_count, 1)
        self.assertEqual(self.push.await_count, 2)
        self.assertFalse(store.load_state().get('daily_retry_input'))

    def setup_issue(self):
        previous = (self.now - timedelta(days=1)).date()
        issue = previous.strftime('%Y%m%d')
        ref = dict(date=issue, text='Release 旧稿专属内容', url='https://example.org/old')
        store.save_report({'reference':ref, 'date':previous.isoformat()},previous.isoformat())
        self.cfg.ENABLE_TENCENT = True
        return dict(ref,url='https://example.org/mirror')

    def test_reused_issue_preserves_official_comparison_only(self):
        ref=self.setup_issue()
        self.model.return_value=(json.dumps({'items':[{'model_name':'Release','official_refs':['O1']},
            {'model_name':'旧稿专属内容','official_refs':['invalid']}],
            'tencent_only':[{'title':'改写标题'}], 'unverified':[{'title':'换个说法'}]}),'fake')
        with patch.object(sources,'find_tencent_article',return_value=ref):
            r=self.run_daily()['report']
        self.assertNotIn('旧稿专属内容',self.model.call_args.args[0])
        self.assertEqual(len(r['items']),1)
        self.assertTrue(r['items'][0]['tencent_match'])
        self.assertEqual(r['reference']['date'],ref['date'])
        self.assertFalse(r['tencent_only'] or r['unverified'])

    def test_old_only_skips_without_overwriting_latest(self):
        ref=self.setup_issue(); previous=store.load_latest()
        self.fetch.return_value=[]
        with patch.object(sources,'find_tencent_article',return_value=ref):
            self.assertTrue(self.run_daily()['skipped'])
            self.assertTrue(self.run_daily()['skipped'])
        self.assertEqual(self.fetch.await_count,1)
        self.assertEqual(store.load_latest(),previous)
        self.model.assert_not_called(); self.push.assert_not_called()

    def test_fallback_and_same_day_do_not_consume_issue(self):
        ref=self.setup_issue(); day=self.now.date().isoformat()
        old=store.load_latest(); old['model_group']='fallback';store.save_report(old,old['date'])
        store.save_report({'reference':ref},day)
        self.assertFalse(service._issue_already_used(ref,day))
        self.assertFalse(service._issue_already_used({'date':'2026' '0230'},day))

    def test_weekly_failure_never_publishes(self):
        with patch.object(service.weekly_mod, 'build_candidates',return_value=[{'ref':'W1'}]),patch.object(store,'save_weekly') as save:
            self.fetch.return_value=[]
            for error in (RuntimeError('503'), ('{"items":[{"candidate_refs":["W999"]}]}','fake')):
                self.model.side_effect=[error]
                with self.assertRaisesRegex(RuntimeError,'未发布'):
                    asyncio.run(service.run_weekly_once(push=True,trigger='auto'))
            save.assert_not_called(); self.push.assert_not_called()
            state=store.load_state()
            self.assertNotIn('last_weekly_run_date',state)
            self.assertNotIn('last_weekly_success_ts',state)
            self.assertEqual(state['weekly_failures'],2)

    def test_rerun_keeps_four_items_and_unique_refs(self):
        day=self.now.date().isoformat()
        old=[dict(ref=f'O{i}',url=f'https://example.org/{i}',title=f'old{i}') for i in range(1,5)]
        rep={'date':day,'official':old,'items':[dict(model_name=o['title'],official_refs=[o['ref']],official_sources=[o]) for o in old]}
        store.save_report(rep,day)
        seen=store.load_seen();service._mark_report_seen(seen,rep,day);store.save_seen(seen)
        self.fetch.return_value=old+self.fetch.return_value
        out=asyncio.run(service.run_once())['report']
        self.assertEqual(len(out['items']),5)
        self.assertEqual([i['official_refs'] for i in out['items']],[[f'O{i}'] for i in range(1,6)])
        self.assertEqual(out['items'][-1]['official_sources'][0]['ref'],'O5')
        self.assertTrue(asyncio.run(service.run_once())['skipped'])
        self.assertEqual(len(store.load_latest()['items']),5)
        self.model.assert_awaited_once()

    def test_duplicate_only_is_normal(self):
        self.cfg.ENABLE_TENCENT=True
        self.fetch.return_value=[]
        store.save_seen({'initialized':True,'urls':{},'titles':{'oldnews':'earlier'}})
        self.model.return_value=('{"tencent_only":[{"title":"Old news","tencent_quote":"Old news"}]}','fake')
        with patch.object(sources,'find_tencent_article',return_value={'text':'Old news','date':'2026' '1219'}):
            self.assertTrue(self.run_daily()['skipped'])
            self.assertTrue(self.run_daily()['skipped'])
        self.model.assert_awaited_once();self.push.assert_not_called()
        self.assertEqual(store.load_state()['daily_failures'],0)

    def test_empty_scan_no_model(self):
        self.fetch.return_value=[]
        self.assertTrue(self.run_daily()['skipped'])
        self.model.assert_not_called(); self.push.assert_not_called()

    def test_source_outage_not_empty(self):
        self.cfg.ENABLE_TENCENT=True;self.fetch.return_value=[]
        def failed(cfg,now,failures):failures.append('tencent')
        with patch.object(sources,'find_tencent_article',side_effect=failed):
            with self.assertRaises(RuntimeError):self.run_daily()
        self.assertEqual(store.load_state()['daily_failures'],1)
        self.push.assert_not_called()

    def test_daily_retry_cap(self):
        self.model.side_effect = RuntimeError('503')
        for i in range(3):
            with self.assertRaises(RuntimeError): self.run_daily()
            store.save_state({**store.load_state(), 'last_failure_ts':0})
        self.assertTrue(self.run_daily()['skipped'])
        self.assertEqual(self.model.await_count, 3)
        self.push.assert_not_called()

    def test_only_failed_target_retries(self):
        self.push.side_effect = [[], ['err'], []]
        self.assertTrue(self.run_daily()['push_errors'])
        state = store.load_state()
        self.assertNotIn('last_push_date', state)
        self.assertEqual(state['daily_outbox'][0]['targets'], ['b'])
        asyncio.run(service._deliver_daily(self.cfg,self.now+timedelta(minutes=10)))
        self.assertEqual([c.kwargs['keys'] for c in self.push.await_args_list], [['a'],['b'],['b']])
        self.assertEqual(self.model.await_count, 1)
        self.assertFalse(store.load_state()['daily_outbox'])

    def test_write_interruption_before_seen(self):
        with patch.object(store, 'save_report', side_effect=OSError()):
            with self.assertRaises(OSError): self.run_daily()
        self.assertFalse(store.load_seen()['urls'])
        self.push.assert_not_called()
        service._commit_daily()
        self.assertTrue(store.load_latest())
        self.assertTrue(store.load_seen()['urls'])
        self.assertEqual(len(store.load_state()['daily_outbox']), 1)
        service._commit_daily()
        self.assertEqual(len(store.load_state()['daily_outbox']), 1)

    def test_overlap_and_source_error(self):
        ts = self.now.timestamp()-86400
        store.save_state({'last_success_ts':ts})
        items = self.fetch.return_value
        def partial(cfg, now, since, failed_sources):
            failed_sources.append('deepmind')
            return items
        self.fetch.side_effect = partial
        self.run_daily()
        self.assertEqual(self.fetch.call_args.kwargs['since'].timestamp(),ts-21600)
        self.assertEqual(store.load_state()['daily_source_errors'],['deepmind'])

    def test_failed_article_is_observable(self):
        page = '<urlset><url><loc>https://example.org/blog/1</loc><lastmod>'+self.now.isoformat()+'</lastmod></url></urlset>'
        cfg = SimpleNamespace(LOOKBACK_HOURS=48,FETCH_TIMEOUT=1)
        for fetch in (sources._fetch_minimax, sources._fetch_seed):
            failures=[]
            with patch.object(sources,'_http_get_text',side_effect=[page,TimeoutError()]):
                fetch({'url':'https://example.org'},self.now,cfg,None,failures)
            self.assertTrue(failures)

    def test_alert_overlap_per_source(self):
        ts=self.now.timestamp()
        store.save_alert_state({'scan_ts': ts-3600,'overlap_floor': ts-86400,'source_cursors':{'openai':ts-600}})
        self.cfg.LOOKBACK_HOURS=48
        self.fetch.return_value=[]
        asyncio.run(service.check_alerts_once(self.cfg,self.now))
        starts=self.fetch.call_args.kwargs['source_starts']
        self.assertEqual(starts['openai'].timestamp(),ts-22200)
        self.assertEqual(starts['deepmind'].timestamp(),ts-25200)
