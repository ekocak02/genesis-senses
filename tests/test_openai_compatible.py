from array import array
from email import policy
from email.parser import BytesParser
from io import BytesIO
import json
import os
import struct
import unittest
from unittest.mock import patch
import wave

from genesis_senses import openai_compatible
from genesis_senses.errors import SensesError

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import sleep


@contextmanager
def endpoint(reply):
    # A disposable synthetic server. Its responses and credentials are test literals.
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append((self.path, dict(self.headers), body))
            status, headers, response = reply(len(requests))
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            try:
                self.wfile.write(response)
            except OSError:
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", requests
        finally:
            server.shutdown()
            worker.join()


def json_reply(value):
    raw = json.dumps(value).encode()
    return 200, {"Content-Type": "application/json", "Content-Length": str(len(raw))}, raw


def config(url, **options):
    return {"provider": "openai-compatible", "model": "fixture-transcription",
            "options": {"base_url": url, **options}}


def samples(*values):
    return array("f", values or (0.0, -1.0, 0.5, 1.0))


def parts(headers, body):
    raw = b"MIME-Version: 1.0\r\nContent-Type: " + headers["Content-Type"].encode() + b"\r\n\r\n" + body
    message = BytesParser(policy=policy.default).parsebytes(raw)
    return {part.get_param("name", header="content-disposition"): part for part in message.iter_parts()}


class OpenAICompatibleTests(unittest.TestCase):
    def test_only_selected_samples_become_a_mono_wav(self):
        with endpoint(lambda _: json_reply({"text": "Synthetic transcript."})) as (url, requests), patch.dict(
                os.environ, {"SENSES_FIXTURE_KEY": "dummy-senses-key", "HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}):
            adapter = openai_compatible.create(config(url + "/", api_key_env="SENSES_FIXTURE_KEY"))
            self.assertEqual(adapter.name, "openai-compatible")
            self.assertIsInstance(adapter.revision, str)
            self.assertNotIn("dummy-senses-key", adapter.revision)
            self.assertEqual(requests, [])
            self.assertEqual(adapter.transcribe(samples(), sample_rate=16000, language="tr"), "Synthetic transcript.")
        path, headers, body = requests[0]
        self.assertEqual((path, headers["Authorization"]), ("/v1/audio/transcriptions", "Bearer dummy-senses-key"))
        form = parts(headers, body)
        self.assertEqual(set(form), {"file", "model", "language", "response_format"})
        self.assertEqual(form["model"].get_payload(decode=True), b"fixture-transcription")
        self.assertEqual(form["language"].get_payload(decode=True), b"tr")
        self.assertEqual(form["response_format"].get_payload(decode=True), b"json")
        self.assertEqual(form["file"].get_filename(), "audio.wav")
        self.assertEqual(form["file"].get_content_type(), "audio/wav")
        with wave.open(BytesIO(form["file"].get_payload(decode=True)), "rb") as audio:
            self.assertEqual((audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getnframes()),
                             (1, 2, 16000, 4))
            self.assertEqual(struct.unpack("<hhhh", audio.readframes(4)), (0, -32768, 16384, 32767))

    def test_auto_language_and_implicit_key_are_omitted(self):
        with endpoint(lambda _: json_reply({"text": ""})) as (url, requests), patch.dict(
                os.environ, {"OPENAI_API_KEY": "dummy-unused-openai-key"}):
            adapter = openai_compatible.create(config(url.replace("127.0.0.1", "localhost")))
            self.assertEqual(adapter.transcribe(samples(), sample_rate=16000, language="auto"), "")
        _, headers, body = requests[0]
        self.assertNotIn("Authorization", headers)
        self.assertNotIn("language", parts(headers, body))
        self.assertTrue(headers["Host"].startswith("localhost:"))

    def test_invalid_audio_or_config_sends_nothing(self):
        with endpoint(lambda _: json_reply({})) as (url, requests):
            adapter = openai_compatible.create(config(url))
            for data, rate, language in ((samples(), 48000, "tr"), (samples(), 16000, "tr-TR"),
                                         (array("h", [0]), 16000, "tr"), (samples(float("inf")), 16000, "tr"),
                                         (samples(2.0), 16000, "tr"), (array("f"), 16000, None)):
                with self.subTest(rate=rate, language=language), self.assertRaises(SensesError):
                    adapter.transcribe(data, sample_rate=rate, language=language)
            self.assertEqual(requests, [])
        for url in ("http://example.org/v1", "http://127.0.0.1.example.org/v1", "https://fixture" + "@" + "example.org/v1",
                    "https://example.org/v1?token=synthetic", "https://example.org/v1#draft",
                    "http://[::1]ignored/v1", "https://example.org:/v1"):
            with self.subTest(url=url), self.assertRaises(SensesError):
                openai_compatible.create(config(url))

    def test_redirect_or_remote_error_does_not_expose_content_or_credentials(self):
        for status in (307, 403):
            with self.subTest(status=status), endpoint(lambda _: (status, {"Location": "/sink"}, b"private provider error")) as (
                    url, requests), patch.dict(os.environ, {"SENSES_FIXTURE_KEY": "dummy-senses-key"}):
                adapter = openai_compatible.create(config(url, api_key_env="SENSES_FIXTURE_KEY"))
                with self.assertRaises(SensesError) as caught:
                    adapter.transcribe(samples(), sample_rate=16000, language=None)
                self.assertEqual(len(requests), 1)
                for value in ("private provider error", "dummy-senses-key", url):
                    self.assertNotIn(value, str(caught.exception))

    def test_size_timeout_and_malformed_reply_are_rejected(self):
        with endpoint(lambda _: (200, {}, b"x" * 100)) as (url, _), patch.object(
                openai_compatible, "_MAX_RESPONSE_BYTES", 64):
            with self.assertRaises(SensesError) as caught:
                openai_compatible.create(config(url)).transcribe(samples(), sample_rate=16000, language=None)
            self.assertEqual(caught.exception.code, "limit")

        def slow(_):
            sleep(0.25)
            return json_reply({"text": "delayed"})

        with endpoint(slow) as (url, requests):
            with self.assertRaises(SensesError) as caught:
                openai_compatible.create(config(url, timeout=0.05)).transcribe(
                    samples(), sample_rate=16000, language=None)
            self.assertEqual(caught.exception.code, "unavailable")
            self.assertEqual(len(requests), 1)
        for answer in ({"text": None}, {"text": ["unexpected"]}, {"text": "\ud800"}, {"text": "unexpected\x00text"}):
            with self.subTest(answer=answer), endpoint(lambda _: json_reply(answer)) as (url, _):
                with self.assertRaises(SensesError):
                    openai_compatible.create(config(url)).transcribe(samples(), sample_rate=16000, language=None)


if __name__ == "__main__":
    unittest.main()
