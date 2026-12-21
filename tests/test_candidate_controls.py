import json
import unittest
import test_discovery as fixtures

class CandidateControlsTests(unittest.TestCase):
    setUp = fixtures.PipelineTests.setUp
    def test_filters_and_numeric_sort(self):
        scan=self.auto.start_scan()
        with self.service.connect() as db:
            for aid,bits in [(1,24),(2,16),(3,None)]:
                data={'artist':'Artist','title':str(aid),'library':{'files':[{'codec':'FLAC','bits':bits,'sample_rate_hz':44100}]}}
                db.execute("INSERT INTO discovery_items(scan_id,album_id,state,result_json) VALUES(?,?,'needs_review',?)",(scan['id'],aid,json.dumps(data)))
        self.assertEqual([x['album_id'] for x in self.auto.view_scan(scan['id'],bits='16')['items']],[2])
        self.assertEqual([x['album_id'] for x in self.auto.view_scan(scan['id'],sort='bits',direction='desc')['items']],[1,2,3])
        self.assertEqual(self.auto.view_scan(scan['id'],quality='unknown')['items'][0]['album_id'],3)
    def test_selected_retry_does_not_reset_other_rows(self):
        scan=self.run_scan()
        with self.service.connect() as db:db.execute("INSERT INTO discovery_items(scan_id,album_id,state) VALUES(?,2,'skipped')",(scan['id'],))
        result=self.auto.retry_selected(scan['id'],[1]);states={x['album_id']:x['state'] for x in result['items']}
        self.assertEqual(states,{1:'pending',2:'skipped'})
    run_scan=fixtures.PipelineTests.run_scan

    def test_catalog_failure_retains_new_library_quality(self):
        scan=self.auto.start_scan();self.auto.tick();self.auto.tick()
        def failure(aid):
            self.auto._last_library={'id':aid,'artist':'Artist','title':'Album','files':[{'codec':'FLAC','bits':24,'sample_rate_hz':44100}]}
            raise RuntimeError('catalog unavailable')
        self.auto.match=failure;self.auto.tick()
        item=self.auto.scan(scan['id'])['items'][0]
        self.assertEqual(item['library']['files'][0]['bits'],24)
        self.assertGreater(item['quality_checked_at'],0)
        self.assertEqual(item['state'],'needs_review')

    def test_lossy_without_bit_depth_is_filterable(self):
        scan = self.auto.start_scan()
        with self.service.connect() as db:
            data = {'library': {'files': [{'codec': 'MP3', 'bits': None, 'sample_rate_hz': 44100}]}}
            db.execute("INSERT INTO discovery_items(scan_id,album_id,state,result_json) VALUES(?,1,'needs_review',?)", (scan['id'], json.dumps(data)))
        self.assertEqual([row['album_id'] for row in self.auto.view_scan(scan['id'], quality='lossy')['items']], [1])

    def test_success_failure_and_requeue_dates_are_durable(self):
        from music_upgrader.discovery import AutomationService
        scan=self.run_scan();identifier=scan['id'];first=scan['items'][0]
        self.assertEqual(first['check_status'],'checked')
        self.assertGreater(first['last_checked_at'],0)
        queued=self.auto.retry_selected(identifier,[1])['items'][0]
        self.assertEqual(queued['check_status'],'queued')
        self.assertEqual(queued['last_checked_at'],first['last_checked_at'])
        self.metadata.search_editions=lambda query,refresh=False:{'items':[]}
        self.auto.match=lambda aid:(_ for _ in ()).throw(RuntimeError('synthetic failure'))
        # The prior batch must close, then a new scheduled window becomes due.
        self.auto.scheduler.select_item(self.auto)
        with self.service.connect() as db:db.execute('UPDATE discovery_schedule SET next_check_at=0')
        self.auto.tick()
        restarted=AutomationService(self.planning).scan(identifier)['items'][0]
        self.assertEqual(restarted['check_status'],'failed')
        self.assertGreaterEqual(restarted['last_checked_at'],first['last_checked_at'])

    def test_rate_limit_keeps_previous_date_and_marks_waiting(self):
        from music_upgrader.adapters import MetadataRateLimited
        scan=self.run_scan();stamp=scan['items'][0]['last_checked_at']
        self.auto.retry_selected(scan['id'],[1])
        self.metadata.search_editions=lambda query,refresh=False:{'items':[]}
        self.auto.match=lambda aid:(_ for _ in ()).throw(MetadataRateLimited(7))
        self.auto.scheduler.select_item(self.auto)
        with self.service.connect() as db:db.execute('UPDATE discovery_schedule SET next_check_at=0')
        self.auto.tick();item=self.auto.scan(scan['id'])['items'][0]
        self.assertEqual(item['state'],'pending')
        self.assertEqual(item['check_status'],'rate_limited')
        self.assertEqual(item['last_checked_at'],stamp)

    def test_date_boundaries_status_filters_and_unknown_dates(self):
        from datetime import datetime,timezone
        from music_upgrader.planning import PlanningError
        scan=self.auto.start_scan()
        day=int(datetime(2026,12,20,tzinfo=timezone.utc).timestamp()*1000)
        with self.service.connect() as db:
            for aid,stamp,status in [(1,day-1,'checked'),(2,day,'failed'),(3,day+86399999,'checked'),(4,day+86400000,'checked'),(5,None,None)]:
                data={'last_checked_at':stamp}
                if status:data['check_status']=status
                db.execute("INSERT INTO discovery_items(scan_id,album_id,state,result_json) VALUES(?,?,'needs_review',?)",(scan['id'],aid,json.dumps(data)))
        view=lambda **kw:self.auto.view_scan(scan['id'],**kw)['items']
        self.assertEqual([x['album_id'] for x in view(checked_from='2026-12-20',checked_to='2026-12-20')],[2,3])
        self.assertEqual([x['album_id'] for x in view(check_status='failed')],[2])
        self.assertEqual([x['album_id'] for x in view(checked='unrecorded')],[5])
        self.assertEqual(view(checked='unrecorded')[0]['check_status'],'not_recorded')
        self.assertEqual([x['album_id'] for x in view(sort='last_checked',direction='desc')],[4,3,2,1,5])
        self.assertEqual([x['album_id'] for x in view(sort='last_checked')],[1,2,3,4,5])
        for args in [dict(checked_from='bad'),dict(checked_to='2026-02-30'),dict(checked_from='2026-12-21',checked_to='2026-12-20')]:
            with self.subTest(args=args),self.assertRaises(PlanningError):view(**args)

    def test_failed_filter_and_counts_keep_queued_unresolved_errors(self):
        from music_upgrader.discovery_failures import DiscoveryFailures
        scan=self.auto.start_scan()
        with self.service.connect() as db:
            data={'artist':'Artist','title':'Album','check_status':'failed','last_checked_at':123}
            db.execute("INSERT INTO discovery_items(scan_id,album_id,state,result_json) VALUES(?,1,'needs_review',?)",(scan['id'],json.dumps(data)))
            DiscoveryFailures(self.service).fail(db,scan['id'],1,ValueError('private error'),'library','lidarr')
        self.auto.retry_selected(scan['id'],[1])
        result=self.auto.view_scan(scan['id'],check_status='failed')
        self.assertEqual(len(result['items']),1)
        self.assertEqual(result['items'][0]['check_status'],'queued')
        self.assertEqual(result['progress']['failed'],1)
        self.assertEqual(result['progress']['checked'],1)

    def test_browser_local_day_differs_from_utc_api_day(self):
        from datetime import datetime,timezone
        scan=self.auto.start_scan()
        stamp=int(datetime(2026,12,21,2,tzinfo=timezone.utc).timestamp()*1000)
        with self.service.connect() as db:
            db.execute("INSERT INTO discovery_items(scan_id,album_id,state,result_json) VALUES(?,1,'needs_review',?)",(scan['id'],json.dumps({'last_checked_at':stamp})))
        filters=dict(checked_from='2026-12-20',checked_to='2026-12-20')
        self.assertEqual(len(self.auto.view_scan(scan['id'],**filters)['items']),0)
        self.assertEqual(len(self.auto.view_scan(scan['id'],local_dates=True,**filters)['items']),1)
