import copy
import unittest
from music_upgrader.metadata import MetadataService
from music_upgrader.adapters import AdapterError,LidarrClient

class Library:
 def artists(self):return [{'id':1,'artistName':'Artist','secret':'excluded'}]
 def albums(self,artist_id):return [self.album(2)]
 def album(self,album_id):return {'id':album_id,'artistId':1,'artist':{'artistName':'Artist'},'title':'Album','statistics':{'trackCount':1,'trackFileCount':1},'releases':[{'id':3,'monitored':True,'trackCount':1}]}
 def tracks(self,album_id):return [{'id':4,'title':'Track','mediumNumber':1,'trackNumber':'01','duration':1000,'hasFile':True,'trackFileId':5}]
 def track_files(self,album_id):return [{'id':5,'path':'/data/Music/track.flac','size':10,'mediaInfo':{'audioCodec':'FLAC','audioBits':'24bit','audioSampleRate':'44.1kHz','audioChannels':2}}]
class Catalog:
 region='US'
 def album(self,album_id):return {'id':album_id,'title':'Album','artists':[{'name':'Artist'}],'numberOfTracks':1,'numberOfVolumes':1,'audioQuality':'LOSSLESS','audioModes':['STEREO'],'allowStreaming':True}
 def tracks(self,album_id,offset):return {'offset':offset,'totalNumberOfItems':1,'items':[{'id':8,'title':'Track','volumeNumber':1,'trackNumber':1,'duration':1,'audioModes':['STEREO'],'allowStreaming':True}]}
 def search(self,query,offset):return {'albums':{'items':[self.album(7)],'totalNumberOfItems':1}}

class MetadataTests(unittest.TestCase):
 def setUp(self):self.library=Library();self.catalog=Catalog();self.service=MetadataService(self.library,self.catalog)
 def test_aac_missing_bit_depth_does_not_block_but_other_missing_properties_do(self):
  for codec,rate,channels,blocked in [('AAC','44.1kHz',2,False),('FLAC','44.1kHz',2,True),('','44.1kHz',2,True),('AAC',None,2,True),('AAC','44.1kHz',None,True)]:
   with self.subTest(codec=codec,rate=rate,channels=channels):
    self.library.track_files=lambda aid:[{'id':5,'mediaInfo':{'audioCodec':codec,'audioSampleRate':rate,'audioChannels':channels}}]
    result=MetadataService(self.library,self.catalog).library_snapshot(2)
    self.assertEqual('Some library file properties are unknown' in result['issues'],blocked)
    self.assertIsNone(result['files'][0]['bits'])
    from music_upgrader.planning import PlanningService
    comparison=PlanningService.compare(result,MetadataService(self.library,self.catalog).tidal_snapshot(7))
    self.assertEqual(comparison['requires_review'],blocked)
 def test_normalized_allowlisted_complete_observations(self):
  self.assertEqual(self.service.artists(),[{'id':1,'name':'Artist'}])
  a=self.service.library_snapshot(2)
  self.assertEqual(a['files'][0]['sample_rate_hz'],44100)
  self.assertEqual(a['tracks'][0]['number'],1)
  self.assertEqual(a['issues'],[])
  t=self.service.tidal_snapshot(7)
  self.assertEqual(t['tracks'][0]['duration_ms'],1000)
  self.assertEqual(t['issues'],[])
  self.assertNotIn('secret',str(a))
 def test_missing_join_and_unknown_mode_are_review_issues(self):
  self.library.track_files=lambda aid:[]
  self.assertTrue(self.service.library_snapshot(2)['issues'])
  original=self.catalog.album
  self.catalog.album=lambda aid:dict(original(aid),audioModes=['DOLBY_ATMOS'])
  self.assertTrue(self.service.tidal_snapshot(7)['issues'])
 def test_cache_is_copy_and_refreshes(self):
  first=self.service.artists();first[0]['name']='tampered'
  self.library.artists=lambda:[{'id':1,'artistName':'Changed'}]
  self.assertEqual(self.service.artists()[0]['name'],'Artist')
  self.assertEqual(self.service.artists(refresh=True)[0]['name'],'Changed')
 def test_incomplete_and_duplicate_pages_fail(self):
  self.catalog.tracks=lambda aid,offset:{'offset':offset,'totalNumberOfItems':1,'items':[]}
  with self.assertRaises(AdapterError):self.service.tidal_snapshot(7)
 def test_invalid_position_fails(self):
  self.library.tracks=lambda aid:[{'id':4,'mediumNumber':1,'trackNumber':'1/2'}]
  with self.assertRaises(AdapterError):self.service.library_snapshot(2)
 def test_private_get_cannot_be_used_for_side_effectful_routes(self):
  client=LidarrClient('http://nas','credential')
  with self.assertRaises(AdapterError):client._get('/api/v1/command')
 def test_search_page_is_normalized(self):
  page=self.service.search_editions('Artist Album')
  self.assertEqual(page['country'],'US');self.assertEqual(page['items'][0]['id'],7)

class MetadataBoundaryTests(unittest.TestCase):
 def test_artist_fallback_explicit_and_unknown_units(self):
  library=Library(); original=library.album
  library.album=lambda aid:dict(original(aid),artist={},explicit=False,mediumCount=1)
  service=MetadataService(library,Catalog())
  self.assertEqual(service.album_summary(2)['artist'],'Artist')
  self.assertIs(service.album_summary(2)['explicit'],False)
  library.track_files=lambda aid:[{'id':5,'albumId':aid,'mediaInfo':{'audioSampleRate':'44100','audioBits':'24bits'}}]
  value=service.library_snapshot(2)
  self.assertIsNone(value['files'][0]['sample_rate_hz'])
  self.assertTrue(value['issues'])
 def test_foreign_library_track_and_file_rejected(self):
  for what in ('tracks','track_files'):
   library=Library();original=getattr(library,what)
   setattr(library,what,lambda aid, original=original:[dict(x,albumId=99) for x in original(aid)])
   with self.subTest(what=what),self.assertRaises(AdapterError):MetadataService(library,Catalog()).library_snapshot(2)
 def test_foreign_catalog_track_rejected(self):
  catalog=Catalog();original=catalog.tracks
  catalog.tracks=lambda aid,offset:dict(original(aid,offset),items=[dict(original(aid,offset)['items'][0],album={'id':99})])
  with self.assertRaises(AdapterError):MetadataService(Library(),catalog).tidal_snapshot(7)
 def test_bad_count_and_page_limit_rejected(self):
  library=Library();original=library.album
  library.album=lambda aid:dict(original(aid),statistics={'trackCount':'1','trackFileCount':1})
  with self.assertRaises(AdapterError):MetadataService(library,Catalog()).album_summary(2)
  catalog=Catalog();original=catalog.tracks
  catalog.tracks=lambda aid,offset:dict(original(aid,offset),limit=2)
  with self.assertRaises(AdapterError):MetadataService(Library(),catalog).tidal_snapshot(7)
 def test_cache_has_entry_bound(self):
  service=MetadataService(Library(),Catalog())
  for i in range(1,70):service.album_summary(i)
  self.assertLessEqual(len(service._cache),64)


class DeclaredCoverageTests(unittest.TestCase):
 def test_library_declared_counts_cannot_hide_partial_response(self):
  library=Library();original=library.album
  library.album=lambda aid:dict(original(aid),statistics={'trackCount':20,'trackFileCount':20})
  issues=MetadataService(library,Catalog()).library_snapshot(2)['issues']
  self.assertTrue(any('track count' in x for x in issues))
  self.assertTrue(any('file count' in x for x in issues))
 def test_catalog_missing_disc_and_gap_fail(self):
  catalog=Catalog();original=catalog.album
  catalog.album=lambda aid:dict(original(aid),numberOfVolumes=2)
  with self.assertRaises(AdapterError):MetadataService(Library(),catalog).tidal_snapshot(7)
  catalog=Catalog();original=catalog.tracks
  catalog.tracks=lambda aid,offset:dict(original(aid,offset),items=[dict(original(aid,offset)['items'][0],trackNumber=2)])
  with self.assertRaises(AdapterError):MetadataService(Library(),catalog).tidal_snapshot(7)


class LibraryQualityTests(unittest.TestCase):
 def test_artist_quality_read_is_cached_and_groups_albums(self):
  library=Library(); calls=[]
  def files(artist_id):
   calls.append(artist_id)
   return [dict(library.track_files(2)[0],albumId=2),dict(library.track_files(3)[0],albumId=3)]
  library.artist_track_files=files
  service=MetadataService(library,Catalog())
  first=service.library_qualities(1);second=service.library_qualities(1)
  self.assertEqual(calls,[1]);self.assertEqual(set(first),{2,3})
  self.assertEqual(second[2][0]['bits'],24);self.assertEqual(second[2][0]['sample_rate_hz'],44100)

class VinylPositionTests(unittest.TestCase):
 def test_official_absolute_positions_and_original_evidence(self):
  from music_upgrader.metadata import track
  for label,absolute in (('A1',1),('A5',5),('B1',6),('B5',10)):
   with self.subTest(label=label):
    result=track(dict(id=1,mediumNumber=1,trackNumber=label,absoluteTrackNumber=absolute),'lidarr')
    self.assertEqual(result['number'],absolute)
    self.assertEqual(result['track_number_original_value'],label)
    self.assertEqual(result['track_number_source'],'absoluteTrackNumber')
 def test_invalid_or_missing_absolute_and_malformed_labels_fail(self):
  from music_upgrader.metadata import track
  for label,absolute in (('A1',None),('B1',0),('A1',-1),('A1',True),('A1','B2'),('A-1',1),('A 1',1),('1/2',1)):
   with self.subTest(label=label,absolute=absolute),self.assertRaises(AdapterError):
    track(dict(id=1,mediumNumber=1,trackNumber=label,absoluteTrackNumber=absolute),'lidarr')
 def test_tidal_side_labels_never_use_lidarr_fallback(self):
  from music_upgrader.metadata import track
  with self.assertRaises(AdapterError):track(dict(id=1,volumeNumber=1,trackNumber='A1',absoluteTrackNumber=1),'tidal')
 def test_duplicate_absolute_positions_rejected_and_multidisc_still_checked(self):
  from music_upgrader.metadata import track,unique_tracks,contiguous
  tracks=[track(dict(id=i,mediumNumber=1,trackNumber=label,absoluteTrackNumber=1),'lidarr') for i,label in ((1,'A1'),(2,'B1'))]
  with self.assertRaises(AdapterError):unique_tracks(tracks)
  tracks=[track(dict(id=i,mediumNumber=disc,trackNumber=label,absoluteTrackNumber=i),'lidarr') for i,disc,label in ((1,1,'A1'),(2,2,'B1'))]
  self.assertFalse(contiguous(unique_tracks(tracks),2))
