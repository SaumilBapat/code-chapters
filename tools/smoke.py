#!/usr/bin/env python3
"""Exercise the assembled local reader and guest API, then verify clean shutdown."""
import argparse
import http.client
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT=Path(__file__).resolve().parents[1]

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state',type=Path,default=ROOT/'.state')
    args=parser.parse_args()
    with socket.socket() as pick:
        pick.bind(('127.0.0.1',0)); port=pick.getsockname()[1]
    origin='http://localhost:'+str(port)
    with tempfile.TemporaryFile() as log:
        process=subprocess.Popen([sys.executable,str(ROOT/'tools/serve.py'),'--port',str(port),'--state',str(args.state)],stdout=log,stderr=log,cwd=ROOT)
        try:
            deadline=time.monotonic()+15
            while time.monotonic()<deadline:
                if process.poll() is not None: raise RuntimeError('Standalone launcher stopped early.')
                try:
                    with urllib.request.urlopen(origin+'/api/crawl/healthz',timeout=1) as reply:
                        if json.load(reply)['ready']: break
                except (OSError,ValueError): time.sleep(.1)
            else: raise RuntimeError('Standalone API did not become ready.')
            with urllib.request.urlopen(origin+'/api/repositories',timeout=5) as reply:
                index=json.load(reply)
            assert index['repositories'], 'No initialized repository'
            entry=index['repositories'][0]
            for path in ['/',entry['canonicalBasePath']+'/explore',entry['apiBasePath']+'/meta']:
                with urllib.request.urlopen(origin+path,timeout=5) as reply: assert reply.status==200
            client=http.client.HTTPConnection('localhost',port,timeout=5)
            client.request('GET','/api/crawl/engagement')
            reply=client.getresponse(); data=json.loads(reply.read()); cookie=reply.getheader('Set-Cookie')
            assert reply.status==200 and data['csrfToken'] and all(value in cookie for value in ['Secure','HttpOnly','SameSite=Lax'])
            client.close()
            client=http.client.HTTPConnection('localhost',port,timeout=5)
            client.request('POST','/api/crawl/jobs',json.dumps({'repository':'invalid','idempotencyKey':'standalone-invalid-key'}),{'Content-Type':'application/json','Origin':origin})
            reply=client.getresponse(); assert reply.status==400; reply.read(); client.close()
            print('Standalone native reader, guest API, cookie and input validation passed.')
        finally:
            if process.poll() is None: process.terminate()
            try: process.wait(timeout=12)
            except subprocess.TimeoutExpired: process.kill(); process.wait(); raise
            if process.returncode:
                log.seek(0); print(log.read().decode(errors='replace')[-4000:],file=sys.stderr)
                raise RuntimeError('Standalone launcher did not stop cleanly.')

if __name__=='__main__': main()
