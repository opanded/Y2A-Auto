"""ASR 端点不可用时快速失败。

现象
----
本地配置把 WHISPER_BASE_URL 继承了 OPENAI_BASE_URL（127.0.0.1:7864，一个纯文本网关），
那个网关根本没有 /audio/transcriptions：POST 返回 405，GET 返回 404。

于是每个任务都在做无用功：
  每个 15 秒窗口 × 3 次重试（退避 2s、4s）+ 整段音频 × 3 次 + 分片兜底，
实测一个 30 秒视频光重试就烧掉 35 秒，最后还是没有字幕——用户看到的是
「语音转写卡很久」。

405/404/401/403 说明请求根本没被当成一次转写，重试无意义。现在：
  - 认出这类状态码就不再重试，直接抛 AsrEndpointUnavailableError
  - 整批窗口立刻放弃，剩下的不投递
  - 兜底（分片 / 整段）跳过
  - 失败原因用 asr_endpoint_unavailable，界面提示去查配置
"""

import logging
import pathlib
import unittest
from unittest import mock

from modules import asr_api_client as api
from modules.asr_api_client import (
    ASR_ENDPOINT_UNAVAILABLE_TOKEN,
    AsrApiClient,
    AsrConfig,
    AsrEndpointUnavailableError,
    AsrHttpError,
    AsrRequestError,
    is_endpoint_unavailable,
)
from modules.speech_recognition import SpeechRecognizer
from modules.subtitle_pipeline_types import DetectedSpeechWindow

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _window(start: float) -> DetectedSpeechWindow:
    return DetectedSpeechWindow(
        start_s=start, end_s=start + 15.0,
        ownership_start_s=start, ownership_end_s=start + 15.0,
    )


class StatusCodeChainTests(unittest.TestCase):
    def test_reads_code_from_wrapped_exception(self):
        """405 常被包进 AsrRequestError，状态码留在 __cause__ 上。"""
        inner = AsrHttpError(405, 'Method Not Allowed')
        wrapped = AsrRequestError('ASR verbose_json 请求失败')
        wrapped.__cause__ = inner
        self.assertTrue(is_endpoint_unavailable(wrapped))

    def test_400_is_not_endpoint_unavailable(self):
        """400 可能是格式参数问题，走原来的格式降级路径。"""
        self.assertFalse(is_endpoint_unavailable(AsrHttpError(400, 'bad param')))

    def test_500_is_not_endpoint_unavailable(self):
        """服务端 5xx 是暂时的，值得重试。"""
        self.assertFalse(is_endpoint_unavailable(AsrHttpError(500, 'boom')))

    def test_plain_exception_is_safe(self):
        self.assertFalse(is_endpoint_unavailable(ValueError('nope')))


class _FakeEndpointClient(AsrApiClient):
    """把两条 HTTP 请求路径都换成「405」，并记录调用次数。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.attempts = 0

    def _request_whisper_raw_json(self, *args, **kwargs):
        self.attempts += 1
        raise AsrHttpError(405, '{"error":{"message":"Method Not Allowed"}}')

    def _request_whisper_response(self, *args, **kwargs):
        self.attempts += 1
        raise AsrHttpError(405, '{"error":{"message":"Method Not Allowed"}}')


class NoRetryStormTests(unittest.TestCase):
    def setUp(self):
        self.sleeps = []
        self._sleep_patch = mock.patch.object(
            api.time, 'sleep', side_effect=lambda s: self.sleeps.append(s))
        self._sleep_patch.start()
        self.addCleanup(self._sleep_patch.stop)

    def _client(self):
        return _FakeEndpointClient(AsrConfig(
            provider='whisper', base_url='http://127.0.0.1:9/v1',
            model_name='whisper-1', max_retries=3, retry_delay_s=2.0,
            max_workers=1, request_timeout_s=5.0,
        ))

    def test_windows_batch_gives_up_after_one_round(self):
        client = self._client()
        windows = [(w, 'x.wav') for w in (_window(0.0), _window(15.0), _window(30.0))]
        results = client.transcribe_windows_concurrent(windows)

        self.assertEqual([r.failure_token for r in results],
                         [ASR_ENDPOINT_UNAVAILABLE_TOKEN] * 3)
        self.assertIsNotNone(client.last_endpoint_error)
        # 关键：没有退避重试。旧实现这里会睡 2s、4s，每个窗口一次。
        self.assertEqual(self.sleeps, [])
        # 探针失败后就不再逐窗口打同一个死地址
        self.assertLessEqual(client.attempts, 2)

    def test_single_window_raises_instead_of_retrying(self):
        client = self._client()
        with self.assertRaises(AsrEndpointUnavailableError):
            client.transcribe_window('x.wav', window=_window(0.0))
        self.assertIsNotNone(client.last_endpoint_error)


class _FakeAsr:
    last_endpoint_error = AsrEndpointUnavailableError('HTTP 405', status_code=405)

    def __init__(self):
        self.calls = 0

    def transcribe_window(self, *args, **kwargs):
        self.calls += 1
        raise AssertionError('端点已判定不可用，不该再发请求')


class FallbackShortCircuitTests(unittest.TestCase):
    def test_fallback_skips_chunked_and_whole_audio(self):
        recognizer = object.__new__(SpeechRecognizer)
        recognizer.logger = logging.getLogger('test.asr')
        recognizer.last_warning_message = ''
        recognizer._asr = _FakeAsr()

        cues = recognizer._fallback_transcription('x.wav', 30.0)

        self.assertEqual(cues, [])
        self.assertEqual(recognizer.last_warning_message, ASR_ENDPOINT_UNAVAILABLE_TOKEN)
        self.assertEqual(recognizer._asr.calls, 0)


class UserFacingMessageTests(unittest.TestCase):
    def test_warning_token_has_a_chinese_explanation(self):
        from modules.task_view import _ASR_WARNING_ZH
        text = _ASR_WARNING_ZH[ASR_ENDPOINT_UNAVAILABLE_TOKEN]
        self.assertIn('WHISPER_BASE_URL', text)
        self.assertIn('不可用', text)


if __name__ == '__main__':
    unittest.main()
