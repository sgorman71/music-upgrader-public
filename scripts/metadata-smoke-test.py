"""Disposable loopback Waitress/form/CLI metadata workflow; no NAS or provider calls."""
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import threading
from html import unescape
from http.cookiejar import CookieJar
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, ProxyHandler, HTTPCookieProcessor, HTTPRedirectHandler, Request
from waitress import create_server
from werkzeug.security import generate_password_hash
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from music_upgrader.web import create_app
from music_upgrader.workflow import Service


class FixtureMetadata:
    country = 'US'
    def artists(self, query='', refresh=False): return [{'id':1,'name':'Fixture artist'}]
    def album_summary(self, aid, refresh=False):
        assert aid == 7
        return {'id':7,'artist_id':1,'artist':'Fixture artist','title':'Fixture album','release_date':'2000','track_count':1,'file_count':1,'has_files':True,'any_release_ok':False}
    def albums(self, artist_id, query='', refresh=False):
        assert artist_id == 1
        return [self.album_summary(7)]
    def library_snapshot(self, aid, refresh=False):
        return dict(self.album_summary(aid),kind='library',tracked_release={'title':'Original'},release_ambiguous=False,issues=[],observed_at=1,complete=True,files=[{'id':1,'codec':'FLAC','bits':16,'sample_rate_hz':44100,'channels':2}],tracks=[{'id':1,'title':'Fixture track','disc':1,'number':1,'duration_ms':1000,'version':'','has_file':True}])
    def tidal_snapshot(self, aid, refresh=False):
        assert aid == 9
        return {'kind':'tidal','id':9,'artist':'Fixture artist','title':'Fixture edition','version':'','release_date':'2000','country':'US','track_count':1,'disc_count':1,'catalog_quality':'LOSSLESS','audio_modes':['STEREO'],'available':True,'issues':[],'observed_at':2,'complete':True,'tracks':[{'id':2,'title':'Fixture track','disc':1,'number':1,'duration_ms':1000,'version':'','isrc':'FIXTURE','available':True,'audio_modes':['STEREO']}]}
    def search_editions(self, query, offset=0, refresh=False):
        return {'items':[self.tidal_snapshot(9)],'query':query,'offset':offset,'limit':20,'total':1,'country':'US','observed_at':2}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs): return None


def main():
    root=Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix='metadata-smoke-') as temporary:
        directory=Path(temporary)
        token=secrets.token_urlsafe(48);password=secrets.token_urlsafe(32)
        token_file=directory/'cli-token';token_file.write_text(token);token_file.chmod(0o600)
        service=Service(directory/'workflow.sqlite')
        server=create_server(create_app(service,secrets.token_urlsafe(48),generate_password_hash(password),token,metadata=FixtureMetadata()),host='127.0.0.1',port=0,threads=2,map={},asyncore_loop_timeout=0.1)
        thread=threading.Thread(target=server.run,daemon=True);thread.start()
        origin='http://127.0.0.1:'+str(server.effective_port)
        browser=build_opener(ProxyHandler({}),HTTPCookieProcessor(CookieJar()),NoRedirect)
        def request(path,data=None):
            assert not urlsplit(path).netloc
            try:
                with browser.open(Request(origin+path,data=None if data is None else urlencode(data,doseq=True).encode()),timeout=10) as response:return response.status,response.read().decode(),None
            except HTTPError as error:return error.code,error.read().decode(),error.headers.get('Location')
        def fields(page):return {key:unescape(value) for key,value in re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"',page)}
        try:
            assert request('/api/v1/plans')[0]==401
            status,page,_=request('/login');csrf=fields(page)['csrf']
            assert request('/login',{'csrf':csrf,'password':password})[0]==302
            status,page,_=request('/api/v1/session');csrf=json.loads(page)['csrf']
            status,_,location=request('/selection',{'csrf':csrf});assert status==302
            draft=location.split('draft_id=')[1]
            status,page,_=request(location+'&artist_id=1');assert 'Fixture album' in page
            assert 'Candidate evidence JSON' not in page and 'placeholder="Run ID"' not in page
            assert request('/selection/'+draft,{'csrf':csrf,'revision':0,'add_ids':7})[0]==302
            _,page,_=request('/selection/'+draft)
            status,_,plan=request('/selection/'+draft+'/finalize',fields(page));assert status==302
            assert request(plan+'/albums/7/editions')[0]==200
            _,page,_=request(plan+'/albums/7/editions/9')
            confirmation=fields(page);confirmation.update(intent='same_edition',decision='confirmed')
            assert request(plan+'/albums/7/confirm',confirmation)[0]==302
            assert 'confirmed' in request(plan)[1]
            environment=dict(os.environ,PYTHONPATH=str(root/'src'))
            result=subprocess.run([sys.executable,'-m','music_upgrader.cli','--url',origin,'--token-file',str(token_file),'list'],env=environment,capture_output=True,timeout=15,check=True)
            runs=json.loads(result.stdout);assert len(runs)==1 and runs[0]['mode']=='metadata_only'
            def cli(*arguments):
                output=subprocess.run([sys.executable,'-m','music_upgrader.cli','--url',origin,'--token-file',str(token_file),*arguments],env=environment,capture_output=True,timeout=15,check=True)
                return json.loads(output.stdout)
            plan_id=plan.split('/')[-1]
            assert cli('plan-list')[0]['id']==plan_id
            assert cli('plan-show',plan_id)['id']==plan_id
            assert cli('library-artists')[0]['id']==1
            assert cli('library-albums','--artist-id','1')[0]['id']==7
            assert cli('edition-search',plan_id,'7')['items'][0]['id']==9
            review=cli('edition-preview',plan_id,'7','9')
            confirmed=cli('edition-confirm',plan_id,'7','--snapshot-id',review['snapshot_id'],'--revision',str(review['revision']),'--intent','same_edition','--idempotency-key','metadata-smoke-cli-confirm')
            assert confirmed['confirmed_count']==1

            with service.connect() as db:
                for table in ('acquisition_attempts','workflow_claims','artifacts','external_operations'):
                    assert db.execute('SELECT count(*) FROM '+table).fetchone()[0]==0
            assert not list(service.workspace.iterdir())
            print('Passed: real Waitress login / library selection / Tidal review forms / authenticated CLI / metadata-only zero-acquisition workflow.')
        finally:
            server.task_dispatcher.shutdown();server.close()
            for channel in list(server._map.values()):channel.close()
            thread.join(timeout=5)
            if thread.is_alive():raise RuntimeError('Loopback server did not stop')


if __name__ == '__main__':main()
