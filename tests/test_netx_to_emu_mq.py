'''
Tests for the NetX webhook receiver (netx_to_emu_mq.py), with RabbitMQ replaced.
For a test against a real RabbitMQ, see test_netx_to_emu_mq_live.py.
'''

import json
import pytest
import netx_to_emu_mq


@pytest.fixture
def published(monkeypatch):
    '''Replace publishing to RabbitMQ, and record what would be published'''

    messages = []
    monkeypatch.setattr(netx_to_emu_mq, 'dotenv_values', lambda *_: {'RMQ_ENV': 'TEST'})
    monkeypatch.setattr(netx_to_emu_mq.ur, 'publish_to_rabbitmq',
                        lambda message, env: messages.append((message, env)))
    return messages


@pytest.fixture
def client():
    '''A Flask test client for the webhook app'''

    netx_to_emu_mq.app.config['TESTING'] = True
    with netx_to_emu_mq.app.test_client() as testing_client:
        yield testing_client


def test_handle_webhook_success(client, published):
    '''A JSON payload is published to RabbitMQ and answered with 200'''

    payload = {'event': 'asset.updateAttributes', 'assetId': 4401}

    response = client.post('/webhook', data=json.dumps(payload),
                           content_type='application/json')

    assert response.status_code == 200
    assert response.json == {'status': 'success', 'message': 'Message sent to RabbitMQ'}
    assert published == [(json.dumps(payload), 'TEST')]


def test_handle_webhook_invalid_json(client, published):
    '''Malformed JSON is a 400, and nothing is published'''

    response = client.post('/webhook', data='invalid json', content_type='application/json')

    assert response.status_code == 400
    assert not published


def test_handle_webhook_empty_payload(client, published):
    '''An empty payload is a 400 "Invalid payload"'''

    response = client.post('/webhook', data='', content_type='text/plain')

    assert response.status_code == 400
    assert response.json == {'status': 'error', 'message': 'Invalid payload'}
    assert not published


def test_handle_webhook_publish_failure(client, monkeypatch):
    '''A RabbitMQ failure is a 500'''

    def fail(message, env):
        raise ConnectionError('RabbitMQ is down')

    monkeypatch.setattr(netx_to_emu_mq, 'dotenv_values', lambda *_: {'RMQ_ENV': 'TEST'})
    monkeypatch.setattr(netx_to_emu_mq.ur, 'publish_to_rabbitmq', fail)

    response = client.post('/webhook', data=json.dumps({'a': 1}),
                           content_type='application/json')

    assert response.status_code == 500
