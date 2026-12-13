def create_chat_completion(client, **params):
    """兼容只接受流式请求、或要求首条 system 消息的 Chat 网关。"""
    params = dict(params)
    messages = list(params['messages'])
    params['messages'] = messages
    if getattr(client, '_chat_system_required', False) is True and messages[0].get('role') != 'system':
        messages.insert(0, {'role': 'system', 'content': 'You are a helpful assistant.'})

    for _ in range(3):
        try:
            if getattr(client, '_chat_stream_required', False) is True:
                with client.beta.chat.completions.stream(**params) as stream:
                    return stream.get_final_completion()
            return client.chat.completions.create(**params)
        except Exception as error:
            message = str(error).lower()
            if 'non-stream chat request is currently not supported' in message and getattr(client, '_chat_stream_required', False) is not True:
                client._chat_stream_required = True
            elif 'first message is not system prompt' in message and messages[0].get('role') != 'system':
                client._chat_system_required = True
                messages.insert(0, {'role': 'system', 'content': 'You are a helpful assistant.'})
            else:
                raise
