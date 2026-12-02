"""Real Git/native preparation plus independent job/publication failure boundaries."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from control.github import CrawlError, Limits, clean_environment, normalize_repository, resolve_public_repository, run_bounded, signal_group
from control.publication import Publisher, _remove_candidate, find_published
from control.store import Store
from control.worker import Worker
from deploy.publication_lock import acquire, current_release, require_expected, publication_guard

PROJECT = Path(__file__).resolve().parents[2]


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, PROJECT / path)
    result = importlib.util.module_from_spec(spec); spec.loader.exec_module(result); return result


def git(root, *args):
    return subprocess.check_output(['/usr/bin/git', '-C', str(root), *args], env=dict(clean_environment(),
        GIT_AUTHOR_NAME='Owned Fixture', GIT_AUTHOR_EMAIL='fixture@example.invalid', GIT_COMMITTER_NAME='Owned Fixture',
        GIT_COMMITTER_EMAIL='fixture@example.invalid'), stderr=subprocess.DEVNULL).decode().strip()


class BoundaryTests(unittest.TestCase):
    def test_metadata_is_anonymous_public_and_canonical_before_admission(self):
        payload={'full_name':'Owned/Widgets','id':123,'default_branch':'main','private':False,'visibility':'public'}
        def response(value):
            opener=mock.Mock();opener.open.return_value=io.BytesIO(json.dumps(value).encode());return opener
        opener=response(payload)
        with mock.patch('urllib.request.build_opener',return_value=opener):
            self.assertEqual(resolve_public_repository('owned/widgets')['repository'],'owned/widgets')
        request=opener.open.call_args.args[0]
        self.assertEqual(request.full_url,'https://api.github.com/repos/owned/widgets')
        self.assertNotIn('Authorization',dict(request.header_items()));self.assertNotIn('Cookie',dict(request.header_items()))
        for value in [dict(payload,private=True),dict(payload,visibility='private'),dict(payload,id=True),dict(payload,default_branch='')]:
            with self.subTest(value=value),mock.patch('urllib.request.build_opener',return_value=response(value)),self.assertRaises(CrawlError):
                resolve_public_repository('owned/widgets')

    def test_normalization_is_fixed_github_not_arbitrary_url(self):
        self.assertEqual(normalize_repository('https://github.com/Example/Widgets.git/'), 'example/widgets')
        self.assertEqual(normalize_repository('Example/Widgets'), 'example/widgets')
        self.assertEqual(normalize_repository('Example/Widgets.git'), 'example/widgets')
        for value in ['https://[broken/a/b', 'https://github.com:443/a/b']:
            with self.subTest(value=value), self.assertRaises(CrawlError): normalize_repository(value)
        for value in ['http://github.com/a/b', 'https://github.com.evil/a/b', 'https://u@github.com/a/b',
                      'https://github.com/a/b?token=private', 'https://github.com/a/b#branch', 'file:///tmp/repo',
                      'git@github.com:a/b', 'a/../b', '--upload-pack=/tmp/evil', 'a/b%2fc', 'a/b\\c']:
            with self.subTest(value=value), self.assertRaises(CrawlError): normalize_repository(value)

    def test_clean_environment_has_no_inherited_credentials_or_git_override(self):
        with mock.patch.dict(os.environ, {'GITHUB_TOKEN':'secret', 'GIT_SSH_COMMAND':'attack', 'GIT_CONFIG_COUNT':'1'}):
            env = clean_environment()
        self.assertNotIn('GITHUB_TOKEN', env); self.assertNotIn('GIT_SSH_COMMAND', env); self.assertNotIn('GIT_CONFIG_COUNT', env)
        self.assertEqual(env['GIT_CONFIG_GLOBAL'], '/dev/null'); self.assertEqual(env['GIT_TERMINAL_PROMPT'], '0')

    def test_deadline_retires_child_process_group(self):
        with tempfile.TemporaryDirectory() as temp:
            started = time.monotonic()
            with self.assertRaises(CrawlError) as error:
                run_bounded([sys.executable, '-c', 'import time; time.sleep(10)'], work_root=temp, limits=Limits(minFreeDiskBytes=32*1024*1024,maxWorkBytes=64*1024*1024), timeout=.15)
            self.assertEqual(error.exception.code, 'job_timeout'); self.assertLess(time.monotonic() - started, 3)

    def test_fast_finished_output_still_obeys_storage_bound(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(CrawlError):
                run_bounded([sys.executable, '-c', 'from pathlib import Path; Path(' + repr(str(Path(temp)/'large')) + ').write_bytes(b"x"*1048576)'],
                    work_root=temp, limits=Limits(minFreeDiskBytes=32*1024*1024,maxWorkBytes=128), timeout=5)

    def test_terminal_group_eperm_does_not_override_a_completed_result(self):
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch('control.github.os.killpg',side_effect=PermissionError('owned terminal race')):
                run_bounded([sys.executable,'-c','pass'],work_root=temp,limits=Limits(minFreeDiskBytes=32*1024*1024,maxWorkBytes=64*1024*1024),timeout=5)

    def test_live_group_eperm_is_not_silently_accepted(self):
        child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(10)'],start_new_session=True)
        original=os.killpg
        try:
            with mock.patch('control.github.os.killpg',side_effect=PermissionError('owned live authority failure')):
                with self.assertRaises(PermissionError):signal_group(child.pid,signal.SIGTERM)
        finally:
            original(child.pid,signal.SIGKILL);child.wait()

    def test_terminal_group_eperm_preserves_original_deadline_failure(self):
        original=os.killpg
        def terminal_race(group,number):
            try:original(group,signal.SIGKILL)
            except ProcessLookupError:pass
            until=time.monotonic()+2
            while True:
                output=subprocess.check_output(['/bin/ps','-axo','pgid=,stat='],text=True)
                live=any(len(row:=line.split())==2 and row[0]==str(group) and not row[1].startswith('Z') for line in output.splitlines())
                if not live:break
                if time.monotonic()>=until:raise AssertionError('owned fixture group did not retire')
                time.sleep(.01)
            raise PermissionError('owned terminal-group race')
        with tempfile.TemporaryDirectory() as temp,mock.patch('control.github.os.killpg',side_effect=terminal_race):
            with self.assertRaises(CrawlError) as error:
                run_bounded([sys.executable,'-c','import time;time.sleep(10)'],work_root=temp,limits=Limits(minFreeDiskBytes=32*1024*1024,maxWorkBytes=64*1024*1024),timeout=.15)
            self.assertEqual(error.exception.code,'job_timeout')

    def test_eperm_with_unknown_group_state_fails_closed(self):
        with mock.patch('control.github.os.killpg',side_effect=PermissionError('owned unknown group')):
            with mock.patch('control.github.subprocess.check_output',side_effect=subprocess.CalledProcessError(1,['/bin/ps'])):
                with self.assertRaises(subprocess.CalledProcessError):signal_group(2147483000,signal.SIGTERM)
            for output in ['', 'malformed process output\n']:
                with self.subTest(output=output),mock.patch('control.github.subprocess.check_output',return_value=output):
                    with self.assertRaises(PermissionError):signal_group(2147483000,signal.SIGTERM)

    def test_cleanup_does_not_chmod_shared_hardlinks_or_follow_symlink(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); old=root/'old'; old.write_bytes(b'rollback'); old.chmod(0o444)
            outside=root/'outside'; outside.mkdir(); outside.chmod(0o555)
            candidate=root/'candidate';candidate.mkdir();os.link(old,candidate/'linked');(candidate/'escape').symlink_to(outside, target_is_directory=True)
            _remove_candidate(candidate)
            self.assertEqual(old.stat().st_mode & 0o777,0o444); self.assertEqual(outside.stat().st_mode & 0o777,0o555)
            self.assertEqual(old.read_bytes(), b'rollback');outside.chmod(0o755)

    def test_publication_mutex_excludes_other_process_and_inherits_same_lock(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);(root/'releases/a').mkdir(parents=True);(root/'releases/b').mkdir();(root/'current').symlink_to('releases/a')
            attempt='import fcntl,os,sys; fd=os.open(sys.argv[1],os.O_RDWR);\ntry: fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)\nexcept BlockingIOError: sys.exit(75)'
            with acquire(root) as lock:
                self.assertEqual(subprocess.run([sys.executable,'-c',attempt,str(root/'publication.lock')]).returncode,75)
                child='from deploy.publication_lock import acquire; import sys; f=acquire(sys.argv[1],int(sys.argv[2])); print("inherited")'
                self.assertEqual(subprocess.check_output([sys.executable,'-c',child,str(root),str(lock.fileno())],cwd=PROJECT,pass_fds=(lock.fileno(),),timeout=5).strip(),b'inherited')
                inherited_output=root/'inherited.out'
                with inherited_output.open('wb') as output:
                    run_bounded([sys.executable,'-c',child,str(root),str(lock.fileno())],work_root=root,limits=Limits(minFreeDiskBytes=32*1024*1024,maxWorkBytes=64*1024*1024),timeout=5,stdout=output,pass_fds=(lock.fileno(),))
                self.assertEqual(inherited_output.read_bytes().strip(),b'inherited')
                require_expected(root,'current','a')
                with self.assertRaises(ValueError):require_expected(root,'current','b')
            self.assertEqual(subprocess.run([sys.executable,'-c',attempt,str(root/'publication.lock')]).returncode,0)

    def test_manual_stale_collection_cannot_erase_a_worker_publication(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);base=root/'releases/old';latest=root/'releases/job';(base/'data').mkdir(parents=True);(latest/'data').mkdir(parents=True)
            def entry(owner,name):
                key=(owner+'/'+name).encode().hex()
                return {'key':key,'repository':owner+'/'+name,'canonicalBasePath':'/'+name,'apiBasePath':'/api/repositories/'+key,'aliases':['/repos/'+owner+'/'+name],'storagePrefix':'' if name=='truss' else 'repositories/'+key}
            truss=entry('finiteloop','truss');extra=entry('owned','widgets')
            baseline={'defaultRepositoryKey':truss['key'],'repositories':[truss]};full=dict(baseline,repositories=[truss,extra])
            (base/'data/repositories.json').write_text(json.dumps(baseline));(latest/'data/repositories.json').write_text(json.dumps(full));(root/'current').symlink_to('releases/job')
            (root/'control-state/current').mkdir(parents=True);(root/'control-state/current/config.json').write_text('{}')
            with acquire(root):
                for expected,rollback in [(None,False),(None,True),('old',False),('job',False)]:
                    with self.subTest(expected=expected,rollback=rollback),self.assertRaises(ValueError):publication_guard(root,'current',base,expected,rollback)
                self.assertEqual(publication_guard(root,'current',base,'job',True),latest.resolve())
                moved=dict(truss,canonicalBasePath='/stolen');(base/'data/repositories.json').write_text(json.dumps(dict(baseline,repositories=[moved])))
                with self.assertRaises(ValueError):publication_guard(root,'current',base,'job',True)

    def test_worker_lock_wait_obeys_deadline_and_guard(self):
        with tempfile.TemporaryDirectory() as temp:
            with acquire(temp):
                started=time.monotonic()
                with self.assertRaises(TimeoutError):acquire(temp,timeout=.12)
                self.assertLess(time.monotonic()-started,.5)
                guard=mock.Mock(side_effect=CrawlError('lease_lost','owned guard'))
                with self.assertRaises(CrawlError):acquire(temp,guard=guard,timeout=5)
                guard.assert_called_once()

    def test_parent_sigkill_retires_guard_and_actual_payload_group(self):
        self._parent_death_case(False)

    def test_parent_death_during_launch_cannot_leave_unguarded_payload(self):
        self._parent_death_case(True)

    def _parent_death_case(self, during_launch):
        with tempfile.TemporaryDirectory(prefix='code-crawl-parent-death-test-') as temp:
            root=Path(temp);payload_file=root/'payload.json';guard_file=root/'guard.pid';parent=None;payload=None;guard=None
            payload_code='import json,os,time;from pathlib import Path;Path('+repr(str(payload_file))+').write_text(json.dumps({"pid":os.getpid(),"parent":os.getppid(),"group":os.getpgrp(),"credentialPresent":"GITHUB_TOKEN" in os.environ}));time.sleep(20)'
            program='import os,signal,sys;from pathlib import Path;import control.github as gh;os.environ["GITHUB_TOKEN"]="owned-fixture"\n'
            if during_launch:
                program+='original=gh.subprocess.Popen\ndef launch(*args,**kwargs):\n p=original(*args,**kwargs);Path('+repr(str(guard_file))+').write_text(str(p.pid));os.kill(os.getpid(),signal.SIGKILL)\ngh.subprocess.Popen=launch\n'
            program+='gh.run_bounded([sys.executable,"-c",'+repr(payload_code)+'],work_root='+repr(str(root))+',limits=gh.Limits(minFreeDiskBytes=32*1024*1024,maxWorkBytes=64*1024*1024),timeout=10)'
            def alive(pid):
                result=subprocess.run(['/bin/ps','-p',str(pid),'-o','stat='],capture_output=True,text=True)
                return result.returncode==0 and bool(result.stdout.strip()) and not result.stdout.strip().startswith('Z')
            try:
                parent=subprocess.Popen([sys.executable,'-c',program],cwd=PROJECT,start_new_session=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                expected=guard_file if during_launch else payload_file;deadline=time.monotonic()+3
                while not expected.exists() and time.monotonic()<deadline:time.sleep(.02)
                self.assertTrue(expected.exists())
                if during_launch:
                    guard=int(guard_file.read_text());parent.wait(timeout=3)
                else:
                    payload=json.loads(payload_file.read_bytes());guard=payload['parent'];self.assertEqual(payload['group'],guard);self.assertFalse(payload['credentialPresent'])
                    parent.kill();parent.wait(timeout=3)
                deadline=time.monotonic()+3
                while alive(guard) and time.monotonic()<deadline:time.sleep(.02)
                self.assertFalse(alive(guard),'watchdog did not retire after worker hard death')
                if payload_file.exists():
                    payload=json.loads(payload_file.read_bytes());self.assertFalse(alive(payload['pid']),'payload survived worker hard death')
            finally:
                if parent is not None and parent.poll() is None:parent.kill();parent.wait()
                if guard:
                    try:os.killpg(guard,signal.SIGKILL)
                    except ProcessLookupError:pass

    def test_worker_reconciles_committed_publication_without_second_fetch(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);store=Store(root/'state.sqlite3');job,_=store.admit_job('u','fixture/widgets',123,'owned-replay-key')
            stale=store.claim_next_job('dead',now=time.time()-400)
            store.update_job(job['id'],worker_id='dead',now=time.time()-399,commit='a'*40,snapshot_sha256='b'*64,release_id='already-active')
            result={'repository':'fixture/widgets','sourceCommit':'a'*40,'snapshotSha256':'b'*64,'releaseId':'already-active','resultUrl':'https://code.example/widgets'}
            publisher=mock.Mock();publisher.find.return_value=result;publisher.verify.return_value=result
            worker=Worker({'database':str(store.path),'workerRoot':str(root/'work'),'limits':{'minFreeDiskBytes':32*1024*1024,'maxWorkBytes':64*1024*1024},'maxQueue':20},store=store,publisher=publisher)
            with mock.patch('control.worker.resolve_public_repository',side_effect=AssertionError('must not refetch')):
                self.assertFalse(worker.run_once())
            finished=store.get_job(job['id']);self.assertEqual(finished['status'],'ready');self.assertEqual(finished['attempts'],1)
            self.assertEqual(finished['result_url'],result['resultUrl']);publisher.publish.assert_not_called()

    def test_worker_failure_is_bounded_public_message_and_releases_lease(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);store=Store(root/'state.sqlite3');job,_=store.admit_job('u','fixture/widgets',123,'owned-failure-key')
            publisher=mock.Mock();publisher.find.return_value=None
            worker=Worker({'database':str(store.path),'workerRoot':str(root/'work'),'limits':{'minFreeDiskBytes':32*1024*1024,'maxWorkBytes':64*1024*1024}},store=store,publisher=publisher)
            with mock.patch('control.worker.resolve_public_repository',side_effect=OSError('/private/path token=neverpublic')):
                worker.run_once()
            finished=store.get_job(job['id']);self.assertEqual(finished['status'],'failed');self.assertIsNone(finished['lease_owner'])
            self.assertNotIn('private',finished['error_message']);self.assertNotIn('token',finished['error_message'])

    def test_last_attempt_committed_publication_reconciles_before_terminal_recovery(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);store=Store(root/'state.sqlite3');job,_=store.admit_job('u','fixture/widgets',123,'owned-third-crash',now=1)
            for index in range(3):
                started=2+index*200;store.claim_next_job('dead',now=started)
                store.update_job(job['id'],worker_id='dead',now=started+1,commit='a'*40,snapshot_sha256='b'*64,release_id='committed')
                if index<2:store.recover_expired_jobs(now=started+181)
            result={'repository':'fixture/widgets','sourceCommit':'a'*40,'snapshotSha256':'b'*64,'releaseId':'committed','resultUrl':'/widgets/explore'}
            publisher=mock.Mock();publisher.find.return_value=result;publisher.verify.return_value=result
            worker=Worker({'database':str(store.path),'workerRoot':str(root/'work'),'limits':{'minFreeDiskBytes':32*1024*1024,'maxWorkBytes':64*1024*1024}},store=store,publisher=publisher)
            self.assertFalse(worker.run_once())
            self.assertEqual(store.get_job(job['id'])['status'],'ready');self.assertEqual(store.get_job(job['id'])['attempts'],3)
            publisher.publish.assert_not_called()

    def test_host_disk_floor_stops_readiness_and_claim_without_charging_or_failing_queued_work(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);store=Store(root/'state.sqlite3');job,_=store.admit_job('u','fixture/widgets',123,'owned-disk-floor')
            worker=Worker({'database':str(store.path),'workerRoot':str(root/'work'),'limits':{'minFreeDiskBytes':32*1024*1024,'maxWorkBytes':64*1024*1024}},store=store,publisher=mock.Mock())
            with mock.patch('control.worker.shutil.disk_usage',return_value=shutil._ntuple_diskusage(100,99,1)):
                worker.pulse();self.assertFalse(store.worker_ready());self.assertFalse(worker.run_once())
                with self.assertRaises(CrawlError):worker._check()
            self.assertEqual(store.get_job(job['id'])['status'],'queued');self.assertEqual(store.get_job(job['id'])['attempts'],0)


class NativePreparationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime=PROJECT/'.local/bin/code-crawl-truss-runtime'
        cls.hierarchy=PROJECT/'.local/bin/code-crawl-truss-hierarchy'
        if not cls.runtime.is_file() or not cls.hierarchy.is_file():raise unittest.SkipTest('qualified native images not installed')
        cls.temp=tempfile.TemporaryDirectory(prefix='code-crawl-control-native-');cls.root=Path(cls.temp.name)
        checkout=cls.root/'checkout';checkout.mkdir();git(checkout,'init','-q');git(checkout,'remote','add','origin','https://github.com/codex-fixtures/worker-boundary.git')
        (checkout/'README.md').write_text('Owned worker fixture.\n');(checkout/'src').mkdir();(checkout/'src/space file.py').write_text('def useful():\n    return 1\n')
        (checkout/'external-link').symlink_to('/tmp/owned-outside-never-read')
        git(checkout,'add','.');git(checkout,'commit','-qm','owned regular and symlink inventory');commit=git(checkout,'rev-parse','HEAD')
        git(checkout,'update-index','--add','--cacheinfo','160000,'+commit+',vendor/submodule');git(checkout,'commit','-qm','owned gitlink inventory')
        cls.bundle=cls.root/'bundle';env=dict(clean_environment(),CODE_CRAWL_RUNTIME=str(cls.runtime),CODE_CRAWL_HIERARCHY=str(cls.hierarchy),CODE_CRAWL_PYTHON=sys.executable)
        completed=subprocess.run([str(PROJECT/'scripts/prepare-repository.sh'),str(checkout),str(cls.bundle)],env=env,capture_output=True,text=True,timeout=90)
        if completed.returncode:raise AssertionError(completed.stderr+'\n'+completed.stdout)
        (cls.bundle/'bin').mkdir();(cls.bundle/'bin/code-crawl-service').write_bytes(b'owned-test');(cls.bundle/'bin/code-crawl-service').chmod(0o755)
        (cls.bundle/'web/dist').mkdir(parents=True);(cls.bundle/'web/dist/index.html').write_text('<title>Owned fixture</title>')

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls,'temp'):_remove_candidate(cls.root);cls.temp.cleanup()

    def test_real_native_exclusions_preserved_without_materializing_links(self):
        records=[json.loads(line) for line in (self.bundle/'data/snapshot.ndjson').read_text().splitlines()]
        files={row['path']:row for row in records if row.get('kind')=='file'}
        self.assertEqual(records[-1]['excluded'],2);self.assertEqual(records[-1]['files'],4)
        for name in ['external-link','vendor/submodule']:
            self.assertEqual(files[name]['analysis'],'excluded');self.assertIsNone(files[name]['sha256']);self.assertFalse((self.bundle/'source'/name).exists())
        self.assertEqual(set((self.bundle/'data/source-allowlist.txt').read_text().splitlines()),{'README.md','src/space file.py'})
        collection=module('owned_collection','deploy/build-collection.py');receipt=collection.validate(self.bundle)
        self.assertEqual(receipt['cohorts'][0]['excludedSourceFiles'],2)
        release=module('owned_release','deploy/validate-release.py');receipt=release.validate(self.bundle,require_collection=True,approved_repositories=['codex-fixtures/worker-boundary'])
        self.assertEqual(receipt['servedSourceFiles'],2);self.assertEqual(receipt['excludedSourceFiles'],2)

    def test_native_preparation_publishes_structure_without_a_legacy_guide(self):
        data = self.bundle / 'data'
        meta = json.loads((data / 'meta.json').read_bytes())
        catalog = json.loads((data / 'architecture/catalog.json').read_bytes())
        routes = json.loads((data / 'routes.json').read_bytes())
        registry = json.loads((data / 'repositories.json').read_bytes())['repositories'][0]
        self.assertEqual(catalog['sourceCommit'], meta['commit'])
        self.assertEqual(catalog['snapshotSha256'], meta['snapshotSha256'])
        self.assertEqual(catalog['reviewStatus'], 'inventory-only')
        self.assertFalse((data / 'book').exists())
        self.assertFalse(registry['bookAvailable'])
        self.assertIsNone(routes['defaultEdition'])
        self.assertEqual(routes['chapters'], [])

    def test_excluded_source_cannot_be_materialized_or_served(self):
        copy=self.root/'bad-excluded';shutil.copytree(self.bundle,copy);(copy/'source').chmod(0o755);(copy/'source/external-link').write_text('must not publish')
        collection=module('bad_collection','deploy/build-collection.py')
        with self.assertRaises(ValueError):collection.validate(copy)
        release=module('bad_release','deploy/validate-release.py')
        with self.assertRaises(ValueError):release.validate(copy,approved_repositories=['codex-fixtures/worker-boundary'])
        _remove_candidate(copy)

    def test_public_provenance_binds_exact_registered_commit_snapshot_and_id(self):
        # Default Truss is the curated anchor; the actual native fixture is an extra cohort.
        anchor=self.root/'anchor';shutil.copytree(self.bundle,anchor)
        meta=json.loads((anchor/'data/meta.json').read_bytes());meta['repo']='finiteloop/truss';(anchor/'data/meta.json').write_text(json.dumps(meta))
        routes=module('proof_routes','deploy/build-routes.py');routes.build(anchor);(anchor/'data/repositories.json').unlink()
        collection=module('proof_collection','deploy/build-collection.py');collection.build(anchor,[self.bundle])
        extra=json.loads((anchor/'data/repositories.json').read_bytes())['repositories'][1]
        record={'repository':extra['repository'],'githubId':123,'visibility':'public','sourceCommit':extra['sourceCommit'],'snapshotSha256':extra['snapshotSha256'],'checkedAt':int(time.time()),'acquisition':'anonymous-github-https'}
        path=anchor/'publication/public-github-repositories.json';path.write_text(json.dumps({'schema':'code-crawl-public-github-provenance-v1','repositories':[record]}))
        release=module('proof_release','deploy/validate-release.py');self.assertEqual(release.public_provenance(anchor,True),{extra['repository']})
        for field,value in [('sourceCommit','0'*40),('snapshotSha256','0'*64),('visibility','private'),('githubId',True)]:
            path.write_text(json.dumps({'schema':'code-crawl-public-github-provenance-v1','repositories':[dict(record,**{field:value})]}))
            with self.subTest(field=field),self.assertRaises(ValueError):release.public_provenance(anchor,True)
        path.write_text(json.dumps({'schema':'code-crawl-public-github-provenance-v1','repositories':[]}))
        with self.assertRaises(ValueError):release.public_provenance(anchor,True)
        _remove_candidate(anchor)

    def test_publication_rollback_preserves_old_registry_and_shared_file_modes(self):
        deployment=self.root/'deployment';previous=deployment/'releases/before';shutil.copytree(self.bundle,previous)
        meta=json.loads((previous/'data/meta.json').read_bytes());meta['repo']='finiteloop/truss';(previous/'data/meta.json').write_text(json.dumps(meta))
        catalog_path=previous/'data/architecture/catalog.json';catalog=json.loads(catalog_path.read_bytes());catalog['sourceRepository']='finiteloop/truss';catalog_path.write_text(json.dumps(catalog))
        routes=module('rollback_routes','deploy/build-routes.py');routes.build(previous);(previous/'data/repositories.json').unlink()
        collection=module('rollback_collection','deploy/build-collection.py');collection.build(previous)
        (deployment/'current').symlink_to('releases/before');(deployment/'receipts').mkdir()
        original_index=(previous/'data/repositories.json').read_bytes();original_mode=(previous/'source/README.md').stat().st_mode
        config={'deployRoot':str(deployment),'projectRoot':str(PROJECT),'channel':'current','publicationPort':4060,'publicOrigin':'https://owned.example','limits':{'minFreeDiskBytes':32*1024*1024,'maxWorkBytes':64*1024*1024}}
        publisher=Publisher(config)
        def activate(name,expected,lock,rollback=False,**options):
            require_expected(deployment,'current',expected)
            temporary=deployment/'next';temporary.symlink_to('releases/'+name);temporary.replace(deployment/'current')
        publisher._activate=activate
        publisher.verify=mock.Mock(side_effect=CrawlError('publication_verification','owned failure'))
        native_meta=json.loads((self.bundle/'data/meta.json').read_bytes())
        provenance={'repository':native_meta['repo'],'github_id':123,'commit':native_meta['commit']}
        fresh={'repository':native_meta['repo'],'github_id':123,'checked_at':int(time.time())}
        with mock.patch('control.publication.resolve_public_repository',return_value=fresh),self.assertRaises(CrawlError):
            publisher.publish(self.bundle,provenance,'owned-job')
        self.assertEqual(current_release(deployment,'current'),previous.resolve())
        self.assertEqual((previous/'data/repositories.json').read_bytes(),original_index)
        self.assertEqual((previous/'source/README.md').stat().st_mode,original_mode)
        self.assertEqual([p.name for p in (deployment/'releases').iterdir()],['before'])
        # Same path, successful verification: namespace and durable approval survive.
        publisher.verify=mock.Mock(side_effect=lambda result:result)
        checkpoints=[]
        with mock.patch('control.publication.resolve_public_repository',return_value=fresh):
            result=publisher.publish(self.bundle,provenance,'owned-job',checkpoint=checkpoints.append)
        self.assertEqual(find_published(config,native_meta['repo']),result);self.assertEqual(checkpoints,[result])
        active=current_release(deployment,'current');release=module('success_release','deploy/validate-release.py')
        self.assertEqual(release.public_provenance(active,True),{native_meta['repo']})
        self.assertEqual((previous/'data/repositories.json').read_bytes(),original_index)
        _remove_candidate(deployment)


if __name__=='__main__':unittest.main()
