import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from social_agent.adapters import AdapterError, EnvProfileCredentialResolver, FakeSocialHttpResponse, UrllibSocialHttpTransport


class LiveTransportBoundaryTests(unittest.TestCase):

    def test_adapter_config_rejects_secret_like_credential_profile(self):
        from social_agent.config import AdapterConfig, load_config
        with self.assertRaises(ValueError):
            AdapterConfig(credential_profile_id="TOKEN=hooksecret123")
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "bad.yaml"
            cfg.write_text("""adapters:
  x:
    credential_profile_id: TOKEN=hooksecret123
""", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(cfg)

    def test_env_profile_resolver_uses_profile_label_not_raw_secret(self):
        with patch.dict(os.environ, {"SOCIAL_AGENT_CREDENTIAL_X_LOCAL": "secret-token"}, clear=True):
            resolver = EnvProfileCredentialResolver()
            self.assertEqual(resolver.resolve("x-local"), "secret-token")
            with self.assertRaisesRegex(AdapterError, "not available"):
                resolver.resolve("missing")

    def test_urllib_transport_records_only_profile_not_bearer_token(self):
        transport = UrllibSocialHttpTransport(base_url="https://api.example.test")
        with patch.dict(os.environ, {"SOCIAL_AGENT_CREDENTIAL_X_LOCAL": "secret-token"}, clear=True):
            with patch("urllib.request.urlopen") as urlopen:
                urlopen.return_value.__enter__.return_value.status = 200
                urlopen.return_value.__enter__.return_value.read.return_value = b'{"id":"remote-1"}'
                result = transport.post(platform="x", endpoint="/2/tweets", payload={"text": "hello"}, headers={"X-Credential-Profile": "x-local", "Idempotency-Key": "idem"})

        self.assertIsInstance(result, FakeSocialHttpResponse)
        self.assertEqual(result.json_body["id"], "remote-1")
        self.assertEqual(transport.calls[0]["credential_profile_id"], "x-local")
        self.assertNotIn("secret-token", repr(transport.calls))
        request = urlopen.call_args.args[0]
        self.assertEqual(request.headers["Authorization"], "Bearer secret-token")


if __name__ == "__main__":
    unittest.main()
