"""Exercise interchangeable board connections without network or real credentials."""
import base64
from functools import partial
import io
import json
import os
from unittest import TestCase, mock

from board_auth import basic_auth, bearer_auth, oauth_key_token_auth
from board_connections import Connection, ReadError, TemporaryReadError, codex_apps, https_get, select_connection
import trello_read


def project_issues(project, request):
    return request(f"/projects/{project}/issues")["issues"]


class ConnectionTest(TestCase):
    @mock.patch.dict(os.environ, {"TEST_USER": "sam@example.invalid", "TEST_SECRET": "fixture"})
    @mock.patch("board_connections.http.client.HTTPSConnection")
    def test_second_provider_uses_same_reader_with_two_auth_schemes(self, client):
        def profile(auth):
            return Connection(partial(https_get, "tracker.invalid", auth), project_issues)

        profiles = {"basic": profile(basic_auth("TEST_USER", "TEST_SECRET")),
                    "token": profile(bearer_auth("TEST_SECRET"))}
        response = client.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"issues": ["P-42"]}'
        encoded = base64.b64encode(b"sam@example.invalid:fixture").decode()
        for kind, header in [("basic", "Basic " + encoded), ("token", "Bearer fixture")]:
            self.assertEqual(select_connection(profiles, kind).read("P"), ["P-42"])
            client.return_value.request.assert_called_with(
                "GET", "/projects/P/issues", headers={"Authorization": header})
        self.assertNotIn("fixture", repr(profiles))

    @mock.patch.dict(os.environ, {"TEST_KEY": "key123", "TEST_SECRET": "original"})
    def test_resolves_current_secret_only_when_needed(self):
        auth = oauth_key_token_auth("TEST_KEY", "TEST_SECRET")
        self.assertEqual(auth(), 'OAuth oauth_consumer_key="key123", oauth_token="original"')
        os.environ["TEST_SECRET"] = "rotated"
        self.assertIn('oauth_token="rotated"', auth())

    @mock.patch("board_connections.http.client.HTTPSConnection")
    def test_invalid_credentials_fail_before_network_and_do_not_leak(self, client):
        for bad in ["", " ", "sensitive\r\nInjected: bad", 'sensitive"']:
            with mock.patch.dict(os.environ, {"TEST_KEY": "abc", "TEST_SECRET": bad}):
                with self.assertRaises(ReadError) as error:
                    with https_get("tracker.invalid", oauth_key_token_auth("TEST_KEY", "TEST_SECRET")) as read:
                        read("/issues")
                self.assertNotIn("sensitive", str(error.exception))
        client.assert_not_called()

    @mock.patch("board_connections.http.client.HTTPSConnection")
    def test_absolute_paths_are_rejected_before_auth(self, client):
        auth = mock.Mock()
        with https_get("tracker.invalid", auth) as read:
            for path in ("https://another.invalid/", "//another.invalid/", "/issues\r\n", "/\\redirect"):
                with self.assertRaises(ReadError):
                    read(path)
        client.assert_not_called()
        auth.assert_not_called()

    @mock.patch.dict(os.environ, {"TRELLO_TOKEN": "private", "TRELLO_API_KEY": "alsoPrivate"})
    def test_docker_never_inherits_trello_credentials(self):
        env = trello_read.docker_env()
        self.assertNotIn("TRELLO_TOKEN", env)
        self.assertNotIn("TRELLO_API_KEY", env)

    @mock.patch.dict(os.environ, {"TRELLO_TOKEN": "private"})
    @mock.patch("board_connections.shutil.which", return_value="codex")
    @mock.patch("board_connections.subprocess.Popen")
    def test_mcp_channel_has_fixed_tool_and_action_and_no_model_turn(self, popen, _which):
        process = popen.return_value
        process.stdin = io.StringIO()
        replies = [{}, {"thread": {"id": "ephemeral"}}, {"content": [{"text": '{"issues":[]}'}]}]
        process.stdout = io.StringIO("\n".join(json.dumps({"id": i, "result": value}) for i, value in enumerate(replies, 1)))
        with codex_apps("fixture.list", "list") as read:
            with self.assertRaises(ReadError):
                read({"action": "mutate"})
            self.assertEqual(read({"cursor": "abc"}), {"issues": []})
            sent = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
        self.assertTrue(process.stdout.closed)
        self.assertEqual([m["method"] for m in sent],
                         ["initialize", "initialized", "thread/start", "mcpServer/tool/call"])
        self.assertEqual(sent[-1]["params"]["arguments"], {"cursor": "abc", "action": "list"})
        self.assertEqual(sent[-1]["params"]["tool"], "fixture.list")
        self.assertNotIn("TRELLO_TOKEN", popen.call_args.kwargs["env"])

    @mock.patch("board_connections.shutil.which", return_value="codex")
    @mock.patch("board_connections.subprocess.Popen")
    def test_mcp_retries_only_transient_failures_and_redacts_messages(self, popen, _which):
        for message, expected in [("429 rate limit PRIVATE", TemporaryReadError),
                                  ("504 Gateway Timeout PRIVATE", TemporaryReadError),
                                  ("access denied PRIVATE", ReadError)]:
            for envelope in ("tool", "payload", "rpc"):
                with self.subTest(message=message, envelope=envelope):
                    body = {"error": True, "message": message}
                    result = {"isError": envelope == "tool", "content": [{"text": json.dumps(body)}]}
                    reply = {"error": body} if envelope == "rpc" else {"result": result}
                    process = popen.return_value
                    process.stdin = io.StringIO()
                    process.stdout = io.StringIO("\n".join([json.dumps({"id": 1, "result": {}}),
                                      json.dumps({"id": 2, "result": {"thread": {"id": "tmp"}}}),
                                      json.dumps(dict(reply, id=3))]))
                    with self.assertRaises(ReadError) as error:
                        with codex_apps("fixture.list", "list") as read:
                            read({})
                    self.assertIs(type(error.exception), expected)
                    self.assertNotIn("PRIVATE", str(error.exception))

    def test_unknown_connection_is_rejected(self):
        with self.assertRaises(ReadError):
            select_connection(trello_read.CONNECTIONS, "basic")

    @mock.patch.dict(os.environ, {"HARMONICS_TRELLO_BOARD_ID": "a" * 24,
                                  "HARMONICS_TRELLO_WORKSPACE_ID": "b" * 24,
                                  "HARMONICS_TRELLO_CONNECTION": "rest",
                                  "TRELLO_TOKEN": ""})
    @mock.patch("board_connections.subprocess.Popen")
    def test_selection_never_falls_back_to_a_signed_in_account(self, popen):
        with mock.patch("sys.argv", ["reader", "--check"]), self.assertRaises(ReadError):
            trello_read.main()
        popen.assert_not_called()

    @mock.patch.dict(os.environ, {"HARMONICS_TRELLO_BOARD_ID": "a" * 24,
                                  "HARMONICS_TRELLO_WORKSPACE_ID": "b" * 24,
                                  "HARMONICS_TRELLO_CONNECTION": "rest"})
    def test_explicit_profile_and_legacy_source_take_precedence(self):
        mcp = mock.Mock()
        mcp.read.return_value = {"id": "a" * 24, "name": "Pilot", "lists": [], "cards": []}
        with mock.patch.dict(trello_read.CONNECTIONS, {"mcp": mcp}), mock.patch("builtins.print"):
            for option in ("--source", "--connection"):
                with mock.patch("sys.argv", ["reader", "--check", option, "mcp"]):
                    trello_read.main()
        self.assertEqual(mcp.read.call_count, 2)
