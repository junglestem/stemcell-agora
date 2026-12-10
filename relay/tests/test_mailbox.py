import unittest
from urllib.parse import parse_qs

from relay.mailbox import MailboxClient, MailboxError

from .support import GRAPH, TOKEN, FakeGraph

MESSAGE = {"subject": "Hello", "body": {"contentType": "Text", "content": "hi"}, "toRecipients": [{"emailAddress": {"address": "a@example.com"}}]}


class MailboxClientTests(unittest.TestCase):
    def test_token_request_is_client_credentials_for_graph_default_scope(self):
        graph = FakeGraph()
        MailboxClient(GRAPH, http=graph).send_message(MESSAGE)
        (request,) = graph.token_requests
        self.assertEqual(request["url"], "https://login.microsoftonline.com/tenant-1/oauth2/v2.0/token")
        self.assertEqual(request["data"]["grant_type"], "client_credentials")
        self.assertEqual(request["data"]["client_id"], "client-1")
        self.assertEqual(request["data"]["client_secret"], "graph-secret-do-not-log")
        self.assertEqual(request["data"]["scope"], "https://graph.microsoft.com/.default")

    def test_sendmail_request_shape_is_send_only_as_the_notifications_mailbox(self):
        graph = FakeGraph()
        MailboxClient(GRAPH, http=graph).send_message(MESSAGE)
        (request,) = graph.sendmail_requests
        self.assertEqual(request["url"], "https://graph.microsoft.com/v1.0/users/notifications%40acme.jstem.io/sendMail")
        self.assertEqual(request["headers"]["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(request["headers"]["Content-Type"], "application/json")
        self.assertEqual(request["json"], {"message": MESSAGE, "saveToSentItems": False})
        self.assertEqual(request["timeout"], 30)
        self.assertEqual(len(graph.sendmail_requests) + len(graph.token_requests), 2)  # nothing else: no read, list or delete call

    def test_the_token_is_cached_across_sends(self):
        graph = FakeGraph()
        client = MailboxClient(GRAPH, http=graph)
        client.send_message(MESSAGE)
        client.send_message(MESSAGE)
        self.assertEqual((len(graph.token_requests), len(graph.sendmail_requests)), (1, 2))

    def test_a_message_without_recipients_is_not_sent(self):
        graph = FakeGraph()
        with self.assertRaises(MailboxError):
            MailboxClient(GRAPH, http=graph).send_message({"subject": "x"})
        self.assertEqual(graph.sendmail_requests, [])

    def test_graph_errors_carry_status_and_say_whether_to_retry(self):
        for status, transient in ((400, False), (403, False), (429, True), (503, True)):
            graph = FakeGraph(sendmail_status=status, sendmail_body={"error": {"message": "nope"}})
            with self.assertRaises(MailboxError) as ctx:
                MailboxClient(GRAPH, http=graph).send_message(MESSAGE)
            self.assertEqual((ctx.exception.status_code, ctx.exception.transient), (status, transient), status)
            self.assertIn("nope", str(ctx.exception))

    def test_a_rejected_cached_token_is_dropped_and_retried_later(self):
        graph = FakeGraph(sendmail_status=401)
        client = MailboxClient(GRAPH, http=graph)
        with self.assertRaises(MailboxError) as ctx:
            client.send_message(MESSAGE)
        self.assertTrue(ctx.exception.transient)
        graph.sendmail_status = 202
        client.send_message(MESSAGE)  # no exception: the sixty-second-old 401 did not poison the client

    def test_token_failure_is_an_error_and_never_echoes_the_secret(self):
        graph = FakeGraph(token_ok=False)
        with self.assertRaises(MailboxError) as ctx:
            MailboxClient(GRAPH, http=graph).send_message(MESSAGE)
        self.assertTrue(ctx.exception.transient)
        self.assertIn("Unable to acquire Microsoft Graph token", str(ctx.exception))
        self.assertNotIn("graph-secret-do-not-log", str(ctx.exception))
        self.assertEqual(graph.sendmail_requests, [])

    def test_save_to_sent_follows_configuration(self):
        from dataclasses import replace

        graph = FakeGraph()
        MailboxClient(replace(GRAPH, save_to_sent=True), http=graph).send_message(MESSAGE)
        self.assertTrue(graph.sendmail_requests[0]["json"]["saveToSentItems"])
