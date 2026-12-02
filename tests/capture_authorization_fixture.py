"""Synthetic process authorization for tests with injected capture I/O."""
from datetime import datetime, timedelta, timezone
import json
import os
import unittest
from unittest.mock import patch

from aql.research_capture_authorization import CAPTURE_SCOPE


class CaptureAuthorizationTestCase(unittest.TestCase):
    def setUp(self):
        self.release_sha = "1" * 40
        self.enterContext(patch(
            "aql.research_capture_authorization._capture_release_sha", return_value=self.release_sha,
        ))
        self.authorization = {
            "owner_decision": "synthetic-test-decision",
            "scope": CAPTURE_SCOPE,
            "release_sha": self.release_sha,
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
        }
        self.enterContext(patch.dict(os.environ, {
            "AQL_CAPTURE_AUTHORIZATION": json.dumps(self.authorization),
        }))
