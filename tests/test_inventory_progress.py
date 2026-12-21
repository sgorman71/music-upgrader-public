"""Inventory reconciliation is metadata-only and retains all saved decisions/history."""
import copy
import io
import json
import unittest
from unittest.mock import patch
from music_upgrader.adapters import LidarrClient, AdapterError, MetadataBackgroundYield
from music_upgrader.metadata import MetadataService
import test_discovery as fixtures
import test_metadata as metadata_fixtures


class InventorySourceTests(unittest.TestCase):
    def test_bulk_inventory_counts_only_albums_with_files(self):
        library=metadata_fixtures.Library()
        library.all_albums=lambda:[library.album(2),dict(library.album(3),statistics={'trackFileCount':0})]
        source=MetadataService(library,metadata_fixtures.Catalog())
        result=source.library_inventory()
        self.assertEqual(result['tracked_total'],2)
        self.assertEqual([album['id'] for album in result['albums']],[2])
        self.assertEqual(result['albums'][0]['artist'],'Artist')
        self.assertGreater(result['observed_at'],0)
        library.all_albums=lambda:[library.album(2),dict(library.album(3),statistics=None)]
        self.assertEqual([album['id'] for album in source.library_inventory()['albums']],[2])
        library.all_albums=lambda:[library.album(2),library.album(2)]
        with self.assertRaises(AdapterError):source.library_inventory()
        library.all_albums=lambda:[dict(library.album(2),statistics='invalid')]
        with self.assertRaises(AdapterError):source.library_inventory()

    def test_large_allowance_applies_only_to_full_lidarr_inventory(self):
        payload=b' '*(8*1024*1024)+b'[]'
        calls=[]
        client=LidarrClient('http://fixture','synthetic',lambda request,timeout:(calls.append(request) or io.BytesIO(payload)))
        self.assertEqual(client.all_albums(),[])
        self.assertEqual(calls[0].full_url,'http://fixture/api/v1/album')
        self.assertEqual(calls[0].method,'GET')
        with self.assertRaises(AdapterError):client.albums(1)
        with self.assertRaises(AdapterError):client.artists()


class InventoryProgressTests(unittest.TestCase):
    setUp=fixtures.PipelineTests.setUp

    def enable_inventory(self,ids):
        self.inventory_ids=list(ids);self.inventory_calls=0
        def fetch():
            self.inventory_calls+=1
            return {'observed_at':self.inventory_calls,'tracked_total':len(self.inventory_ids)+1,
                    'albums':[dict(id=aid,artist_id=1,artist='Artist',title='Album '+str(aid),has_files=True) for aid in self.inventory_ids]}
        self.metadata.library_inventory=fetch

    def refresh(self):
        self.auto._inventory_refresh_at=0
        self.auto.refresh_inventory()

    def test_full_discovery_counts_and_filters_do_not_change_header(self):
        self.enable_inventory([1,2,3]);scan=self.auto.start_scan();self.auto.tick()
        result=self.auto.scan(scan['id'])
        self.assertEqual(result['progress']['total'],3)
        self.assertEqual(result['progress']['discovered'],3)
        self.assertEqual(result['progress']['checked'],1)
        self.assertEqual(result['progress']['queued'],2)
        self.assertFalse(result['expanding'])
        self.assertEqual(self.auto.view_scan(scan['id'],quality='not_checked')['progress'],result['progress'])
        self.auto.refresh_inventory();self.assertEqual(self.inventory_calls,1)
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM download_jobs').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM import_decisions').fetchone()[0],0)

    def test_new_album_after_completion_is_queued_without_repeating_checked(self):
        self.enable_inventory([1]);scan=self.auto.start_scan();self.auto.tick()
        saved=self.auto.scan(scan['id'])['items'][0]
        self.assertEqual(self.auto.scan(scan['id'])['state'],'complete')
        self.inventory_ids.append(2);self.refresh()
        result=self.auto.scan(scan['id']);items={item['album_id']:item for item in result['items']}
        self.assertEqual(result['state'],'running')
        self.assertEqual(items[1]['last_checked_at'],saved['last_checked_at'])
        self.assertEqual(items[1]['state'],'candidate')
        self.assertEqual(items[2]['state'],'pending')
        self.refresh();self.assertEqual(len(self.auto.scan(scan['id'])['items']),2)

    def test_removed_restored_and_empty_inventory_preserve_history(self):
        self.enable_inventory([1]);scan=self.auto.start_scan();self.auto.tick()
        saved=self.auto.scan(scan['id'])['items'][0]
        self.inventory_ids=[];self.refresh()
        removed=self.auto.scan(scan['id']);item=removed['items'][0]
        self.assertEqual(item['state'],'unavailable')
        self.assertEqual(item['last_checked_at'],saved['last_checked_at'])
        self.assertEqual(item['library'],saved['library'])
        self.assertEqual(removed['progress']['total'],0)
        self.assertEqual(removed['progress']['unavailable'],1)
        self.assertEqual(removed['progress']['discovered'],0)
        with self.assertRaises(ValueError):self.auto.retry_selected(scan['id'],[1])
        self.inventory_ids=[1];self.refresh()
        self.assertEqual(self.auto.scan(scan['id'])['items'][0]['state'],'pending')
        self.assertEqual(self.auto.scan(scan['id'])['items'][0]['last_checked_at'],saved['last_checked_at'])

    def test_inventory_failure_and_priority_yield_never_mark_albums_removed(self):
        self.enable_inventory([1]);scan=self.auto.start_scan();self.auto.tick()
        def failure():raise AdapterError('Synthetic unavailable')
        self.metadata.library_inventory=failure;self.refresh()
        result=self.auto.scan(scan['id'])
        self.assertTrue(result['progress']['stale'])
        self.assertEqual(result['items'][0]['state'],'candidate')
        self.assertEqual(result['progress']['total'],1)
        self.metadata.library_inventory=lambda:(_ for _ in ()).throw(MetadataBackgroundYield())
        self.refresh();self.assertEqual(self.auto.scan(scan['id'])['items'][0]['state'],'candidate')

    def test_restart_preserves_checked_items_and_discovers_additions(self):
        from music_upgrader.discovery import AutomationService
        self.enable_inventory([1]);scan=self.auto.start_scan();self.auto.tick()
        stamp=self.auto.scan(scan['id'])['items'][0]['last_checked_at']
        self.inventory_ids.append(2);self.auto=AutomationService(self.planning);self.auto.refresh_inventory()
        result=self.auto.scan(scan['id'])
        self.assertEqual(result['progress']['total'],2)
        self.assertEqual(result['progress']['checked'],1)
        self.assertEqual(result['items'][0]['last_checked_at'],stamp)
        self.assertEqual(result['items'][1]['state'],'pending')

    def test_no_scan_is_created_automatically(self):
        self.enable_inventory([1]);self.auto.tick()
        self.assertEqual(self.auto.inventory_status()['total'],1)
        self.assertIsNone(self.auto.latest_scan())

    def test_finished_attempts_exclude_active_plan_skips(self):
        self.enable_inventory([1,2]);self.planning.create_plan([1])
        with self.service.connect() as db:db.execute("UPDATE edition_matches SET state='skipped'")
        scan=self.auto.start_scan();self.auto.tick()
        result=self.auto.scan(scan['id']);self.assertEqual(result['progress']['excluded'],1)
        skipped=next(item for item in result['items'] if item['album_id']==1)
        self.assertEqual(skipped['check_status'],'not_required')
        self.assertEqual(result['progress']['checked'],1)

    def test_planned_album_removal_and_restore_does_not_duplicate_plan(self):
        self.enable_inventory([1]);scan=self.auto.start_scan();self.auto.tick()
        plan=self.auto.create_candidate_plan(scan['id'],[1])
        self.inventory_ids=[];self.refresh();self.inventory_ids=[1];self.refresh()
        item=self.auto.scan(scan['id'])['items'][0]
        self.assertEqual(item['state'],'planned');self.assertEqual(item['plan_id'],plan['id'])

    def test_new_scan_uses_cached_inventory_without_another_bulk_read(self):
        self.enable_inventory([1]);first=self.auto.start_scan();self.auto.tick()
        second=self.auto.start_scan();self.auto.refresh_inventory()
        self.assertNotEqual(first['id'],second['id'])
        self.assertEqual(self.inventory_calls,1)
        self.assertEqual(self.auto.scan(second['id'])['progress']['discovered'],1)


    def test_progress_separates_failed_attempts_and_exclusions(self):
        self.enable_inventory([1,2,3,4]);scan=self.auto.start_scan();self.auto.refresh_inventory()
        with self.service.connect() as db:
            for aid,state,status in [(1,'needs_review','failed'),(2,'skipped','not_required'),(3,'skipped','checked')]:
                db.execute('UPDATE discovery_items SET state=?,result_json=? WHERE scan_id=? AND album_id=?',(state,json.dumps({'check_status':status}),scan['id'],aid))
        progress=self.auto.scan(scan['id'])['progress']
        self.assertEqual((progress['checked'],progress['queued'],progress['excluded'],progress['failed']),(2,1,0,1))
