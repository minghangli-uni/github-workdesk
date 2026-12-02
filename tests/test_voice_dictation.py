from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
import wave

from voice_dictation import AIError, ENGINE, MODEL, status, transcribe


def recording(channels=1, frames=8000):
    buffer = BytesIO()
    with wave.open(buffer, 'wb') as output:
        output.setparams((channels, 2, 16000, 0, 'NONE', ''))
        output.writeframes(b'\x00\x00' * frames * channels)
    return buffer.getvalue()


class TestVoiceDictation(TestCase):
    @patch('voice_dictation.HTTPConnection')
    @patch('voice_dictation._local_api', return_value=(8978, 'test-token'))
    def test_audio_goes_to_typewhisper_on_loopback_with_the_local_model(self, local_api, connection):
        response = connection.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = (
            '{"text":"帮我 review 这个 PR","engine":"' + ENGINE + '","model":"' + MODEL + '"}'
        ).encode()
        audio = recording()
        self.assertEqual(transcribe(audio), {'text': '帮我 review 这个 PR'})
        connection.assert_called_once_with('127.0.0.1', 8978, timeout=120)
        request = connection.return_value.request.call_args
        self.assertEqual(request.args, ('POST', '/v1/transcribe?await_download=1'))
        self.assertEqual(request.kwargs['body'], audio)
        self.assertEqual(request.kwargs['headers']['X-Engine'], ENGINE)
        self.assertEqual(request.kwargs['headers']['X-Model'], MODEL)
        response.read.return_value = b'{"text":"fallback","engine":"another-provider"}'
        with self.assertRaisesRegex(AIError, 'local Qwen3 model'):
            transcribe(audio)

    @patch('voice_dictation._request')
    def test_invalid_or_too_short_audio_is_never_forwarded(self, request):
        for audio in (b'not a WAV', recording(channels=2), recording(frames=100), recording()[:-20]):
            with self.subTest(length=len(audio)), self.assertRaises(AIError):
                transcribe(audio)
        request.assert_not_called()

    @patch('voice_dictation._request', return_value={'engine': ENGINE, 'model': MODEL, 'text': ''})
    def test_silent_segment_returns_an_empty_transcript(self, request):
        self.assertEqual(transcribe(recording()), {'text': ''})
        request.assert_called_once()

    @patch('voice_dictation._request')
    def test_readiness_requires_the_downloaded_local_qwen_model(self, request):
        request.return_value = {'models': [{'engine': ENGINE, 'id': MODEL, 'downloaded': False}]}
        with self.assertRaisesRegex(AIError, 'download and load'):
            status()
        request.return_value['models'][0]['downloaded'] = True
        self.assertEqual(status(), {'ready': True})
