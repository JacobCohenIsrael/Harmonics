"""Offline regression checks for the one-shot reader. No signed-in clients needed."""
import json
import os
from unittest import TestCase, mock

import trello_read as reader

BOARD, WORKSPACE, LIST, CARD = (c * 24 for c in "abcd")


def ari(kind, value):
    return f"ari:cloud:trello::{kind}/workspace/{WORKSPACE}/{value}"


def page():
    return {"board": {"id": ari("board", BOARD), "name": "Pilot"}, "hasNextPage": False,
            "lists": [{"id": ari("list", LIST), "name": "Ready", "cards": [
                {"id": ari("card", CARD), "name": "A title", "shortUrl": "https://trello.com/c/ABcd1234",
                 "closed": False, "description": "PRIVATE", "comments": ["PRIVATE"]}]}]}


class ReaderTest(TestCase):
    def test_mcp_follows_pages_and_strips_private_text(self):
        first = dict(page(), lists=[], hasNextPage=True, nextCursor="second")
        read = mock.Mock(side_effect=[first, page()])
        result = reader.from_mcp(BOARD, WORKSPACE, read)
        args = {"boardIdOrUrl": ari("board", BOARD), "filter": "open", "limit": 50}
        self.assertEqual(read.call_args_list, [mock.call(args), mock.call(dict(args, cursor="second"))])
        self.assertEqual(result["cards"][0]["idList"], LIST)
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_mcp_rejects_wrong_board_incomplete_pages_and_untrusted_urls(self):
        for bad in [dict(page(), board={"id": ari("board", LIST)}),
                    dict(page(), hasNextPage=True, nextCursor="loop")]:
            with self.assertRaises(reader.ReadError):
                reader.from_mcp(BOARD, WORKSPACE, mock.Mock(return_value=bad))
        for change in [{"closed": True}, {"boardId": LIST}, {"shortUrl": "https://example.org/c/ABcd1234"}]:
            bad = page()
            bad["lists"][0]["cards"][0].update(change)
            with self.assertRaises(reader.ReadError):
                reader.from_mcp(BOARD, WORKSPACE, mock.Mock(return_value=bad))

    @mock.patch.dict(os.environ, {"TRELLO_API_KEY": "testkey", "TRELLO_TOKEN": "testtoken"})
    @mock.patch("board_connections.http.client.HTTPSConnection")
    def test_rest_is_one_fixed_get_and_keeps_tokens_out_of_url_and_data(self, client):
        conn = client.return_value
        response = conn.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps({
            "id": BOARD, "name": "Pilot", "idOrganization": WORKSPACE, "closed": False,
            "lists": [{"id": LIST, "name": "Ready"}],
            "cards": [{"id": CARD, "idBoard": BOARD, "idList": LIST, "name": "A title",
                       "shortLink": "ABcd1234", "closed": False, "desc": "PRIVATE"}]}).encode()
        result = reader.CONNECTIONS["rest"].read(BOARD, WORKSPACE)
        self.assertEqual(result, reader.from_mcp(BOARD, WORKSPACE, mock.Mock(return_value=page())))
        client.assert_called_once_with("api.trello.com", timeout=20)
        conn.request.assert_called_once()
        method, path = conn.request.call_args.args
        self.assertEqual(method, "GET")
        self.assertTrue(path.startswith("/1/boards/" + BOARD + "?"))
        self.assertNotIn("testtoken", path + json.dumps(result))
        self.assertIn("testtoken", conn.request.call_args.kwargs["headers"]["Authorization"])
        with self.assertRaises(reader.ReadError):
            reader.CONNECTIONS["rest"].read(BOARD, LIST)

    @mock.patch.dict(os.environ, {"TRELLO_API_KEY": "testkey", "TRELLO_TOKEN": "testtoken"})
    @mock.patch("board_connections.http.client.HTTPSConnection")
    def test_rest_never_follows_redirects_or_retries_errors(self, client):
        conn = client.return_value
        for status in (302, 403, 429):
            conn.getresponse.return_value.status = status
            with self.assertRaises(reader.ReadError):
                reader.CONNECTIONS["rest"].read(BOARD, WORKSPACE)
        self.assertEqual(conn.request.call_count, 3)

    @mock.patch("trello_read.running_scope")
    @mock.patch("trello_read.subprocess.run")
    def test_publication_uses_only_stdin_and_rechecks_scope(self, run, scope):
        scope.return_value = (LIST, WORKSPACE)
        data = b'{"name":"$(untrusted)"}'
        with self.assertRaises(reader.ReadError):
            reader.publish(BOARD, WORKSPACE, data)
        run.assert_not_called()
        scope.return_value = (BOARD, WORKSPACE)
        reader.publish(BOARD, WORKSPACE, data)
        self.assertEqual(run.call_args.kwargs["input"], data)
        self.assertNotIn("untrusted", str(run.call_args.args))
