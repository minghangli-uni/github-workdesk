from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
import wave

from src.workdesk.ai.voice_dictation import AIError, ENGINE, status, transcribe


QUALITY_MODEL = 'qwen3-asr-1.7b-6bit'
COMPACT_MODEL = 'qwen3-asr-0.6b-6bit'


def recording(channels=1, frames=8000):
    buffer = BytesIO()
    with wave.open(buffer, 'wb') as output:
        output.setparams((channels, 2, 16000, 0, 'NONE', ''))
        output.writeframes(b'\x00\x00' * frames * channels)
    return buffer.getvalue()


class TestVoiceDictation(TestCase):
    @patch('src.workdesk.ai.voice_dictation.HTTPConnection')
    @patch('src.workdesk.ai.voice_dictation._local_api', return_value=(8978, 'test-token'))
    def test_audio_goes_to_typewhisper_on_loopback_with_the_local_model(self, local_api, connection):
        response = connection.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = (
            '{"text":"Review this PR for Zoë","engine":"' + ENGINE + '","model":"' + QUALITY_MODEL + '"}'
        ).encode()
        audio = recording()
        self.assertEqual(transcribe(audio, QUALITY_MODEL), {'text': 'Review this PR for Zoë'})
        connection.assert_called_once_with('127.0.0.1', 8978, timeout=120)
        request = connection.return_value.request.call_args
        self.assertEqual(request.args, ('POST', '/v1/transcribe?await_download=1'))
        self.assertEqual(request.kwargs['body'], audio)
        self.assertEqual(request.kwargs['headers']['X-Engine'], ENGINE)
        self.assertEqual(request.kwargs['headers']['X-Model'], QUALITY_MODEL)
        for engine, model in ((ENGINE, COMPACT_MODEL), ('another-provider', QUALITY_MODEL)):
            response.read.return_value = f'{{"text":"fallback","engine":"{engine}","model":"{model}"}}'.encode()
            with self.assertRaisesRegex(AIError, 'selected local model'):
                transcribe(audio, QUALITY_MODEL)

    @patch('src.workdesk.ai.voice_dictation._request')
    def test_invalid_or_too_short_audio_is_never_forwarded(self, request):
        for audio in (b'not a WAV', recording(channels=2), recording(frames=100), recording()[:-20]):
            with self.subTest(length=len(audio)), self.assertRaises(AIError):
                transcribe(audio)
        with self.assertRaisesRegex(AIError, 'model is unavailable'):
            transcribe(recording(), 'unknown-model')
        request.assert_not_called()

    @patch('src.workdesk.ai.voice_dictation._request', return_value={'engine': ENGINE, 'model': COMPACT_MODEL, 'text': ''})
    def test_silent_segment_returns_an_empty_transcript(self, request):
        self.assertEqual(transcribe(recording(), COMPACT_MODEL), {'text': ''})
        request.assert_called_once()

    @patch('src.workdesk.ai.voice_dictation._request')
    def test_readiness_prefers_the_larger_downloaded_local_qwen_model(self, request):
        compact = {'engine': ENGINE, 'id': COMPACT_MODEL, 'downloaded': False}
        quality = {'engine': ENGINE, 'id': QUALITY_MODEL, 'downloaded': False}
        request.return_value = {'models': [compact, quality, {**quality, 'engine': 'cloud', 'downloaded': True}]}
        with self.assertRaisesRegex(AIError, 'download and load'):
            status()
        compact['downloaded'] = True
        self.assertEqual(status()['model'], COMPACT_MODEL)
        quality['downloaded'] = True
        self.assertEqual(status(), {'ready': True, 'model': QUALITY_MODEL, 'label': 'Qwen3-ASR 1.7B (6-bit)'})
