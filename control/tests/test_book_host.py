import os
import unittest
from unittest.mock import patch
from control.book_host import provider_environment

class ProviderEnvironmentTests(unittest.TestCase):
    def test_direct_credentials_do_not_need_private_infrastructure(self):
        with patch.dict(os.environ, {"MINIMAX_API_KEY":"owned-fixture"}, clear=True):
            self.assertEqual(provider_environment()["MINIMAX_API_KEY"], "owned-fixture")
    def test_missing_credentials_fail_before_worker_start(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError): provider_environment()
