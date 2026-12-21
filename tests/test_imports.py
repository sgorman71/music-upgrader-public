import io,json,tempfile,unittest
from pathlib import Path
from music_upgrader.imports import ImportService,LidarrImportClient
class Tests(unittest.TestCase):
 def test_submit_is_copy_and_not_blanket_replacement(self):
  calls=[]
  def transport(request,timeout):calls.append(request);return io.BytesIO(b'{"id":1}')
  client=LidarrImportClient('http://lidarr','fixture',transport)
  client.submit([{'path':'/data/staging/song.flac'}])
  body=json.loads(calls[0].data)
  self.assertEqual(body['importMode'],'copy');self.assertIs(body['replaceExistingFiles'],False)
 def test_changed_and_preserved_files_never_match(self):
  from music_upgrader.capture import digest
  with tempfile.TemporaryDirectory() as directory:
   root=Path(directory);p=root/'song.flac';p.write_bytes(b'original');entry={'path':'song.flac','size_bytes':8,'sha256':digest(p)}
   service=ImportService(None,None,staging=root)
   self.assertTrue(service.matches(root,entry));p.write_bytes(b'replaced');self.assertFalse(service.matches(root,entry))
 def test_cleanup_requires_durable_decision(self):
  service=ImportService(None,None);service.status=lambda _:None
  with self.assertRaises(ValueError):service.cleanup('unknown')

class WorkflowTests(unittest.TestCase):
 def setUp(self):
  import tempfile,uuid,hashlib
  from music_upgrader.workflow import Service
  from music_upgrader.planning import PlanningService,encode
  from m4_fixtures import MetadataFixture
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
  root=Path(self.temp.name);self.service=Service(root/'workflow.sqlite');self.planning=PlanningService(self.service,MetadataFixture())
  self.plan=self.planning.create_plan([1]);preview=self.planning.preview_edition(self.plan['id'],1,11)
  self.planning.confirm_edition(self.plan['id'],1,preview['snapshot_id'],preview['revision'],'same_edition')
  confirmation=self.planning.plan(self.plan['id'])['albums'][0]['confirmation']
  self.staging=root/'staging';self.album=self.staging/'Artist'/'Album';self.album.mkdir(parents=True)
  self.audio=self.album/'one.flac';self.audio.write_bytes(b'verified-audio');self.preserved=self.album/'one.flac.16-bit-preserved';self.preserved.write_bytes(b'old-audio')
  self.entry={'path':'one.flac','size_bytes':self.audio.stat().st_size,'sha256':hashlib.sha256(self.audio.read_bytes()).hexdigest()}
  self.artifact=str(uuid.uuid4());artifact=self.service.artifact_root/self.artifact;artifact.mkdir();(artifact/'manifest.json').write_text(encode({'version':2,'source_root':str(self.album),'files':[self.entry,{'path':self.preserved.name,'size_bytes':9,'sha256':'unused'}]}))
  report={'outcome':'eligible','artifact_id':self.artifact,'tracks':[{'delivered':{'bits':24,'sample_rate_hz':44100,'channels':2,'codec':'flac'}}]}
  self.job=str(uuid.uuid4());authorization=str(uuid.uuid4());attempt=str(uuid.uuid4())
  with self.service.connect() as db:
   db.execute('INSERT INTO download_authorizations VALUES(?,?,?,?,?,?)',(authorization,self.plan['id'],None,'{}','complete',1000))
   db.execute('INSERT INTO acquisition_attempts VALUES(?,?,?,?,?,?)',(attempt,self.plan['id'],1,'captured','MAX',1000))
   db.execute('INSERT INTO download_jobs(id,authorization_id,run_id,album_id,confirmation_id,attempt_id,state,evidence_json) VALUES(?,?,?,?,?,?,?,?)',(self.job,authorization,self.plan['id'],1,confirmation['id'],attempt,'complete',encode(report)))
  class Client:
   calls=0
   fail=False
   complete=True
   def discover(client,folder):
    return [{'path':folder+'/one.flac','artist':{'id':1},'album':{'id':1},'albumReleaseId':10,'tracks':[{'id':100}],'quality':{'quality':{'id':21}},'rejections':[{'reason':'Album match warnings'}]}, {'path':'/data/Music/existing.flac','tracks':[]}]
   def submit(client,files):
    client.calls+=1;client.submitted=files
    if client.fail:raise TimeoutError()
    return {'id':22}
   def command(client,identifier):return {'status':'completed'}
   def tracks(client,identifier):return [{'id':100,'trackFileId':99}]
   def files(client,identifier):return [{'id':99,'path':'/data/Music/imported.flac','mediaInfo':{'audioBits':'24bit' if client.complete else '16bit','audioSampleRate':'44.1kHz','audioChannels':2,'audioCodec':'FLAC'}}]
  self.client=Client();self.imports=ImportService(self.service,self.planning,self.client,self.staging)
 def test_accept_filters_library_and_retains_until_verified(self):
  result=self.imports.accept(self.job);self.assertEqual(result['state'],'importing');self.assertTrue(self.audio.exists())
  self.assertEqual(len(self.client.submitted),1);self.assertTrue(self.client.submitted[0]['path'].startswith('/data/staging/'))
  self.imports.poll();self.assertEqual(self.imports.status(self.job)['state'],'imported');self.assertFalse(self.audio.exists());self.assertTrue(self.preserved.exists())
 def test_partial_import_retains_candidate(self):
  self.imports.accept(self.job);self.client.complete=False;self.imports.poll()
  self.assertEqual(self.imports.status(self.job)['state'],'failed');self.assertTrue(self.audio.exists())
 def test_unknown_and_restart_never_resubmit(self):
  self.client.fail=True;self.imports.accept(self.job)
  self.assertEqual(self.imports.status(self.job)['state'],'unknown')
  restarted=ImportService(self.service,self.planning,self.client,self.staging);restarted.accept(self.job);restarted.poll()
  self.assertEqual(self.client.calls,1);self.assertTrue(self.audio.exists())
 def test_pending_crash_becomes_unknown(self):
  with self.service.connect() as db:db.execute("INSERT INTO import_decisions(job_id,decision,decided_at,state) VALUES(?,'accepted',1000,'pending')",(self.job,))
  restarted=ImportService(self.service,self.planning,self.client,self.staging);self.assertEqual(restarted.status(self.job)['state'],'unknown');self.assertEqual(self.client.calls,0)
 def test_rejection_durable_and_preserves_newer_and_saved_files(self):
  self.audio.write_bytes(b'a newer version')
  result=self.imports.reject(self.job,'Already tried')
  self.assertEqual(result['decision'],'rejected');self.assertEqual(result['reason'],'Already tried');self.assertGreater(result['decided_at'],0)
  self.assertEqual(result['cleanup_state'],'needs_attention');self.assertTrue(self.audio.exists());self.assertTrue(self.preserved.exists())
  self.assertEqual(self.imports.reject(self.job)['decided_at'],result['decided_at'])
 def test_cleanup_retry_after_failure_uses_saved_decision(self):
  from unittest.mock import patch
  with patch.object(Path,'unlink',side_effect=PermissionError()):
   self.assertEqual(self.imports.reject(self.job)['cleanup_state'],'needs_attention')
  self.assertEqual(self.imports.status(self.job)['decision'],'rejected');self.imports.cleanup(self.job)
  self.assertFalse(self.audio.exists());self.assertTrue(self.preserved.exists())

 def test_discovery_with_seven_staged_and_seven_existing_only_submits_staged(self):
  from music_upgrader.planning import encode
  import hashlib
  entries=[]
  for i in range(7):
   path=self.album/(str(i)+'.flac');path.write_bytes(b'verified-audio')
   entries.append({'path':path.name,'size_bytes':path.stat().st_size,'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
  manifest=self.service.artifact_root/self.artifact/'manifest.json'
  manifest.write_text(encode({'source_root':str(self.album),'files':entries}))
  with self.service.connect() as db:
   row=db.execute('SELECT evidence_json FROM download_jobs WHERE id=?',(self.job,)).fetchone();report=json.loads(row[0]);report['tracks']*=7;db.execute('UPDATE download_jobs SET evidence_json=? WHERE id=?',(encode(report),self.job))
  def discover(folder):
   staged=[{'path':folder+'/'+str(i)+'.flac','artist':{'id':1},'album':{'id':1},'albumReleaseId':10,'tracks':[{'id':100+i}],'quality':{'quality':{'id':21}},'rejections':[{'reason':'78 percent match'}]} for i in range(7)]
   existing=[dict(x,path='/data/Music/'+str(i)+'.flac',tracks=[]) for i,x in enumerate(staged)]
   return staged+existing
  original=self.planning.metadata.library_snapshot
  library=original(1)
  library['tracks']=[dict(library['tracks'][0],id=100+i,number=i+1) for i in range(7)]
  self.planning.metadata.library_snapshot=lambda aid,refresh=False:library
  with self.service.connect() as db:
   sid=db.execute('SELECT library_snapshot_id FROM edition_confirmations WHERE run_id=?',(self.plan['id'],)).fetchone()[0]
   db.execute('UPDATE review_snapshots SET canonical_json=? WHERE id=?',(encode(library),sid))
  self.client.discover=discover;self.imports.accept(self.job)
  self.assertEqual(len(self.client.submitted),7)
  self.assertEqual(len({t for f in self.client.submitted for t in f['trackIds']}),7)
