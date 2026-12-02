"""Standalone defaults must finish atlas crawls without requiring an AI queue."""
import json
from pathlib import Path
import tempfile
import unittest
from control.store import Store, PUBLIC_OWNER
from control.publication import find_published


class Standalone(unittest.TestCase):
    def test_completed_atlases_release_slots_when_book_generation_is_disabled(self):
        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp)/'control.sqlite', book_generation_enabled=False)
            for number in range(12):
                job, created = store.admit_job(PUBLIC_OWNER, 'fixture/repo'+str(number), number+1, 'request-key-0000'+str(number))
                self.assertTrue(created)
                store.update_job(job['id'], status='ready', commit='a'*40, snapshot_sha256='b'*64)
            self.assertEqual(len(store.list_jobs(PUBLIC_OWNER)), 12)

    def test_available_atlas_is_primary_until_a_book_exists(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); release=root/'releases/initial'
            (release/'data').mkdir(parents=True)
            (root/'current').symlink_to('releases/initial')
            entry={'repository':'octocat/spoon-knife', 'key':'octocat/spoon-knife'.encode().hex(),
                   'canonicalBasePath':'/spoon-knife','sourceCommit':'a'*40,'snapshotSha256':'b'*64,'bookAvailable':False}
            path=release/'data/repositories.json'
            for available, target in [(False,'/spoon-knife/explore'),(True,'/spoon-knife')]:
                entry['bookAvailable']=available; path.write_text(json.dumps({'repositories':[entry]}))
                result=find_published({'deployRoot':str(root),'channel':'current','bookGenerationEnabled':False}, 'octocat/spoon-knife')
                self.assertEqual(result['resultUrl'],target)


if __name__ == '__main__': unittest.main()
