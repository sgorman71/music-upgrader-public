import unittest
from music_upgrader.discovery_rules import queue_key, quality_rank

class QueueRuleTests(unittest.TestCase):
    def test_quality_order_and_mixed_lowest(self):
        self.assertEqual([quality_rank(x) for x in ([{'codec':'mp3'}], [], [{'codec':'flac','bits':16}], [{'codec':'flac','bits':24}])],[0,1,2,3])
        self.assertEqual(quality_rank([{'codec':'flac','bits':24},{'codec':'aac'}]),0)

    def test_fresh_stale_explicit_and_failure_backoff(self):
        now=100*86400000
        self.assertIsNone(queue_key({'last_checked_at':now},1,now,30))
        self.assertEqual(queue_key({'last_checked_at':now,'refresh_requested':True},1,now,30)[0],1)
        self.assertEqual(queue_key({'last_checked_at':1},1,now,30)[0],3)
        self.assertEqual(queue_key({},1,now,30)[0],0)
        self.assertIsNone(queue_key({},1,now,30,{'held':1}))
        self.assertIsNone(queue_key({},1,now,30,{'next_retry_at':now+1}))
        self.assertIsNone(queue_key({'refresh_requested':True},1,now,30,{'held':1}))

    def test_unchecked_quality_then_explicit_then_oldest_stale(self):
        now=100*86400000
        rows=[(9,{'last_checked_at':2}), (8,{'last_checked_at':1}),
              (7,{'last_checked_at':now,'refresh_requested':True}),
              (6,{'library':{'files':[{'codec':'flac','bits':24}]}}),
              (5,{'library':{'files':[{'codec':'flac','bits':16}]}}),
              (4,{'library':{'files':[]}}),
              (3,{'library':{'files':[{'codec':'mp3'}]}})]
        ordered=sorted(rows,key=lambda row:queue_key(row[1],row[0],now,30))
        self.assertEqual([r[0] for r in ordered],[3,4,5,6,7,8,9])

    def test_failed_fresh_result_retries_only_when_due(self):
        now=100*86400000
        attempt={'last_success_at':now-1000,'error_category':'timeout','next_retry_at':now+1,'consecutive_failures':1}
        self.assertIsNone(queue_key({'refresh_requested':True},1,now,30,attempt))
        attempt['next_retry_at']=now
        self.assertEqual(queue_key({},1,now,30,attempt)[0],2)
        attempt.update(held=1,consecutive_failures=3)
        self.assertIsNone(queue_key({'refresh_requested':True},1,now,30,attempt))

    def test_progress_counts_use_durable_success_and_error(self):
        import tempfile,json
        from pathlib import Path
        from music_upgrader.workflow import Service
        from music_upgrader.progress import progress_counts
        with tempfile.TemporaryDirectory() as folder:
            service=Service(Path(folder)/'state.sqlite')
            now=100*86400000
            with service.connect() as db:
                db.execute("INSERT INTO discovery_scans(id,state,created_at) VALUES('scan','running',1)")
                for aid in (1,2,3):
                    db.execute("INSERT INTO discovery_items(scan_id,album_id,state,result_json) VALUES('scan',?,'needs_review',?)",(aid,json.dumps({'last_checked_at':now,'check_status':'failed'})))
                db.execute("INSERT INTO discovery_failures(scan_id,album_id,last_success_at,error_category) VALUES('scan',1,NULL,'timeout'),('scan',2,1,'timeout'),('scan',3,? ,NULL)",(now,))
                rows=db.execute("SELECT * FROM discovery_items").fetchall()
                counts=progress_counts(db,'scan',rows,now)
            self.assertEqual(counts['unchecked'],1)
            self.assertEqual(counts['stale'],1)
            self.assertEqual(counts['failed'],2)
