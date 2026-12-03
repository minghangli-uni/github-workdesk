"""Send Workdesk microphone audio to TypeWhisper's authenticated loopback API."""
from http.client import HTTPConnection, HTTPException
from io import BytesIO
import json
import os
from pathlib import Path
import re
import stat
import sys
import threading
import wave

from .ai_assistant import AIError


ENGINE = 'qwen3'
MODELS = {
    'qwen3-asr-1.7b-6bit': 'Qwen3-ASR 1.7B (6-bit)',
    'qwen3-asr-0.6b-6bit': 'Qwen3-ASR 0.6B (6-bit)',
}
MAX_AUDIO_BYTES = 24_000_044
_transcribing = threading.Lock()


def _local_api():
    if sys.platform != 'darwin':
        raise AIError('TypeWhisper dictation is available in local Workdesk on Mac.', 404)
    path = Path.home() / 'Library/Application Support/TypeWhisper/api-discovery.json'
    try:
        with path.open('rb') as file:
            details = os.fstat(file.fileno())
            if details.st_uid != os.getuid() or stat.S_IMODE(details.st_mode) & 0o077:
                raise AIError('TypeWhisper’s local API discovery file must be private to your Mac account.', 503)
            config = json.loads(file.read(16_384))
    except (OSError, ValueError) as error:
        if isinstance(error, AIError):
            raise
        raise AIError('Open TypeWhisper and enable the API Server in Settings → Advanced.', 503) from None
    if not isinstance(config, dict):
        raise AIError('Restart the API Server in TypeWhisper’s Advanced settings.', 503)
    port, token = config.get('port'), config.get('token')
    if type(port) is not int or not 1 <= port <= 65535 or not isinstance(token, str) or not re.fullmatch(r'[!-~]{1,512}', token):
        raise AIError('Enable Require API Token in TypeWhisper’s Advanced settings.', 503)
    return port, token


def _request(path, *, audio=None, model=None):
    port, token = _local_api()
    headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/json'}
    if audio is not None:
        headers.update({'Content-Type': 'audio/wav', 'X-Engine': ENGINE, 'X-Model': model,
                        'X-Response-Format': 'verbose_json', 'X-Apply-Corrections': 'false'})
    connection = HTTPConnection('127.0.0.1', port, timeout=120 if audio is not None else 5)
    try:
        connection.request('POST' if audio is not None else 'GET', path, body=audio, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            if response.status in (401, 403):
                raise AIError('TypeWhisper rejected the local connection. Restart its API Server.', 503)
            if response.status in (404, 409):
                if model:
                    raise AIError(f'In TypeWhisper, download and load {MODELS[model]}, then try again.', 503)
                raise AIError('Update TypeWhisper and make sure its local API Server is running.', 503)
            raise AIError(f'TypeWhisper could not process the recording (HTTP {response.status}).', 502)
        data = json.loads(response.read(2_000_000))
    except (OSError, HTTPException, json.JSONDecodeError):
        raise AIError('Could not reach TypeWhisper. Make sure its local API Server is running.', 503) from None
    finally:
        connection.close()
    if not isinstance(data, dict):
        raise AIError('TypeWhisper returned an unexpected response.', 502)
    return data


def status():
    models = _request('/v1/models').get('models', [])
    if isinstance(models, list):
        for model, label in MODELS.items():
            if any(isinstance(entry, dict) and entry.get('engine') == ENGINE
                   and entry.get('id') == model and entry.get('downloaded') is True for entry in models):
                return {'ready': True, 'model': model, 'label': label}
    raise AIError('Install Qwen3 ASR in TypeWhisper, then download and load Qwen3-ASR 1.7B (6-bit) or 0.6B (6-bit).', 503)


def transcribe(audio, model=None):
    if model is not None and model not in MODELS:
        raise AIError('This dictation model is unavailable. Start a new recording.')
    try:
        with wave.open(BytesIO(audio), 'rb') as data:
            if data.getnchannels() != 1 or data.getsampwidth() != 2 or not 8_000 <= data.getframerate() <= 192_000:
                raise wave.Error('Expected mono PCM')
            frames = data.getnframes()
            if not 0.2 <= frames / data.getframerate() <= 61 or frames * 2 > len(audio) - 44:
                raise wave.Error('Recording duration or length')
    except (EOFError, wave.Error):
        raise AIError('Record between a moment and one minute of audio, then try again.') from None
    if not _transcribing.acquire(blocking=False):
        raise AIError('Another recording is being transcribed. Try again in a moment.', 429)
    try:
        model = model or status()['model']
        result = _request('/v1/transcribe?await_download=1', audio=audio, model=model)
    finally:
        _transcribing.release()
    if result.get('engine') != ENGINE or result.get('model') != model:
        raise AIError(f'TypeWhisper did not return a transcription from the selected local model, {MODELS[model]}.', 502)
    text = result.get('text')
    if not isinstance(text, str):
        raise AIError('TypeWhisper did not return transcription text.', 502)
    return {'text': text.strip()}
