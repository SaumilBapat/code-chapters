"""Real HTTP proxy and SQLite regression checks for public abuse boundaries."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import patch
import http.client
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from control.server import CrawlApplication, ControlServer
from control.auth import GuestAuth
from control.http_limits import BoundedHTTPServer
from control.store import Store, StoreError, PUBLIC_OWNER, MAX_PUBLIC_ALIASES_PER_JOB
from tools.serve import FrontHandler


class AbuseBounds(unittest.TestCase):
    def test_forged_forwarding_headers_cannot_reset_comment_or_reader_limits(self):
        with tempfile.TemporaryDirectory() as temp:
            config={'database':str(Path(temp)/'control.sqlite'),'publicOrigin':'https://fixture.example',
                    'guestOnly':True,'trustedClientIpHeader':'X-Repo-Client-IP'}
            app=CrawlApplication(config,auth=GuestAuth(),published=lambda repo:{'repository':repo})
            control=ControlServer(('127.0.0.1',0),app)
            front=BoundedHTTPServer(('127.0.0.1',0),FrontHandler)
            front.control_port=control.server_port; front.reader_port=1; front.proxy_address_header=None
            threads=[threading.Thread(target=server.serve_forever,daemon=True) for server in (control,front)]
            for thread in threads: thread.start()
            def request(method,path,number,body=None,cookie=None,csrf=None):
                headers={'CF-Connecting-IP':'203.0.113.'+str(number),'X-Repo-Client-IP':'198.51.100.'+str(number),
                         'X-Forwarded-For':'192.0.2.'+str(number),'Origin':config['publicOrigin']}
                if body is not None: headers['Content-Type']='application/json'
                if cookie: headers['Cookie']=cookie
                if csrf: headers['X-Reader-CSRF']=csrf
                client=http.client.HTTPConnection('127.0.0.1',front.server_port,timeout=5)
                client.request(method,path,json.dumps(body) if body is not None else None,headers)
                reply=client.getresponse(); data=reply.read(); saved=reply.getheader('Set-Cookie'); status=reply.status; client.close()
                return status,json.loads(data),saved
            try:
                status,data,cookie=request('GET','/api/crawl/engagement',1)
                self.assertEqual(status,200); csrf=data['csrfToken']; cookie=cookie.split(';')[0]
                key='octocat/spoon-knife'.encode().hex(); path='/api/crawl/engagement/'+key+'/comments'
                for number in range(4):
                    status,_,_=request('POST',path,number,{'name':'Owned test','body':'Local fixture',
                        'requestId':'owned-comment-key-'+str(number),'website':''},cookie,csrf)
                    self.assertEqual(status,200 if number<3 else 429)
                for number in range(59): self.assertEqual(request('GET','/api/crawl/engagement',number)[0],200)
                self.assertEqual(request('GET','/api/crawl/engagement',100)[0],429)
                with closing(sqlite3.connect(app.engagement.path)) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM readers').fetchone()[0],60)
                    self.assertEqual(db.execute('SELECT count(*) FROM comments').fetchone()[0],3)
            finally:
                for server in (front,control): server.shutdown(); server.server_close()
                for thread in threads: thread.join(timeout=3)

    def test_join_aliases_are_bounded_and_existing_keys_replay_at_the_bound(self):
        with tempfile.TemporaryDirectory() as temp:
            store=Store(Path(temp)/'control.sqlite')
            first,created=store.admit_job(PUBLIC_OWNER,'fixture/public',1,'original-request-key')
            self.assertTrue(created)
            for number in range(MAX_PUBLIC_ALIASES_PER_JOB-1):
                self.assertEqual(store.reuse_public_job('joined-request-key-'+str(number),'fixture/public')['id'],first['id'])
            for number in range(20):
                with self.assertRaises(StoreError) as error:
                    store.reuse_public_job('excess-request-key-'+str(number),'fixture/public')
                self.assertEqual(error.exception.status,429)
            restarted=Store(store.path)
            self.assertEqual(restarted.reuse_public_job('original-request-key','fixture/public')['id'],first['id'])
            with closing(sqlite3.connect(store.path)) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM public_crawl_requests').fetchone()[0],MAX_PUBLIC_ALIASES_PER_JOB)

    def test_concurrent_joins_and_global_bound_are_transactional(self):
        with tempfile.TemporaryDirectory() as temp:
            store=Store(Path(temp)/'control.sqlite')
            job,_=store.admit_job(PUBLIC_OWNER,'fixture/public',1,'original-request-key')
            def join(number):
                try:
                    store.reuse_public_job('parallel-join-key-'+str(number),'fixture/public')
                    return True
                except StoreError as error:
                    self.assertEqual(error.code,'request_limit'); return False
            with ThreadPoolExecutor(max_workers=12) as pool:
                self.assertEqual(sum(pool.map(join,range(100))),MAX_PUBLIC_ALIASES_PER_JOB-1)
            with patch('control.store.MAX_PUBLIC_REQUESTS',MAX_PUBLIC_ALIASES_PER_JOB):
                with self.assertRaises(StoreError):
                    store.admit_job(PUBLIC_OWNER,'fixture/another',2,'another-request-key')
            with closing(sqlite3.connect(store.path)) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM jobs').fetchone()[0],1)
            self.assertEqual(store.reuse_public_job('original-request-key','fixture/public')['id'],job['id'])

    def test_terminal_aliases_expire_after_documented_retention(self):
        with tempfile.TemporaryDirectory() as temp:
            now=[100000]
            store=Store(Path(temp)/'control.sqlite',clock=lambda:now[0],book_generation_enabled=False)
            job,_=store.admit_job(PUBLIC_OWNER,'fixture/first',1,'original-request-key')
            store.update_job(job['id'],status='ready')
            now[0]+=86401
            store.admit_job(PUBLIC_OWNER,'fixture/next',2,'next-repository-key')
            with closing(sqlite3.connect(store.path)) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM public_crawl_requests WHERE job_id=?',(job['id'],)).fetchone()[0],0)


if __name__ == '__main__': unittest.main()
