import json
from unittest.mock import patch

import httpx
from openai import OpenAI, AuthenticationError
import pytest

from app.utils.chat_completion import create_chat_completion
from app.gpt.provider.OpenAI_compatible_provider import OpenAICompatibleProvider
from app.exceptions.provider import ProviderError


def completion_response():
    return {'id': 'test', 'object': 'chat.completion', 'created': 1, 'model': 'test', 'choices': [
        {'index': 0, 'message': {'role': 'assistant', 'content': 'OK'}, 'finish_reason': 'stop'},
    ]}


def streaming_response():
    events = []
    for delta, finish in [({'role': 'assistant', 'content': ''}, None), ({'content': 'O'}, None), ({'content': 'K'}, 'stop')]:
        chunk = {'id': 'test', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'test',
                 'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}
        events.append('data: ' + json.dumps(chunk) + '\n\n')
    return httpx.Response(200, headers={'Content-Type': 'text/event-stream'}, text=''.join(events) + 'data: [DONE]\n\n')


def client_with_handler(handler):
    return OpenAI(api_key='test-key', base_url='https://gateway.test/v1', max_retries=0,
                  http_client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_stream_only_and_system_first_gateway_returns_complete_response():
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        if not body.get('stream'):
            return httpx.Response(400, json={'error': {'message': 'Non-stream chat request is currently not supported'}})
        if body['messages'][0]['role'] != 'system':
            return httpx.Response(400, json={'error': {'message': 'first message is not system prompt'}})
        return streaming_response()

    original = [{'role': 'user', 'content': 'Reply OK.'}]
    with client_with_handler(handler) as client:
        response = create_chat_completion(client, model='test', messages=original)
        assert response.choices[0].message.content == 'OK'
        assert len(requests) == 3
        create_chat_completion(client, model='test', messages=original)
        assert len(requests) == 4  # 后续调用复用已发现的网关要求。
    assert original == [{'role': 'user', 'content': 'Reply OK.'}]


def test_standard_nonstream_gateway_retains_existing_behavior():
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=completion_response())

    with client_with_handler(handler) as client:
        assert create_chat_completion(client, model='test', messages=[{'role': 'user', 'content': 'ping'}]).choices[0].message.content == 'OK'
    assert len(requests) == 1
    assert 'stream' not in requests[0]
    assert requests[0]['messages'][0]['role'] == 'user'


def test_authentication_error_is_not_retried_as_protocol_mismatch():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(401, json={'error': {'message': 'invalid key'}})

    with client_with_handler(handler) as client, pytest.raises(AuthenticationError):
        create_chat_completion(client, model='test', messages=[{'role': 'user', 'content': 'ping'}])
    assert len(requests) == 1


def test_connection_probe_uses_stream_and_system_message():
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return streaming_response()

    with patch('app.gpt.provider.OpenAI_compatible_provider.build_openai_client', return_value=client_with_handler(handler)):
        assert OpenAICompatibleProvider.test_connection('test-key', 'https://gateway.test/v1', 'test')
    assert requests[0]['stream'] is True
    assert requests[0]['messages'][0]['role'] == 'system'
    assert 'temperature' not in requests[0]


def test_connection_error_keeps_reason_and_redacts_key():
    with patch('app.gpt.provider.OpenAI_compatible_provider.build_openai_client', side_effect=ValueError('bad gateway test-secret')):
        with pytest.raises(ProviderError) as error:
            OpenAICompatibleProvider.test_connection('test-secret', 'https://gateway.test/v1', 'test')
    assert 'bad gateway' in error.value.message
    assert 'test-secret' not in error.value.message
